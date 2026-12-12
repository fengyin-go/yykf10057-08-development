"""异常证据归档领域服务：把已确认的失败材料从活动台账持久转入归档台账。

生命周期：
1. transfer  转档：活动异常（已确认）→ 归档台账，编号沿用原登记编号，在线副本保留；
2. recall    调阅：复核入口凭归档编号取得与原报告对应的失败原因，留下调阅历史；
3. cleanup   二次清理：释放已无在办调阅的在线副本，清理按报告限定，不碰保留期内的其他报告；
4. revoke    撤销归档：取样有误撤回时，把指定一条退回活动台账，另一条仍留归档。

所有跨模块写入通过 store.edit_many 在同一事务内完成，避免两侧台账出现半成功状态。
"""
from __future__ import annotations

import time
from typing import Any

from app.services.base import BaseModuleService
from app.services.evidence import (
    ANOMALY_MODULE,
    ARCHIVE_MODULE,
    evidence_count,
    find_archive,
)
from app.store import store

REVIEW_MODULE = "archive_review"
OPEN_REVIEW_STATES = ("已受理",)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


class ArchiveService(BaseModuleService):
    MODULE = ARCHIVE_MODULE
    ENTITY = "异常归档"
    OPERATION_TERM = "确认归档"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "归档编号", "报告编号", "行号", "字段名", "异常原因",
        "归档时间", "归档状态", "在线副本", "调阅次数", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["归档编号", "报告编号", "异常原因"]
    STATUS_ORDER = ["已归档", "已撤销"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    # ------------------------------------------------------------------ 转档
    def transfer_confirmed_anomalies(self, report_ref: str | int) -> dict[str, Any]:
        """把报告下已确认的失败材料转档；编号沿用异常登记编号，保证报告与档案一致。"""
        key = str(report_ref)
        with store.edit_many([ANOMALY_MODULE, ARCHIVE_MODULE]) as buckets:
            anomalies = buckets[ANOMALY_MODULE]
            archives = buckets[ARCHIVE_MODULE]
            existing = {
                row.get("归档编号")
                for row in archives
                if str(row.get("报告编号")) == key
            }
            transferred = []
            for row in anomalies:
                if str(row.get("报告编号")) != key:
                    continue
                # 仅持久留档已确认的失败材料；草稿/待确认/已撤回不转档。
                if row.get("status") != "已确认":
                    continue
                archive_no = row.get("登记编号")
                if archive_no in existing:
                    # 重复转档幂等：已在归档台账的证据不重复建档。
                    continue
                record = {
                    "id": max((int(r.get("id", 0)) for r in archives), default=0) + 1,
                    "归档编号": archive_no,
                    "原异常ID": row.get("id"),
                    "报告编号": key,
                    "行号": row.get("行号", ""),
                    "字段名": row.get("字段名", ""),
                    "异常原因": row.get("异常原因", ""),
                    "归档时间": _now(),
                    "归档状态": "已归档",
                    "在线副本": "保留",
                    "调阅次数": "0",
                    "调阅历史": [],
                    "负责人": row.get("负责人", ""),
                    "附注": f"由异常明细 {archive_no} 转档",
                    "status": "已归档",
                    "pending": False,
                    "abnormal": True,
                }
                archives.append(record)
                existing.add(archive_no)
                # 活动台账保留在线副本，但打上归档标记，共存期只由归档侧计一条。
                row["已归档"] = True
                row["归档编号"] = archive_no
                transferred.append(record)
        return {
            "ok": True,
            "报告编号": key,
            "transferred": len(transferred),
            "archives": transferred,
            "evidence_count": evidence_count(key),
        }

    # ------------------------------------------------------------------ 调阅
    @staticmethod
    def _bucket_archive(buckets: dict[str, list[dict[str, Any]]], archive_no: str):
        """在归档桶内定位记录；edit_many 期间不能走 store.rows() 的 ContextVar 查找。"""
        return next(
            (row for row in buckets[ARCHIVE_MODULE] if row.get("归档编号") == archive_no),
            None,
        )

    def recall_evidence(
        self, archive_no: str, reviewer: str = "reviewer", reason: str = "复核调阅"
    ) -> dict[str, Any]:
        """复核入口：凭归档编号取得与原报告对应的失败原因，并登记调阅历史。"""
        reviewer = (reviewer or "reviewer").strip() or "reviewer"
        reason = (reason or "复核调阅").strip() or "复核调阅"
        with store.edit(ARCHIVE_MODULE):
            record = find_archive(archive_no)
            if record is None:
                return {"ok": False, "message": f"归档编号 {archive_no} 不存在"}
            history = record.setdefault("调阅历史", [])
            history.append(
                {
                    "时间": _now(),
                    "调阅人": reviewer,
                    "事由": reason,
                    "在线副本": record.get("在线副本"),
                }
            )
            record["调阅次数"] = str(len(history))
            return {
                "ok": True,
                "归档编号": record.get("归档编号"),
                "报告编号": record.get("报告编号"),
                "行号": record.get("行号"),
                "字段名": record.get("字段名"),
                "异常原因": record.get("异常原因"),
                "归档状态": record.get("归档状态"),
                "在线副本": record.get("在线副本"),
                "调阅次数": record.get("调阅次数"),
            }

    def open_review(self, archive_no: str, reviewer: str = "reviewer") -> dict[str, Any]:
        """受理复核调阅：在办调阅会挂住对应证据的在线副本，阻止二次清理释放。"""
        reviewer = (reviewer or "reviewer").strip() or "reviewer"
        with store.edit_many([ARCHIVE_MODULE, REVIEW_MODULE]) as buckets:
            record = self._bucket_archive(buckets, archive_no)
            if record is None:
                return {"ok": False, "message": f"归档编号 {archive_no} 不存在"}
            if record.get("归档状态") != "已归档":
                return {
                    "ok": False,
                    "message": f"归档编号 {archive_no} 状态为{record.get('归档状态')}，不可受理复核",
                }
            reviews = buckets[REVIEW_MODULE]
            open_review = next(
                (
                    r
                    for r in reviews
                    if r.get("归档编号") == archive_no and r.get("status") in OPEN_REVIEW_STATES
                ),
                None,
            )
            if open_review is not None:
                return {
                    "ok": True,
                    "message": "该证据已有在办复核，沿用原受理记录",
                    "review": open_review,
                }
            entry = {
                "id": max((int(r.get("id", 0)) for r in reviews), default=0) + 1,
                "归档编号": archive_no,
                "报告编号": record.get("报告编号"),
                "调阅人": reviewer,
                "受理时间": _now(),
                "办结时间": "",
                "调阅原因": record.get("异常原因", ""),
                "状态说明": "复核在办，在线副本保留",
                "登记编号": f"REVW-{archive_no}",
                "负责人": reviewer,
                "生效版本": "1.0",
                "附注": "",
                "status": "已受理",
                "pending": True,
                "abnormal": False,
            }
            reviews.append(entry)
            return {"ok": True, "message": "复核调阅已受理，在线副本予以保留", "review": entry}

    # --------------------------------------------------------------- 二次清理
    def cleanup_online_copies(self, report_ref: str | int) -> dict[str, Any]:
        """释放报告下已转档证据的在线副本；在办复核涉及的证据必须保留。

        清理范围严格限定在传入的报告编号，同一周期内仍在保留期的其他报告不会被触碰。
        """
        key = str(report_ref)
        with store.edit_many([ANOMALY_MODULE, ARCHIVE_MODULE, REVIEW_MODULE]) as buckets:
            archives = buckets[ARCHIVE_MODULE]
            reviews = buckets[REVIEW_MODULE]
            anomalies = buckets[ANOMALY_MODULE]

            blocked_nos = {
                r.get("归档编号")
                for r in reviews
                if r.get("status") in OPEN_REVIEW_STATES
            }
            released, blocked = [], []
            for record in archives:
                if str(record.get("报告编号")) != key:
                    continue
                if record.get("归档状态") != "已归档":
                    continue
                if record.get("在线副本") != "保留":
                    continue
                archive_no = record.get("归档编号")
                if archive_no in blocked_nos:
                    blocked.append(archive_no)
                    continue
                record["在线副本"] = "已释放"
                released.append(archive_no)

            # 仅释放本报告、且本次允许释放的在线副本；挂起证据的活动行原样保留。
            release_set = set(released)
            kept_anomalies = []
            for row in anomalies:
                if (
                    str(row.get("报告编号")) == key
                    and row.get("已归档")
                    and row.get("归档编号") in release_set
                ):
                    continue
                kept_anomalies.append(row)
            buckets[ANOMALY_MODULE] = kept_anomalies

        return {
            "ok": True,
            "报告编号": key,
            "released": len(released),
            "blocked": len(blocked),
            "released_archives": released,
            "blocked_archives": blocked,
            "evidence_count": evidence_count(key),
        }

    # --------------------------------------------------------------- 撤销归档
    def revoke_archived_evidence(
        self, archive_no: str, reviewer: str = "reviewer", reason: str = "取样有误撤回"
    ) -> dict[str, Any]:
        """凭归档编号撤销单条证据的归档：该条退回活动台账，同报告其他归档保持不动。"""
        reviewer = (reviewer or "reviewer").strip() or "reviewer"
        reason = (reason or "取样有误撤回").strip() or "取样有误撤回"
        with store.edit_many([ANOMALY_MODULE, ARCHIVE_MODULE, REVIEW_MODULE]) as buckets:
            record = self._bucket_archive(buckets, archive_no)
            if record is None:
                return {"ok": False, "message": f"归档编号 {archive_no} 不存在"}
            if record.get("归档状态") != "已归档":
                return {
                    "ok": False,
                    "message": f"归档编号 {archive_no} 已处于{record.get('归档状态')}，不能重复撤销",
                }

            # 在办复核须先办结，避免撤销后调阅失去已受理的证据。
            open_reviews = [
                r
                for r in buckets[REVIEW_MODULE]
                if r.get("归档编号") == archive_no and r.get("status") in OPEN_REVIEW_STATES
            ]
            if open_reviews:
                return {
                    "ok": False,
                    "message": f"归档编号 {archive_no} 存在 {len(open_reviews)} 条在办复核，请先办结再撤销",
                }

            key = str(record.get("报告编号"))
            anomalies = buckets[ANOMALY_MODULE]
            # 在线副本若已释放，按原证据内容重建活动行；若仍共存则复用原活动行。
            active = next(
                (
                    row
                    for row in anomalies
                    if row.get("归档编号") == archive_no and row.get("已归档")
                ),
                None,
            )
            if active is None:
                active = {
                    "id": max((int(r.get("id", 0)) for r in anomalies), default=0) + 1,
                    "报告编号": key,
                    "行号": record.get("行号", ""),
                    "字段名": record.get("字段名", ""),
                    "异常原因": record.get("异常原因", ""),
                    "登记编号": archive_no,
                    "负责人": reviewer,
                    "生效版本": "1.0",
                    "附注": f"撤销归档退回活动台账：{reason}",
                }
                anomalies.append(active)
            active["status"] = "待确认"
            active["pending"] = True
            active["abnormal"] = True
            active.pop("已归档", None)
            active["归档编号"] = archive_no
            active["附注"] = f"撤销归档退回活动台账：{reason}"

            record["归档状态"] = "已撤销"
            record["在线副本"] = "已退回活动台账"
            record["status"] = "已撤销"
            record["附注"] = f"{record.get('附注', '')}；撤销原因：{reason}；经办人：{reviewer}".strip("；")
            for review in buckets[REVIEW_MODULE]:
                if review.get("归档编号") == archive_no:
                    review["status"] = "已办结"
                    review["办结时间"] = _now()
                    review["状态说明"] = f"归档已撤销：{reason}"
                    review["pending"] = False

            return {
                "ok": True,
                "message": f"归档编号 {archive_no} 已撤销，证据退回活动台账",
                "report": key,
                "archive": record,
                "anomaly": active,
                "evidence_count": evidence_count(key),
            }

    # --------------------------------------------------------------- 报告视角
    def report_evidence_view(self, report_ref: str | int) -> dict[str, Any]:
        """同一报告下两条证据的实际归属（活动/归档）与历史调阅，一次查清。"""
        key = str(report_ref)
        report = store.find("report", int(key)) if key.isdigit() else None
        active = [
            row
            for row in store.rows(ANOMALY_MODULE)
            if str(row.get("报告编号")) == key
        ]
        archived = [
            row for row in store.rows(ARCHIVE_MODULE) if str(row.get("报告编号")) == key
        ]
        review_rows = [
            row
            for row in store.rows(REVIEW_MODULE)
            if str(row.get("报告编号")) == key
        ]
        placements = []
        for row in archived:
            archive_no = row.get("归档编号")
            still_active = any(a.get("归档编号") == archive_no or a.get("登记编号") == archive_no
                               for a in active)
            placements.append(
                {
                    "归档编号": archive_no,
                    "归属": "归档台账（在线副本保留）"
                    if row.get("在线副本") == "保留" and row.get("归档状态") == "已归档"
                    else "归档台账"
                    if row.get("归档状态") == "已归档"
                    else "已撤销归档（退回活动台账）",
                    "归档状态": row.get("归档状态"),
                    "在线副本": row.get("在线副本"),
                    "活动台账在列": still_active,
                    "调阅次数": row.get("调阅次数"),
                    "调阅历史": row.get("调阅历史", []),
                    "异常原因": row.get("异常原因"),
                }
            )
        archived_nos = {row.get("归档编号") for row in archived}
        for row in active:
            marker = row.get("归档编号") or row.get("登记编号")
            if marker in archived_nos:
                continue
            placements.append(
                {
                    "归档编号": marker,
                    "归属": "活动台账",
                    "归档状态": None,
                    "在线副本": None,
                    "活动台账在列": True,
                    "调阅次数": "0",
                    "调阅历史": [],
                    "异常原因": row.get("异常原因"),
                }
            )
        return {
            "ok": True,
            "报告编号": key,
            "report_found": report is not None,
            "evidence_count": evidence_count(key),
            "active_count": sum(1 for a in active if not a.get("已归档")),
            "archived_count": sum(1 for a in archived if a.get("归档状态") == "已归档"),
            "placements": placements,
            "reviews": review_rows,
        }
