"""导视 v2 迁移/回执/应急换向的模块别名路由。

与 /api/exhibition/signage/* 等价，挂在 /api/signage/* 下，方便按模块名调用。
必须注册在通用资源路由之前，否则 /api/signage/audit 会被当成 entry_id 解析。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import exhibition

signage_router = APIRouter(prefix="/api/signage", tags=["导视 v2"])


class PointOwnershipBody(BaseModel):
    venue_name: str = ""
    point_name: str = ""


class RedirectBody(BaseModel):
    incident_id: int | str
    signage_id: int | None = None
    signage_reg_no: str = ""
    venue_name: str = ""
    point_name: str = ""
    original_install_no: str = ""
    direction: str = "反向"
    temporary: bool = True


class InstallContinueBody(BaseModel):
    direction: str = ""


@signage_router.post("/migrate")
def migrate(dry_run: bool = False) -> dict:
    return exhibition.migrate_signage_points(dry_run=dry_run)


@signage_router.get("/point-receipt")
def point_receipt(
    venue_name: str = "",
    point_name: str = "",
    venue: str = "",
    point: str = "",
    场馆名称: str = "",
    点位名称: str = "",
) -> dict:
    result = exhibition.signage_point_receipt(
        venue_name or 场馆名称 or venue,
        point_name or 点位名称 or point,
    )
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@signage_router.get("/legacy-receipt/{reg_no}")
def legacy_receipt(reg_no: str) -> dict:
    result = exhibition.signage_legacy_receipt(reg_no)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@signage_router.post("/redirect")
def create_redirect(payload: RedirectBody) -> dict:
    result = exhibition.create_emergency_redirect(
        payload.incident_id,
        signage_id=payload.signage_id,
        venue_name=payload.venue_name,
        point_name=payload.point_name,
        original_install_no=payload.original_install_no,
        direction=payload.direction,
        temporary=payload.temporary,
        signage_reg_no=payload.signage_reg_no,
    )
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result)
    return result


@signage_router.post("/redirect/{redirect_id}/revoke")
def revoke_redirect(redirect_id: int) -> dict:
    result = exhibition.revoke_redirect(redirect_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@signage_router.post("/install/{install_id}/continue")
def continue_install(install_id: int, payload: InstallContinueBody | None = None) -> dict:
    direction = payload.direction if payload else ""
    result = exhibition.continue_signage_install(install_id, direction=direction)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result)
    return result


@signage_router.get("/audit")
def audit() -> dict:
    return exhibition.signage_change_audit()


@signage_router.get("/incident/{incident_id}/receipt")
def incident_receipt(incident_id: int) -> dict:
    result = exhibition.incident_signage_receipt(incident_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@signage_router.post("/{signage_id}/ownership")
def confirm_ownership(signage_id: int, payload: PointOwnershipBody) -> dict:
    result = exhibition.confirm_point_ownership(
        signage_id, payload.venue_name, payload.point_name)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result
