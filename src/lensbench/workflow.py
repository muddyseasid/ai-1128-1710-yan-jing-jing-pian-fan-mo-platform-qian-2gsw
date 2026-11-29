from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

from .lens_envelopes.service import load_lens_envelope_packet
from .gauge_calibration.service import load_gauge_comparison_packet, fit_gauge_sheet, correct_lens_envelope, gauge_hold_reason, gauge_shift_report
from .prescription_locks.contracts import PrescriptionEditionWindow
from .prescription_locks.service import trace_prescription_edition, reconstruct_lens_envelope_history
from .optics_signature.service import describe_decentration_estimate_inputs, explain_indicators
from .decenter_boost.service import fit, estimate_lens_envelope
from .fit_holdout.service import replay_pair_worklist, review_decentration_estimate
from .reground_pairs.contracts import PairWorklistCapacity
from .reground_pairs.service import prepare_pair_worklist, propose_pair_worklist_line
from .optical_balance.service import compare, districts, pair_worklist_physical_readout, balance_pair_worklist
from .lens_certificate.export import digest
from .settings import AREA_LIMIT, CHANNELS, CHANNEL_LIMITS, DEFAULT_BUDGET, SIGNALS, TARGET_NAME
from .settings import EVALUATION_END, FREEZE, VALIDATION_START, EMBARGO_HOURS, MODEL_LABEL, CAPACITY_LABEL

ROOT = Path(__file__).resolve().parents[2]


class PairWorklistDesk:
    def __init__(self, records=ROOT / 'sample_data', prescription_edition_window=None):
        self.prescription_edition_window = prescription_edition_window or PrescriptionEditionWindow(VALIDATION_START, EVALUATION_END, FREEZE, EMBARGO_HOURS)
        self.lens_envelope_intake, fitting_inspections, self.fitting_inspection_rejections = load_lens_envelope_packet(records)
        self.lens_envelope_population = reconstruct_lens_envelope_history(self.lens_envelope_intake.records, fitting_inspections, self.prescription_edition_window)
        self.decentration_estimate_model = fit(self.lens_envelope_population.decentration_estimate_training)
        self.fitting_check_report = replay_pair_worklist(self.decentration_estimate_model, self.lens_envelope_population.fitting_check_holdout)
        self.active_lens_envelopes = {row.key: row for row in self.lens_envelope_population.active_lens_envelopes}
        self.gauge_intake = load_gauge_comparison_packet(records)
        self.gauge_sheet = fit_gauge_sheet(self.gauge_intake.records, self.prescription_edition_window, self.gauge_intake.retries)
        self.gauge_adjusted = {key: correct_lens_envelope(row, self.gauge_sheet) for key, row in self.active_lens_envelopes.items()}
        self.gauge_holds = {key: gauge_hold_reason(row, self.gauge_adjusted[key], self.gauge_sheet) for key, row in self.active_lens_envelopes.items()}
        self.decentration_estimates = {key: estimate_lens_envelope(self.decentration_estimate_model, lens_envelope, attribution=True) for key, lens_envelope in self.gauge_adjusted.items()}
        self.forecasts = {key: review_decentration_estimate(self.gauge_adjusted[key], decentration_estimate, self.fitting_check_report)
                          for key, decentration_estimate in self.decentration_estimates.items()}
        self.replay = lru_cache(maxsize=16)(self._replay)

    def _replay(self, budget):
        return compare(self.decentration_estimate_model, self.fitting_check_report, self.lens_envelope_population.fitting_check_holdout, self.pair_worklist_capacity(budget)).json()

    def pair_worklist_capacity(self, budget):
        if not isinstance(budget, int) or not 0 <= budget <= 150:
            raise ValueError('budget_out_of_range')
        return PairWorklistCapacity(budget, CHANNEL_LIMITS, AREA_LIMIT)

    def pair_worklist_candidates(self):
        return [propose_pair_worklist_line(self.gauge_adjusted[key], self.forecasts[key], self.prescription_edition_window.prescription_edition_frozen_at,
                                           gauge_hold=self.gauge_holds[key]) for key in self.active_lens_envelopes]

    def pair_worklist(self, budget=DEFAULT_BUDGET):
        pair_worklist_capacity = self.pair_worklist_capacity(budget)
        choices = self.pair_worklist_candidates()
        pair_worklist = prepare_pair_worklist(choices, pair_worklist_capacity)
        audit = balance_pair_worklist(pair_worklist, pair_worklist_capacity)
        rows = []
        for item in pair_worklist.rows:
            key = item.propose_pair_worklist_line.key
            rows.append({**item.lens_envelope_reference(), **self.forecasts[key].serialize(),
                         'revision': self.active_lens_envelopes[key].edging_revision, 'impact': self.active_lens_envelopes[key].remake_priority,
                         'operational_evidence': pair_worklist_physical_readout(self.gauge_adjusted[key], self.forecasts[key].chosen, item, self.decentration_estimate_model.lens_envelope_reference)})
        return {'budget': budget, 'freeze': self.prescription_edition_window.prescription_edition_frozen_at.isoformat(), 'audit': audit,
                'model_validated': self.fitting_check_report.usable, 'rows': rows, 'districts': districts(pair_worklist)}

    def gauge_calibration_sheet(self):
        return gauge_shift_report(self.gauge_sheet, self.active_lens_envelopes, self.gauge_adjusted, self.gauge_holds, self.pair_worklist())

    def preview_pair_worklist(self, budget=DEFAULT_BUDGET):
        pair_worklist = self.pair_worklist(budget)
        return {'plan': pair_worklist, 'document': digest(pair_worklist), 'backcheck': self.fitting_check_report.serialize(),
                'replay': self.replay(budget), 'dataset': self.lens_envelope_population.counts(),
                'model': MODEL_LABEL, 'capacity_label': CAPACITY_LABEL, 'target': TARGET_NAME, 'channels': CHANNELS}

    def survey(self):
        return {'counts': self.lens_envelope_population.counts(), 'retries': self.lens_envelope_intake.lens_envelope_retries,
                'rejected': [asdict(entry) for entry in self.lens_envelope_intake.lens_envelope_rejections],
                'invalid_receipts': [asdict(entry) for entry in self.fitting_inspection_rejections],
                'invalid_comparisons': [asdict(entry) for entry in self.gauge_intake.rejections]}

    def detail(self, key):
        if key not in self.active_lens_envelopes:
            evidence = trace_prescription_edition(self.lens_envelope_population, key)
            return {'key': key, 'evidence': evidence} if evidence else None
        row = self.active_lens_envelopes[key]
        measurements = {label: value for (_, label, *_), value in zip(SIGNALS, row.values, strict=True)}
        gauge_area = self.gauge_sheet.area_row(row.bench_section)
        gauge = {'bias': round(self.gauge_sheet.bias_for(row.bench_section), 4), 'proven': self.gauge_sheet.proven(row.bench_section),
                 'support': gauge_area.support if gauge_area else 0, 'raw_decenter': row.values[0],
                 'corrected_decenter': self.gauge_adjusted[key].values[0], 'hold': self.gauge_holds[key]}
        return {'key': key, 'area': row.bench_section, 'cohort': row.refractive_class, 'due_at': row.rack_deadline.isoformat(),
                'evidence': trace_prescription_edition(self.lens_envelope_population, key), 'measurements': measurements,
                'indicators': explain_indicators(self.decentration_estimate_model.lens_envelope_reference, self.gauge_adjusted[key]),
                'gauge': gauge,
                'estimator': self.decentration_estimates[key].display(), 'review': self.forecasts[key].serialize()}

    def pair_worklist_channel_audit(self):
        from .optical_balance.service import operations_readout
        sheet = prepare_pair_worklist(self.pair_worklist_candidates(), self.pair_worklist_capacity(DEFAULT_BUDGET))
        fitting_inspection_outcomes = {key: decentration_estimate.value for key, decentration_estimate in self.decentration_estimates.items()}
        return operations_readout(sheet, fitting_inspection_outcomes)

    def features(self):
        return describe_decentration_estimate_inputs(self.decentration_estimate_model.lens_envelope_reference)

    def decentration_estimate_stability(self, key):
        from .decenter_boost.service import decentration_estimate_sensitivity
        lens_envelope = self.gauge_adjusted.get(key)
        return decentration_estimate_sensitivity(self.decentration_estimate_model, lens_envelope) if lens_envelope else None

    def stamps(self, key):
        from .prescription_locks.service import lens_envelope_offered_versions
        return lens_envelope_offered_versions(self.lens_envelope_population, self.lens_envelope_intake.records, key)

    def fitting_check_signal_summary(self):
        from .optics_signature.service import drift_report
        from .fit_holdout.service import fitting_check_register
        return {'population': drift_report(self.lens_envelope_population.decentration_estimate_training, self.active_lens_envelopes.values()),
                'cohorts': fitting_check_register(self.active_lens_envelopes.values(), self.decentration_estimates, self.fitting_check_report)}

    def alternatives(self, before, after):
        from .reground_pairs.service import scenario
        return scenario(self.pair_worklist_candidates(), self.pair_worklist_capacity(before), self.pair_worklist_capacity(after))
