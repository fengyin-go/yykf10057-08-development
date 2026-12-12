"""质量统计领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用；
管道路由：quality(质量统计) 汇总通过率/异常率。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.evidence import evidence_count, evidence_for_report
from app.store import store


class QualityService(BaseModuleService):
    MODULE = "quality"
    ENTITY = "质量统计"
    OPERATION_TERM = "确认统计"
    ACTION_HOLD = None
    LIST_FIELDS = ["统计周期", "总校验量", "通过率", "异常率", "登记编号", "负责人", "生效版本", "附注"]
    REQUIRED_FIELDS = ["统计周期", "总校验量", "通过率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认统计": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def aggregate_pipeline_stats(self) -> dict[str, Any]:
        """汇总全部管道执行的质量统计：通过率、异常率、隔离率。"""
        all_reports = store.rows("report")
        total_checked = sum(
            int(r.get("校验行数", "0")) for r in all_reports
            if str(r.get("校验行数", "0")).isdigit()
        )
        total_passed = sum(
            int(r.get("通过行数", "0")) for r in all_reports
            if str(r.get("通过行数", "0")).isdigit()
        )
        total_failed = sum(
            int(r.get("异常行数", "0")) for r in all_reports
            if str(r.get("异常行数", "0")).isdigit()
        )
        pass_rate = round(total_passed / total_checked * 100, 2) if total_checked > 0 else 0
        anomaly_rate = round(total_failed / total_checked * 100, 2) if total_checked > 0 else 0

        all_tasks = store.rows("task")
        # 已归档的失败证据仍计入质量统计，归档台账与活动台账通过统一查册去重。
        anomaly_records: list[dict[str, Any]] = []
        for rpt in all_reports:
            anomaly_records.extend(evidence_for_report(rpt.get("id")))
        quarantine_records = [
            r for r in store.rows("quarantine") if r.get("status") == "已确认"
        ]

        return {
            "total_tasks": len(all_tasks),
            "total_reports": len(all_reports),
            "total_checked_rows": total_checked,
            "total_passed_rows": total_passed,
            "total_failed_rows": total_failed,
            "pass_rate_percent": pass_rate,
            "anomaly_rate_percent": anomaly_rate,
            "total_anomalies": len(anomaly_records),
            "quarantined_tasks": len(quarantine_records),
        }

    def compute_report_quality(self, report_id: int) -> dict[str, Any]:
        """计算单个报告的通过率和异常率。"""
        report = store.find("report", report_id)
        if report is None:
            return {"report_id": report_id, "found": False}
        total = int(report.get("校验行数", "0"))
        passed = int(report.get("通过行数", "0"))
        failed = int(report.get("异常行数", "0"))
        pass_rate = round(passed / total * 100, 2) if total > 0 else 0
        anomaly_rate = round(failed / total * 100, 2) if total > 0 else 0
        # 在线副本释放后仍可从归档台账取得该报告的失败证据，报告统计不中断。
        anomalies = evidence_for_report(report_id)
        return {
            "report": report,
            "total": total,
            "passed": passed,
            "failed": failed,
            "pass_rate": pass_rate,
            "anomaly_rate": anomaly_rate,
            "anomaly_count": evidence_count(report_id),
            "anomalies": anomalies,
            "found": True,
        }
