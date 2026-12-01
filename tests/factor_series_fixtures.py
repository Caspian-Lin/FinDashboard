"""在隔离目录中写入因子序列测试工件。"""

from dataclasses import replace
from pathlib import Path

from finboard_data.factor_series_store import write_series_artifact
from finboard_persistence import FactorSeriesRecord


def write_test_series(root: Path, record: FactorSeriesRecord) -> FactorSeriesRecord:
    artifact = write_series_artifact(root, record.series_key, record.values)
    return replace(record, artifact_relpath=artifact.relpath, content_checksum=artifact.checksum)
