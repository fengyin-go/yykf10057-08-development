"""失败证据归档工作流端点：转档、调阅、复核受理、二次清理、撤销归档与报告视角查册。"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services import service_for

router = APIRouter(prefix="/api/archive", tags=["异常证据归档"])


class RevokePayload(BaseModel):
    reviewer: str = Field(default="reviewer", min_length=1)
    reason: str = Field(default="取样有误撤回", min_length=1)


def _archive_service():
    return service_for("archive")


@router.post("/transfer", response_model=ActionResult)
def transfer_anomalies(
    report_id: int = Query(..., ge=1, description="校验报告ID"),
) -> ActionResult:
    """把报告下已确认的失败材料转档；归档编号沿用原异常登记编号。"""
    result = _archive_service().transfer_confirmed_anomalies(report_id)
    return ActionResult(ok=result["ok"], message=f"已转档 {result['transferred']} 条失败证据", entry=result)


@router.get("/evidence/{archive_no}", response_model=ActionResult)
def recall_evidence(
    archive_no: str,
    reviewer: str = Query(default="reviewer", description="调阅人"),
    reason: str = Query(default="复核调阅", description="调阅事由"),
) -> ActionResult:
    """复核入口：凭归档编号调阅失败原因，返回内容与原报告记录一致并登记调阅历史。"""
    result = _archive_service().recall_evidence(archive_no, reviewer, reason)
    if not result.get("ok"):
        return ActionResult(ok=False, message=result["message"])
    return ActionResult(ok=True, message="调阅成功，失败原因与原报告一致", entry=result)


@router.post("/reviews", response_model=ActionResult)
def open_review(
    archive_no: str = Query(..., description="归档编号"),
    reviewer: str = Query(default="reviewer", description="复核员"),
) -> ActionResult:
    """受理复核调阅；在办期间对应证据的在线副本不允许被二次清理释放。"""
    result = _archive_service().open_review(archive_no, reviewer)
    return ActionResult(ok=result["ok"], message=result["message"], entry=result)


@router.post("/cleanup", response_model=ActionResult)
def cleanup_online_copies(
    report_id: int = Query(..., ge=1, description="限定清理的校验报告ID"),
) -> ActionResult:
    """归档二次清理：仅释放指定报告下无在办调阅的在线副本，不触碰其他报告。"""
    result = _archive_service().cleanup_online_copies(report_id)
    message = f"已释放 {result['released']} 条在线副本"
    if result["blocked"]:
        message += f"，{result['blocked']} 条因在办复核挂起保留"
    return ActionResult(ok=True, message=message, entry=result)


@router.post("/revoke", response_model=ActionResult)
def revoke_archive(payload: RevokePayload, archive_no: str = Query(..., description="归档编号")) -> ActionResult:
    """撤销单条证据的归档（取样有误撤回）：该条退回活动台账，同报告其他归档保留。"""
    result = _archive_service().revoke_archived_evidence(archive_no, payload.reviewer, payload.reason)
    return ActionResult(ok=result["ok"], message=result["message"], entry=result)


@router.get("/reports/{report_id}", response_model=ActionResult)
def report_archive_view(report_id: int) -> ActionResult:
    """同一报告下各条证据的实际归属、在线副本状态与历史调阅汇总。"""
    result = _archive_service().report_evidence_view(report_id)
    return ActionResult(ok=True, message="查询成功", entry=result)
