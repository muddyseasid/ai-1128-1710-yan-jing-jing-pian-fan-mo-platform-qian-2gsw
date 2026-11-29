# 眼镜镜片返磨台签数据约定

| 读数列 | 含义与单位 | 合理区间 |
| --- | --- | --- |
| `decenter` | 初检偏心/mm | 0–5 |
| `edge_mm` | 边厚余量/mm | 0.5–6 |
| `sphere_abs` | 球镜绝对值/D | 0–11 |

原始单据列依次为 `order_envelope, edging_revision, bench_section, refractive_class, inspected_at, technician_received, rack_deadline, clamp_units, remake_priority, prescription_pending, pairing_verified, bench_period`，回执列为 `order_envelope, edging_revision, fitted_at, result_received, assembly_decenter_mm`。接收端也识别接口的通用列名。业务单号和修订为业务键，保留单号前导零。时间要求偏移量并归一 UTC。`observed_at` 是现场事实发生点，`received_at` 是系统可用点。当前单据按冻结时刻选择可见修订。历史单据按首份单据的观测时刻再加 2 小时冻结预测输入，回传结果按训练或验证截止确认。标签需晚于读数，重复取值不同的结果退回查验。训练截止与回验开始之间保留两天隔离。

## 估计与回验

模型是梯度提升回归。以训练中位数做缺省值，以训练窗口的 `outer_quantile` 尺度缩放连续读数。缺失单独编码。派生特征为「抵扣偏心后可用边厚」和「镜度加权初检偏心」，仅使用同一次冻结可见的读数，并在详情标出补值依赖。类别用当前训练支持编码，未识别类别仅回读汇总基线并转待核。回验用按时间隔离的留出窗。对照基线使用 `median` 并按分组样本量向全局值收缩。分桶记录预测均值、观测均值与样本数，空桶保留空值。保守区间来自留出窗绝对误差的顺序统计量，描述历史误差范围。回验样本不足或损失恶化时可以按历史基线排队，界面会显示依据来源。

## 量具校正

`gauge_comparisons.csv` 保存同副镜片的量具读数 `gauge_decenter_mm` 与基准读数 `reference_decenter_mm` 比对记录，列为 `order_envelope, bench_section, gauge_decenter_mm, reference_decenter_mm, observed_at, received_at`。偏差取「量具 − 基准」。空白读数仍标缺，不参与拟合也不按零计。拟合窗口与模型训练同界，并允许回验窗结束之后、冻结之前收到的本班比对；落入隔离带或回验窗的比对整窗隔离，晚于冻结时刻到达的比对只进下一修订。重复传输只计一次。片区偏差按本区中位数以 `GAUGE_PRIOR_WEIGHT` 向全局合用值收缩，各片区合用证据能减少停工；本区样本达到 `GAUGE_MIN_SUPPORT` 视为证据充分。校正值同时用于偏心回归输入和边厚裁决：当前单据的初检偏心按片区校正值拉回基准尺度后再估值和裁决。靠校正才达到边厚线的整副，本区证据不足时仍以 `calibration_unproven` 留置。`GET /api/gauge-calibration` 给出校正生效的片区和因此留置的整副。

## 核发

对留置和闭窗单据不消耗资源。边厚越紧且预计偏心越高越优先，同副夹具占用记入权重。同分以时窗及单号稳定决胜。调度检查全局额度、片区上限、分类上限及三个专门渠道。高折射片须成对占用夹位，边厚余量不足时整副留置。需求量、渠道占用和留储量分别对账。计划行与归档版本都附带「返磨镜片有效余量」的业务证据，来自当前可用读数和预测，补值字段单列。留置单不计算业务量。历史重算按「同工位视光复核批」和当时可见的输入，对比同预算下历史基线与预测策略覆盖的风险。重算统计是离线回放。

所有数据为可随代码分发的模拟业务单据，时点和读数区间用于业务演练。
