import csv
from collections import Counter, defaultdict
from dataclasses import replace
from io import StringIO
from operator import attrgetter
from pathlib import Path
from statistics import median

from .contracts import GaugeComparisonIntake, GaugeComparisonRejection, GaugeCalibrationSheet, GaugeAreaCalibration
from .csvio import gauge_comparison_csv_stream, gauge_comparison_layout_matches, parse_gauge_comparison
from ..lens_envelopes.csvio import inbound_key
from ..settings import EDGE_MARGIN_LINE, GAUGE_MIN_SUPPORT, GAUGE_PRIOR_WEIGHT, SIGNALS


def import_gauge_comparisons(text):
    """接收比对记录，重复传输只计一次，坏行隔离。"""
    table = gauge_comparison_csv_stream(StringIO(text))
    good, invalid, retries = [], [], 0
    seen = set()
    try:
        for cells in table:
            record_id = inbound_key(cells)
            if not gauge_comparison_layout_matches(cells):
                invalid.append(GaugeComparisonRejection(table.line_num, record_id, 'invalid_columns'))
                continue
            try:
                comparison = parse_gauge_comparison(cells)
            except ValueError as failure:
                invalid.append(GaugeComparisonRejection(table.line_num, record_id, str(failure)))
                continue
            fingerprint = (comparison.key, comparison.bench_section, comparison.gauge,
                           comparison.reference, comparison.observed_at, comparison.received_at)
            if fingerprint in seen:
                retries += 1
                continue
            seen.add(fingerprint)
            good.append(comparison)
    except csv.Error as failure:
        raise ValueError(f'malformed_csv at line {table.line_num}') from failure
    ordered = tuple(sorted(good, key=lambda item: (item.observed_at, item.key)))
    return GaugeComparisonIntake(ordered, tuple(sorted(invalid, key=attrgetter('line'))), retries)


def load_gauge_comparison_packet(directory: Path):
    path = Path(directory) / 'gauge_comparisons.csv'
    if not path.exists():
        return GaugeComparisonIntake((), ())
    return import_gauge_comparisons(path.read_text(encoding='utf-8-sig'))


def gauge_fit_bucket(comparison, prescription_edition_window):
    """拟合样本不能泄漏到回验；晚到的比对记录只进新修订。"""
    if comparison.received_at > prescription_edition_window.prescription_edition_frozen_at:
        return 'late_revision'
    if (prescription_edition_window.decentration_estimate_fit_end
            <= comparison.observed_at < prescription_edition_window.fitting_check_holdout_end):
        return 'holdout_quarantine'
    return 'fit'


def fit_gauge_sheet(records, prescription_edition_window, retries=0):
    """按片区估量具偏差，样本不足的片区合用各片区证据收缩到全局值。"""
    deviations = defaultdict(list)
    missing = Counter()
    excluded = Counter()
    for comparison in records:
        bucket = gauge_fit_bucket(comparison, prescription_edition_window)
        if bucket != 'fit':
            excluded[bucket] += 1
            continue
        if comparison.gauge is None or comparison.reference is None:
            missing[comparison.bench_section] += 1
            continue
        deviations[comparison.bench_section].append(comparison.gauge - comparison.reference)
    pooled = median([value for values in deviations.values() for value in values]) if deviations else 0.0
    areas = []
    for bench_section in sorted(set(deviations) | set(missing)):
        values = deviations.get(bench_section, [])
        support = len(values)
        local = median(values) if values else None
        bias = ((local * support + GAUGE_PRIOR_WEIGHT * pooled) / (support + GAUGE_PRIOR_WEIGHT)) if support else pooled
        areas.append(GaugeAreaCalibration(bench_section, support, missing[bench_section], bias, local,
                                          support >= GAUGE_MIN_SUPPORT))
    return GaugeCalibrationSheet(tuple(areas), pooled, sum(len(values) for values in deviations.values()),
                                 dict(excluded), retries, prescription_edition_window.prescription_edition_frozen_at)


def correct_lens_envelope(lens_envelope, gauge_calibration_sheet):
    """校正值拉回基准尺度；空白读数仍标缺。"""
    bias = gauge_calibration_sheet.bias_for(lens_envelope.bench_section)
    decenter = lens_envelope.values[0]
    if decenter is None or not bias:
        return lens_envelope
    low, high = SIGNALS[0][2], SIGNALS[0][3]
    corrected = min(high, max(low, decenter - bias))
    return replace(lens_envelope, values=(corrected, *lens_envelope.values[1:]))


def gauge_hold_reason(lens_envelope, corrected_lens_envelope, gauge_calibration_sheet):
    """靠校正才达到边厚线的整副，本区证据不够仍要留置。"""
    decenter, edge_mm = lens_envelope.values[0], lens_envelope.values[1]
    corrected_decenter = corrected_lens_envelope.values[0]
    if decenter is None or edge_mm is None or corrected_decenter is None or corrected_decenter == decenter:
        return None
    margin_before = edge_mm - decenter / 2
    margin_after = edge_mm - corrected_decenter / 2
    if margin_before < EDGE_MARGIN_LINE <= margin_after and not gauge_calibration_sheet.proven(lens_envelope.bench_section):
        return 'calibration_unproven'
    return None


def gauge_shift_report(gauge_calibration_sheet, active_lens_envelopes, gauge_adjusted, gauge_holds, pair_worklist):
    """班长视图：校正在哪些片区生效，以及哪些整副因此留置。"""
    ticket_counts = Counter(row.bench_section for row in active_lens_envelopes.values())
    fitted = {row.bench_section: row for row in gauge_calibration_sheet.areas}
    areas = []
    for bench_section in sorted(set(fitted) | set(ticket_counts)):
        entry = fitted.get(bench_section)
        support = entry.support if entry else 0
        areas.append({
            'area': bench_section, 'tickets': ticket_counts.get(bench_section, 0),
            'support': support, 'missing': entry.missing if entry else 0,
            'bias': round(gauge_calibration_sheet.bias_for(bench_section), 4),
            'local_bias': round(entry.local_bias, 4) if entry and entry.local_bias is not None else None,
            'proven': gauge_calibration_sheet.proven(bench_section), 'pooled': support == 0,
        })
    decisions = {row['key']: row for row in pair_worklist['rows']}
    held = []
    for key, reason in sorted(gauge_holds.items()):
        if reason is None or decisions.get(key, {}).get('reason') != reason:
            continue
        raw, corrected = active_lens_envelopes[key], gauge_adjusted[key]
        held.append({'key': key, 'area': raw.bench_section, 'reason': reason,
                     'raw_decenter': raw.values[0], 'corrected_decenter': corrected.values[0],
                     'edge_mm': raw.values[1],
                     'margin_before': round(raw.values[1] - raw.values[0] / 2, 4),
                     'margin_after': round(raw.values[1] - corrected.values[0] / 2, 4)})
    return {'frozen_at': gauge_calibration_sheet.frozen_at.isoformat(), 'pooled_bias': round(gauge_calibration_sheet.pooled_bias, 4),
            'fit_samples': gauge_calibration_sheet.fit_samples, 'min_support': GAUGE_MIN_SUPPORT,
            'excluded': dict(sorted(gauge_calibration_sheet.excluded.items())), 'retries': gauge_calibration_sheet.retries,
            'areas': areas, 'held': held}
