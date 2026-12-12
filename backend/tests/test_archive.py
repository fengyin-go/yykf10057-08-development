"""归档旧异常证据全流程：转档 → 复核调阅/受理 → 二次清理冲突 → 撤销归档。

每个用例把共享 store 单例指向独立 sqlite 文件，服务之间仍走同一单例，
连接按次打开，因此只需更换路径并重建表结构即可完成隔离。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.routers import archive as archive_router
from app.services import service_for
from app.services.evidence import evidence_count
from app.store import store


class ArchiveWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        store.path = Path(self.temp) / "archive-test.sqlite3"
        # 重建空库与种子表。
        import sqlite3
        with sqlite3.connect(store.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            from app.seed import SEED_ROWS
            import json
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
            )
        self.router = archive_router
        self.archive = service_for("archive")
        self.anomaly = service_for("anomaly")
        self.report = service_for("report")
        self.review = service_for("archive_review")

    def _make_report(self, report_id: int, task_ref: str):
        with store.edit("report"):
            store.rows("report").append({
                "id": report_id,
                "任务编号": task_ref,
                "校验行数": "10",
                "通过行数": "8",
                "异常行数": "2",
                "登记编号": f"RPT-{task_ref}",
                "负责人": "pipeline",
                "生效版本": "1.0",
                "附注": "归档场景夹具",
                "status": "已确认",
                "pending": False,
                "abnormal": True,
            })

    def _make_anomaly(self, report_id: int, reg_no: str, reason: str, row_no: str):
        with store.edit("anomaly"):
            rows = store.rows("anomaly")
            rows.append({
                "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
                "报告编号": str(report_id),
                "行号": row_no,
                "字段名": "采样值",
                "异常原因": reason,
                "登记编号": reg_no,
                "负责人": "pipeline",
                "生效版本": "1.0",
                "附注": "",
                "status": "已确认",
                "pending": False,
                "abnormal": True,
            })

    # ------------------------------------------------------------ 主场景
    def test_report17_full_archive_lifecycle(self):
        # 报告 17 的 R4、R7 两条已确认旧异常；报告 18 同周期仍在保留期。
        self._make_report(17, "TASK-17")
        self._make_anomaly(17, "R4", "规则[取值范围]校验失败: 越界", "4")
        self._make_anomaly(17, "R7", "规则[非空]校验失败: 空值", "7")
        self._make_report(18, "TASK-18")
        self._make_anomaly(18, "R9", "规则[类型]校验失败: 类型不符", "9")

        # 1) 转档：编号必须与原登记编号一致，在线副本先共存。
        result = self.archive.transfer_confirmed_anomalies(17)
        self.assertTrue(result["ok"])
        self.assertEqual(result["transferred"], 2)
        archive_rows = service_for("archive").list_entries(size=200)[0]
        self.assertEqual({r["归档编号"] for r in archive_rows}, {"R4", "R7"})
        for record in archive_rows:
            self.assertEqual(record["报告编号"], "17")
            self.assertEqual(record["归档状态"], "已归档")
            self.assertEqual(record["在线副本"], "保留")
        # 共存期两条已迁入归档的异常只计两条。
        self.assertEqual(evidence_count(17), 2)

        # 2) 复核员用原归档编号调阅，失败原因与原报告记录对得上。
        recalled = self.router.recall_evidence("R4", reviewer="审查员甲", reason="复核 R4")
        self.assertTrue(recalled.ok, recalled.message)
        self.assertEqual(recalled.entry["异常原因"], "规则[取值范围]校验失败: 越界")
        self.assertEqual(recalled.entry["报告编号"], "17")
        missing = self.router.recall_evidence("NO-SUCH-NO", reviewer="审查员甲", reason="复核")
        self.assertFalse(missing.ok)

        # 3) 受理复核调阅，在办期间在线副本被挂住。
        opened = self.router.open_review(archive_no="R4", reviewer="审查员甲")
        self.assertTrue(opened.ok, opened.message)
        review_rows = self.review.list_entries(size=200)[0]
        self.assertEqual(len(review_rows), 1)
        self.assertEqual(review_rows[0]["status"], "已受理")
        # 重复受理幂等，不新增在办记录。
        self.archive.open_review("R4", reviewer="审查员甲")
        self.assertEqual(len(self.review.list_entries(size=200)[0]), 1)

        # 4) 清理端正准备释放在线副本：R4 在办须保留，R7 可释放。
        cleanup = self.router.cleanup_online_copies(report_id=17)
        self.assertTrue(cleanup.ok)
        self.assertEqual(cleanup.entry["released"], 1)
        self.assertEqual(cleanup.entry["blocked"], 1)
        self.assertEqual(cleanup.entry["blocked_archives"], ["R4"])
        # 仍在办理的调阅没有失去已受理的失败证据。
        r4_after = self.archive.recall_evidence("R4", reviewer="审查员甲")
        self.assertTrue(r4_after["ok"])
        self.assertEqual(r4_after["在线副本"], "保留")
        r7 = next(
            r for r in service_for("archive").list_entries(size=200)[0]
            if r["归档编号"] == "R7"
        )
        self.assertEqual(r7["在线副本"], "已释放")
        # 活动台账只剩 R4 的在线副本，R7 已迁出。
        active_17 = [
            a for a in self.anomaly.list_entries(size=200)[0] if a.get("报告编号") == "17"
        ]
        self.assertEqual({a["登记编号"] for a in active_17}, {"R4"})
        self.assertTrue(active_17[0]["已归档"])
        # 证据总数仍是两条，报告统计继续可用。
        self.assertEqual(evidence_count(17), 2)
        quality = service_for("quality").compute_report_quality(17)
        self.assertEqual(quality["anomaly_count"], 2)
        self.assertEqual({a["归档编号"] for a in quality["anomalies"]}, {"R4", "R7"})

        # 5) 本轮清理不碰同一周期内仍在保留期的报告 18。
        untouched = [
            a for a in self.anomaly.list_entries(size=200)[0] if a.get("报告编号") == "18"
        ]
        self.assertEqual(len(untouched), 1)
        self.assertNotIn("已归档", untouched[0])
        self.assertEqual(evidence_count(18), 1)

        # 6) 两条失败确因取样有误撤回：对 R4 发出撤销归档，R7 留在归档。
        #    在办复核未办结时拒绝撤销，防止调阅失去已受理证据。
        blocked_revoke = self.archive.revoke_archived_evidence("R4", reviewer="复核员乙")
        self.assertFalse(blocked_revoke["ok"])
        # 办结 R4 的复核后再撤销。
        with store.edit("archive_review"):
            for row in store.rows("archive_review"):
                if row.get("归档编号") == "R4":
                    row["status"] = "已办结"
                    row["pending"] = False
        revoked = self.router.revoke_archive(
            self.router.RevokePayload(reviewer="复核员乙", reason="取样有误撤回"),
            archive_no="R4",
        )
        self.assertTrue(revoked.ok, revoked.message)
        active_now = [
            a for a in self.anomaly.list_entries(size=200)[0] if a.get("报告编号") == "17"
        ]
        r4_active = next(a for a in active_now if a["登记编号"] == "R4")
        self.assertEqual(r4_active["status"], "待确认")
        self.assertTrue(r4_active["pending"])
        self.assertNotIn("已归档", r4_active)
        # R7 仍在归档中，报告下证据依旧两条（一条活动、一条归档）。
        self.assertEqual(evidence_count(17), 2)
        archived_nos = {
            r["归档编号"]: r for r in service_for("archive").list_entries(size=200)[0]
        }
        self.assertEqual(archived_nos["R7"]["归档状态"], "已归档")
        self.assertEqual(archived_nos["R4"]["归档状态"], "已撤销")

        # 7) 同一报告视角可查两条的实际归属与历史调阅。
        view = self.router.report_archive_view(report_id=17)
        self.assertTrue(view.ok)
        self.assertEqual(view.entry["active_count"], 1)
        self.assertEqual(view.entry["archived_count"], 1)
        placements = {p["归档编号"]: p for p in view.entry["placements"]}
        self.assertIn("活动台账", placements["R4"]["归属"])
        self.assertEqual(placements["R7"]["归属"], "归档台账")
        self.assertGreaterEqual(int(placements["R4"]["调阅次数"]), 2)
        self.assertTrue(placements["R4"]["调阅历史"])

    def test_transfer_only_archives_confirmed_and_is_idempotent(self):
        self._make_report(21, "TASK-21")
        self._make_anomaly(21, "A1", "已确认失败", "1")
        # 草稿状态的异常不得被转档。
        with store.edit("anomaly"):
            store.rows("anomaly").append({
                "id": max((int(r.get("id", 0)) for r in store.rows("anomaly")), default=0) + 1,
                "报告编号": "21", "行号": "2", "字段名": "x", "异常原因": "草稿失败",
                "登记编号": "A2", "负责人": "pipeline", "生效版本": "1.0", "附注": "",
                "status": "草稿", "pending": True, "abnormal": True,
            })
        first = self.archive.transfer_confirmed_anomalies(21)
        self.assertEqual(first["transferred"], 1)
        second = self.archive.transfer_confirmed_anomalies(21)
        self.assertEqual(second["transferred"], 0)
        self.assertEqual(
            {r["归档编号"] for r in service_for("archive").list_entries(size=200)[0]},
            {"A1"},
        )

    def test_cleanup_after_release_keeps_report_recall_working(self):
        self._make_report(22, "TASK-22")
        self._make_anomaly(22, "B1", "规则失败原因 X", "3")
        self.archive.transfer_confirmed_anomalies(22)
        cleanup = self.archive.cleanup_online_copies(22)
        self.assertEqual(cleanup["released"], 1)
        # 在线副本已删，凭归档编号仍能取得与原报告对应的失败原因。
        recalled = self.archive.recall_evidence("B1", reviewer="审查员")
        self.assertTrue(recalled["ok"])
        self.assertEqual(recalled["异常原因"], "规则失败原因 X")
        self.assertEqual(recalled["报告编号"], "22")
        # 活动台账已无该报告数据，但报告质量统计仍计这一条。
        self.assertFalse(
            [a for a in self.anomaly.list_entries(size=200)[0] if a.get("报告编号") == "22"]
        )
        self.assertEqual(service_for("quality").compute_report_quality(22)["anomaly_count"], 1)

    def test_revoke_reinstates_anomaly_after_online_copy_released(self):
        self._make_report(23, "TASK-23")
        self._make_anomaly(23, "C1", "取样问题", "5")
        self.archive.transfer_confirmed_anomalies(23)
        self.archive.cleanup_online_copies(23)
        result = self.archive.revoke_archived_evidence("C1", reviewer="复核员", reason="取样有误")
        self.assertTrue(result["ok"], result.get("message"))
        active = [
            a for a in self.anomaly.list_entries(size=200)[0] if a.get("报告编号") == "23"
        ]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["登记编号"], "C1")
        self.assertEqual(active[0]["status"], "待确认")
        # 撤销留痕：归档记录仍可查，状态为已撤销，证据只计一条。
        self.assertEqual(evidence_count(23), 1)
        # 已撤销的归档不能再次撤销。
        again = self.archive.revoke_archived_evidence("C1")
        self.assertFalse(again["ok"])

    def test_review_hold_blocks_cleanup_but_other_report_unaffected(self):
        self._make_report(31, "TASK-31")
        self._make_report(32, "TASK-32")
        self._make_anomaly(31, "D1", "原因一", "1")
        self._make_anomaly(32, "D2", "原因二", "2")
        self.archive.transfer_confirmed_anomalies(31)
        self.archive.transfer_confirmed_anomalies(32)
        self.archive.open_review("D1", reviewer="审查员甲")
        cleanup_31 = self.archive.cleanup_online_copies(31)
        self.assertEqual(cleanup_31["released"], 0)
        self.assertEqual(cleanup_31["blocked"], 1)
        # 对报告 32 的清理只动 32，不波及 31 的挂起证据。
        cleanup_32 = self.archive.cleanup_online_copies(32)
        self.assertEqual(cleanup_32["released"], 1)
        self.assertEqual(cleanup_32["blocked"], 0)
        d1 = next(
            r for r in service_for("archive").list_entries(size=200)[0]
            if r["归档编号"] == "D1"
        )
        self.assertEqual(d1["在线副本"], "保留")


if __name__ == "__main__":
    unittest.main()
