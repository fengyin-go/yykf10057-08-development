"""失败证据统一查册：活动台账（anomaly）与归档台账（archive）之间的唯一索引入口。

设计约束：
- 同一条失败证据在“在线材料与档案共存”期间只计一条；
- 已迁入归档、在线副本尚未释放的证据，由归档侧计数，活动台账中的副本不再计入；
- 在线副本释放后，证据仍可凭归档编号从归档台账调阅，校验报告继续可用。
"""
from __future__ import annotations

from typing import Any

from app.store import store

ARCHIVE_MODULE = "archive"
ANOMALY_MODULE = "anomaly"


def find_archive(archive_no: str) -> dict[str, Any] | None:
    """按归档编号定位归档记录（含已撤销归档的留痕记录）。"""
    return next(
        (
            row
            for row in store.rows(ARCHIVE_MODULE)
            if row.get("归档编号") == archive_no
        ),
        None,
    )


def find_by_archive_no(archive_no: str) -> dict[str, Any] | None:
    """归档编号在两侧台账的统一查册：归档优先，其次活动台账。"""
    archived = find_archive(archive_no)
    if archived is not None:
        return archived
    return next(
        (
            row
            for row in store.rows(ANOMALY_MODULE)
            if row.get("归档编号") == archive_no
        ),
        None,
    )


def evidence_for_report(report_ref: str | int) -> list[dict[str, Any]]:
    """返回报告下的全部失败证据，活动与归档两侧去重，同一条证据只出现一次。"""
    key = str(report_ref)
    active = [
        row
        for row in store.rows(ANOMALY_MODULE)
        if str(row.get("报告编号")) == key and not row.get("已归档")
    ]
    archived = [
        row
        for row in store.rows(ARCHIVE_MODULE)
        if str(row.get("报告编号")) == key and row.get("归档状态") != "已撤销"
    ]
    return active + archived


def evidence_count(report_ref: str | int) -> int:
    """报告下仍有效的失败证据条数（共存期不重复计数）。"""
    return len(evidence_for_report(report_ref))
