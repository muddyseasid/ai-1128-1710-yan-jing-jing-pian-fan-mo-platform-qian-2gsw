import csv

from .contracts import GaugeComparison
from ..lens_envelopes.csvio import instant, number
from ..settings import SIGNALS

GAUGE_FIELDS = ('key', 'area', 'gauge', 'reference', 'observed_at', 'received_at')
NATIVE_GAUGE_COLUMNS = ('order_envelope', 'bench_section', 'gauge_decenter_mm', 'reference_decenter_mm', 'observed_at', 'received_at')

_LOW, _HIGH = SIGNALS[0][2], SIGNALS[0][3]


def _comparison_cells(row):
    return {native: row[generic] for generic, native in zip(GAUGE_FIELDS, NATIVE_GAUGE_COLUMNS, strict=True)}


def _reading(token, label):
    text = token.strip()
    if text in ('', 'NA', 'NULL'):
        return None
    measured = number(text)
    if _LOW <= measured <= _HIGH:
        return measured
    raise ValueError(f'outside_range:{label}')


def parse_gauge_comparison(row: dict[str, str]) -> GaugeComparison:
    cells = row if 'order_envelope' in row else _comparison_cells(row)
    key, bench_section = cells['order_envelope'].strip(), cells['bench_section'].strip()
    if not key or not bench_section or len(key) > 48 or any(c in key for c in '\r\n\t'):
        raise ValueError('invalid_ticket_key')
    observed_at, received_at = instant(cells['observed_at']), instant(cells['received_at'])
    if received_at < observed_at:
        raise ValueError('invalid_date_order')
    gauge = _reading(cells['gauge_decenter_mm'], 'gauge')
    reference = _reading(cells['reference_decenter_mm'], 'reference')
    return GaugeComparison(key, bench_section, gauge, reference, observed_at, received_at)


def gauge_comparison_csv_stream(lines):
    reader = csv.DictReader(lines, strict=True)
    if not reader.fieldnames:
        raise ValueError('empty_file')
    reader.fieldnames[0] = reader.fieldnames[0].lstrip('\ufeff')
    fields = reader.fieldnames
    if len(fields) != len(set(fields)):
        raise ValueError('invalid_header')
    if set(fields) not in (set(NATIVE_GAUGE_COLUMNS), set(GAUGE_FIELDS)):
        raise ValueError('invalid_header')
    return reader


def gauge_comparison_layout_matches(row):
    return None not in row and all(value is not None for value in row.values())
