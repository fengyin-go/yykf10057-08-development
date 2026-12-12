"""归档复核调阅台账：记录复核入口对归档证据的受理与办结，在办记录挂住在线副本。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ArchiveReviewService(BaseModuleService):
    MODULE = "archive_review"
    ENTITY = "归档复核"
    OPERATION_TERM = "办结复核"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "归档编号", "报告编号", "调阅人", "受理时间", "办结时间",
        "调阅原因", "状态说明", "登记编号", "负责人", "生效版本", "附注",
    ]
    REQUIRED_FIELDS = ["归档编号", "报告编号", "调阅人"]
    STATUS_ORDER = ["已受理", "已办结"]
    ACTION_RULES = {"办结复核": "已办结"}
    NEGATIVE_ACTIONS: list[str] = []
