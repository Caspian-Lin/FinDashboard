"""Registered daily close-only total return benchmarks."""

CSI_TOTAL_RETURN_BENCHMARKS = (
    ("H00300.CSI", "沪深300全收益"),
    ("H00852.CSI", "中证1000全收益"),
)
CSI_TOTAL_RETURN_CODES = frozenset(code for code, _ in CSI_TOTAL_RETURN_BENCHMARKS)
DAILY_CLOSE_TOTAL_RETURN = "total_return_daily_close"
