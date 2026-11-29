from dataclasses import replace
from datetime import datetime, timezone

import pytest

from lensbench.gauge_calibration.contracts import GaugeComparison
from lensbench.gauge_calibration.service import (
    correct_lens_envelope, fit_gauge_sheet, gauge_fit_bucket, gauge_hold_reason, import_gauge_comparisons,
)
from lensbench.lens_envelopes.contracts import LensEnvelope
from lensbench.prescription_locks.contracts import PrescriptionEditionWindow
from lensbench.reground_pairs.domain import pair_worklist_eligibility
from lensbench.reground_pairs.service import propose_pair_worklist_line
from lensbench.settings import EDGE_MARGIN_LINE, GAUGE_MIN_SUPPORT

WINDOW = PrescriptionEditionWindow(
    datetime(2026, 9, 16, tzinfo=timezone.utc),
    datetime(2026, 10, 10, tzinfo=timezone.utc),
    datetime(2026, 10, 15, 12, tzinfo=timezone.utc),
    48,
)


def record(key='1710-0001', area='东区-1', gauge=2.0, reference=1.8, observed='2026-08-03T08:00:00+00:00', received=None):
    return GaugeComparison(key, area, gauge, reference, datetime.fromisoformat(observed),
                           datetime.fromisoformat(received or observed))


def envelope(area='南区-2', decenter=4.05, edge_mm=2.645):
    moment = datetime(2026, 10, 15, 8, tzinfo=timezone.utc)
    return LensEnvelope('T-0001', 1, area, '树脂单光', moment, moment, moment.replace(hour=23),
                        (decenter, edge_mm, 5.0), 1, 3, False, True, 'current')


def test_blank_comparison_reading_is_marked_missing_not_zero():
    text = ('order_envelope,bench_section,gauge_decenter_mm,reference_decenter_mm,observed_at,received_at\n'
            '1710-0001,东区-1,,1.80,2026-08-03T08:00:00+00:00,2026-08-03T08:30:00+00:00\n'
            '1710-0002,东区-1,2.00,1.80,2026-08-04T08:00:00+00:00,2026-08-04T08:30:00+00:00\n')
    intake = import_gauge_comparisons(text)
    assert len(intake.records) == 2
    assert intake.records[0].gauge is None
    sheet = fit_gauge_sheet(intake.records, WINDOW)
    row = sheet.area_row('东区-1')
    assert row.support == 1 and row.missing == 1
    assert row.local_bias == pytest.approx(0.2)


def test_blank_decenter_on_ticket_stays_missing_after_correction(pair_worklist_desk):
    sheet = fit_gauge_sheet([record(gauge=2.2, reference=1.8)] * 6, WINDOW)
    blank = envelope(area='东区-1', decenter=None, edge_mm=None)
    assert correct_lens_envelope(blank, sheet).values[0] is None
    adjusted = {key: row.values[0] for key, row in pair_worklist_desk.gauge_adjusted.items()}
    raw = {key: row.values[0] for key, row in pair_worklist_desk.active_lens_envelopes.items()}
    assert all(adjusted[key] is None for key in raw if raw[key] is None)


def test_trap_fit_samples_never_leak_into_holdout_window():
    fit_records = [record(observed='2026-08-03T08:00:00+00:00')] * 3
    embargoed = record(gauge=3.0, reference=1.0, observed='2026-09-15T08:00:00+00:00')
    in_holdout = record(gauge=3.0, reference=1.0, observed='2026-09-20T08:00:00+00:00')
    assert gauge_fit_bucket(embargoed, WINDOW) == 'holdout_quarantine'
    assert gauge_fit_bucket(in_holdout, WINDOW) == 'holdout_quarantine'
    sheet = fit_gauge_sheet([*fit_records, embargoed, in_holdout], WINDOW)
    assert sheet.fit_samples == 3
    assert sheet.excluded == {'holdout_quarantine': 2}
    assert sheet.area_row('东区-1').local_bias == pytest.approx(0.2)


def test_late_comparison_only_enters_a_new_revision():
    late = record(observed='2026-10-14T09:00:00+00:00', received='2026-10-15T13:00:00+00:00')
    assert gauge_fit_bucket(late, WINDOW) == 'late_revision'
    on_shift = record(observed='2026-10-14T09:00:00+00:00', received='2026-10-15T11:00:00+00:00')
    assert gauge_fit_bucket(on_shift, WINDOW) == 'fit'
    sheet = fit_gauge_sheet([late, on_shift], WINDOW)
    assert sheet.fit_samples == 1
    assert sheet.excluded == {'late_revision': 1}


def test_pooled_evidence_covers_areas_without_local_samples():
    east = [record(area='东区-1', gauge=2.3, reference=1.8, observed=f'2026-08-0{i}T08:00:00+00:00') for i in range(1, 7)]
    sheet = fit_gauge_sheet(east, WINDOW)
    assert sheet.bias_for('没有记录的片区') == pytest.approx(sheet.pooled_bias)
    assert not sheet.proven('没有记录的片区')
    sparse = [record(area='中区-1', gauge=3.0, reference=1.0)]
    blended = fit_gauge_sheet([*east, *sparse], WINDOW)
    local_only = 2.0
    assert blended.pooled_bias < blended.bias_for('中区-1') < local_only


def test_duplicate_transmission_is_counted_once():
    text = ('order_envelope,bench_section,gauge_decenter_mm,reference_decenter_mm,observed_at,received_at\n'
            '1710-0001,东区-1,2.00,1.80,2026-08-03T08:00:00+00:00,2026-08-03T08:30:00+00:00\n'
            '1710-0001,东区-1,2.00,1.80,2026-08-03T08:00:00+00:00,2026-08-03T08:30:00+00:00\n')
    intake = import_gauge_comparisons(text)
    assert intake.retries == 1
    assert fit_gauge_sheet(intake.records, WINDOW).fit_samples == 1


def test_calibration_dependent_pair_is_held_only_when_evidence_is_thin():
    thin = fit_gauge_sheet([record(area='南区-2', gauge=2.12, reference=2.0)] * (GAUGE_MIN_SUPPORT - 1), WINDOW)
    proven = fit_gauge_sheet([record(area='南区-2', gauge=2.12, reference=2.0)] * (GAUGE_MIN_SUPPORT + 1), WINDOW)
    ticket = envelope()
    assert ticket.values[1] - ticket.values[0] / 2 < EDGE_MARGIN_LINE
    corrected = correct_lens_envelope(ticket, thin)
    assert corrected.values[1] - corrected.values[0] / 2 >= EDGE_MARGIN_LINE
    assert gauge_hold_reason(ticket, corrected, thin) == 'calibration_unproven'
    assert gauge_hold_reason(ticket, correct_lens_envelope(ticket, proven), proven) is None


def test_corrected_reading_changes_edge_adjudication():
    sheet = fit_gauge_sheet([record(area='南区-2', gauge=2.12, reference=2.0)] * 6, WINDOW)
    ticket = envelope()
    _, raw_hold, _, _ = pair_worklist_eligibility(ticket, 8)
    _, corrected_hold, _, _ = pair_worklist_eligibility(correct_lens_envelope(ticket, sheet), 8)
    assert raw_hold == 'rim_margin_shortage'
    assert corrected_hold is None


def test_gauge_hold_enters_candidate_without_touching_other_gates(pair_worklist_desk, pair_worklist_eligible):
    review = pair_worklist_desk.forecasts[pair_worklist_eligible.key]
    freeze = pair_worklist_desk.prescription_edition_window.prescription_edition_frozen_at
    plain = propose_pair_worklist_line(pair_worklist_eligible, review, freeze)
    assert plain.pair_worklist_hold_reason is None
    flagged = propose_pair_worklist_line(pair_worklist_eligible, review, freeze, gauge_hold='calibration_unproven')
    assert flagged.pair_worklist_hold_reason == 'calibration_unproven'
    locked = replace(pair_worklist_eligible, prescription_pending=True)
    assert propose_pair_worklist_line(locked, review, freeze, gauge_hold='calibration_unproven').pair_worklist_hold_reason == 'custody_locked'


def test_sample_sheet_quarantines_holdout_and_defers_late_records(pair_worklist_desk):
    sheet = pair_worklist_desk.gauge_sheet
    assert sheet.fit_samples == 25
    assert sheet.excluded == {'holdout_quarantine': 3, 'late_revision': 2}
    assert sheet.retries == 1
    south = sheet.area_row('南区-2')
    assert south.support == 3 and south.missing == 1 and not south.proven
    assert sheet.area_row('东区-1').proven


def test_shift_leader_sees_effective_areas_and_held_pairs(pair_worklist_desk):
    report = pair_worklist_desk.gauge_calibration_sheet()
    areas = {row['area']: row for row in report['areas']}
    assert areas['东区-1']['proven'] and not areas['东区-1']['pooled']
    assert not areas['南区-2']['proven']
    assert areas['西区-3']['pooled']
    held = {row['key']: row for row in report['held']}
    assert set(held) == {'1710-0618'}
    assert held['1710-0618']['reason'] == 'calibration_unproven'
    assert held['1710-0618']['margin_before'] < EDGE_MARGIN_LINE <= held['1710-0618']['margin_after']
    decisions = {row['key']: row for row in pair_worklist_desk.pair_worklist()['rows']}
    assert decisions['1710-0618']['status'] == 'held'
    assert decisions['1710-0618']['reason'] == 'calibration_unproven'


def test_correction_feeds_regression_inputs(pair_worklist_desk):
    raw = pair_worklist_desk.active_lens_envelopes['1710-0615']
    adjusted = pair_worklist_desk.gauge_adjusted['1710-0615']
    bias = pair_worklist_desk.gauge_sheet.bias_for('东区-1')
    assert bias != 0
    assert adjusted.values[0] == pytest.approx(raw.values[0] - bias)
    assert adjusted.values[1:] == raw.values[1:]
    from lensbench.decenter_boost.service import estimate_lens_envelope
    corrected_estimate = estimate_lens_envelope(pair_worklist_desk.decentration_estimate_model, adjusted)
    assert pair_worklist_desk.decentration_estimates['1710-0615'].value == pytest.approx(corrected_estimate.value)
    assert corrected_estimate.feature_evidence.vector != estimate_lens_envelope(pair_worklist_desk.decentration_estimate_model, raw).feature_evidence.vector


def test_gauge_endpoint_lists_areas_and_held_pairs(pair_worklist_desk, tmp_path):
    from fastapi.testclient import TestClient
    from lensbench.api import create_app
    from lensbench.lens_certificate.storage import OpticalRegister
    client = TestClient(create_app(pair_worklist_desk, OpticalRegister(tmp_path / 'gauge.sqlite3')))
    response = client.get('/api/gauge-calibration')
    assert response.status_code == 200
    body = response.json()
    assert body['min_support'] == GAUGE_MIN_SUPPORT
    assert {row['area'] for row in body['areas']} >= {'东区-1', '南区-2'}
    assert [row['key'] for row in body['held']] == ['1710-0618']
    detail = client.get('/api/tickets/1710-0618').json()
    assert detail['gauge']['hold'] == 'calibration_unproven'
    assert detail['gauge']['corrected_decenter'] < detail['gauge']['raw_decenter']
