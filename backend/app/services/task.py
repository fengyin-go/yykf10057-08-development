"""校验任务领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用；
管道路由：task→claim→rule→report→anomaly，失败经 retry→quarantine。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.evidence import evidence_count, evidence_for_report
from app.store import store


class TaskService(BaseModuleService):
    MODULE = "task"
    ENTITY = "校验任务"
    OPERATION_TERM = "提交任务"
    ACTION_HOLD = None
    LIST_FIELDS = ["数据集编号", "规则集编号", "提交时间", "优先级", "登记编号", "负责人", "生效版本", "附注"]
    REQUIRED_FIELDS = ["数据集编号", "规则集编号", "提交时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交任务": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def pipeline_snapshot(self, task_id: int) -> dict[str, Any]:
        """返回一个任务的全管道快照：进度、报告、异常等。"""
        entry = store.find(self.MODULE, task_id)
        if entry is None:
            return {"task_id": task_id, "found": False}
        claims = [r for r in store.rows("claim") if str(r.get("任务编号")) == str(task_id)]
        reports = [r for r in store.rows("report") if str(r.get("任务编号")) == str(task_id)]
        # 异常证据统一从活动台账+归档台账查册，转档/清理后复核结果仍与原报告对得上。
        anomalies: list[dict[str, Any]] = []
        for rpt in reports:
            anomalies.extend(evidence_for_report(rpt.get("id")))
        progress = next(
            (p for p in store.rows("progress") if str(p.get("任务编号")) == str(task_id)), None
        )
        quarantines = [
            q for q in store.rows("quarantine") if str(q.get("任务编号")) == str(task_id)
        ]
        return {
            "task": entry,
            "claims": claims,
            "reports": reports,
            "anomaly_count": sum(evidence_count(rpt.get("id")) for rpt in reports),
            "anomalies": anomalies,
            "progress": progress,
            "quarantines": quarantines,
            "found": True,
        }

    def mark_executed(self, task_id: int) -> dict[str, Any]:
        """标记任务已在管道中执行。"""
        entry = store.find(self.MODULE, task_id)
        if entry is None:
            return {"ok": False, "message": f"任务 {task_id} 不存在"}
        with store.edit(self.MODULE):
            entry["pending"] = False
            # 在附注中记录执行信息
            rows = store.rows(self.MODULE)
            for row in rows:
                if row.get("id") == task_id:
                    row["附注"] = f"管道已执行"
                    return {"ok": True, "task": row}
        return {"ok": False, "message": "标记失败"}
