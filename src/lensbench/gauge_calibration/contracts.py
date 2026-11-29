from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class GaugeComparison:
    """同副镜片的量具读数与基准读数比对记录。"""
    key: str
    bench_section: str
    gauge: float | None
    reference: float | None
    observed_at: datetime
    received_at: datetime


@dataclass(frozen=True, slots=True)
class GaugeComparisonRejection:
    line: int
    key: str
    reason: str


@dataclass(frozen=True, slots=True)
class GaugeComparisonIntake:
    records: tuple[GaugeComparison, ...]
    rejections: tuple[GaugeComparisonRejection, ...]
    retries: int = 0


@dataclass(frozen=True, slots=True)
class GaugeAreaCalibration:
    """单个片区的校正行：本区证据与合用后的校正值。"""
    bench_section: str
    support: int
    missing: int
    bias: float
    local_bias: float | None
    proven: bool


@dataclass(frozen=True, slots=True)
class GaugeCalibrationSheet:
    """本班量具校正单：按冻结时刻生效，晚到记录只进下一修订。"""
    areas: tuple[GaugeAreaCalibration, ...]
    pooled_bias: float
    fit_samples: int
    excluded: dict[str, int]
    retries: int
    frozen_at: datetime

    def area_row(self, bench_section):
        return next((row for row in self.areas if row.bench_section == bench_section), None)

    def bias_for(self, bench_section):
        row = self.area_row(bench_section)
        return row.bias if row is not None else self.pooled_bias

    def proven(self, bench_section):
        row = self.area_row(bench_section)
        return row is not None and row.proven
