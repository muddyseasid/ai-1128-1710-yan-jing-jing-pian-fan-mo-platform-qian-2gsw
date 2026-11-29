# 模拟业务单据

`lens_envelopes.csv` 保存眼镜镜片返磨台签的历史和当前单。`prescription_locks_receipts.csv` 保存历史回执，当前单刻意没有真值。`gauge_comparisons.csv` 保存同副镜片的量具与基准比对记录，供本班量具校正单使用。

样例含重复传输、同修订冲突、空读数、未来补录、迟到回执和新分类。比对记录另含空白读数、回验窗内比对和晚到比对。`phase` 确定分区，`locked` 和 `clearance` 是受理状态。退回原因可由 `/api/inbox` 或 `inbox` 命令复查。
