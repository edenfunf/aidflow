"""Demo scenario seeder (DEMO_MODE only; 系統管理者)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import Principal, require
from app.db.database import get_db
from app.db.models import Platform
from app.domain.case_states import InvalidTransitionError
from app.domain.permissions import Perm
from app.schemas.situation import GlobalOverviewResponse
from app.services import demo_seed_service, platform_service, situation_service
from app.services.case_service import CaseActionError

router = APIRouter(prefix="/v1", tags=["demo"])


@router.post("/demo/nantou", summary="Seed the 南投豪雨 demo scenario through the real pipeline")
def seed_nantou(force: bool = False, db: Session = Depends(get_db),
                principal: Principal = Depends(require(Perm.manage_platforms))) -> dict:
    if not settings.DEMO_MODE:
        raise HTTPException(status_code=403, detail="DEMO_MODE is off")
    try:
        return demo_seed_service.seed_nantou(db, force=force, actor=principal.actor_name)
    except demo_seed_service.DemoDataConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)


@router.get("/demo/nantou", summary="Locate the demo platform")
def get_demo(db: Session = Depends(get_db), _: Principal = Depends(require(Perm.view_console))) -> dict:
    p = demo_seed_service.find_demo_platform(db)
    if p is None:
        return {"exists": False}
    return {"exists": True, "platform_id": str(p.id), "slug": p.slug, "status": p.status}


@router.get("/overview", response_model=GlobalOverviewResponse, summary="Cross-platform overview", tags=["overview"])
def overview(db: Session = Depends(get_db), _: Principal = Depends(require(Perm.view_console))) -> GlobalOverviewResponse:
    return GlobalOverviewResponse(**situation_service.global_overview(db))


@router.post("/platforms/{platform_id}/demo", summary="Load the demo story into an existing platform (「帶入示範資料」)")
def seed_platform_demo(platform_id: uuid.UUID, replace: bool = False, db: Session = Depends(get_db),
                       principal: Principal = Depends(require(Perm.manage_platforms))) -> dict:
    if not settings.DEMO_MODE:
        raise HTTPException(status_code=403, detail="DEMO_MODE is off")
    platform = db.get(Platform, platform_id)
    if platform is None:
        raise HTTPException(status_code=404, detail="platform not found")
    try:
        return demo_seed_service.seed_into_platform(db, platform, replace=replace, actor=principal.actor_name)
    except demo_seed_service.DemoDataConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    except (CaseActionError, InvalidTransitionError):
        # the story was replayed onto cases that already went through it
        # (demo data loaded twice without ``replace``)
        db.rollback()
        raise HTTPException(status_code=409, detail="此平台已有示範案件，無法再次帶入；如要重新開始請選擇「取代現有示範資料」。")


@router.post("/platforms/prune", summary="Retire generated platforms (keeps the built-in demo)")
def prune_platforms(keep: int = Query(default=0, ge=0, le=1000), db: Session = Depends(get_db),
                    principal: Principal = Depends(require(Perm.manage_platforms))) -> dict:
    """Platforms holding a non-demo report or a LINE binding are never removed
    here (delete those one by one, after taking them offline)."""
    if not settings.DEMO_MODE:
        raise HTTPException(status_code=403, detail="DEMO_MODE is off")
    removed = platform_service.prune_generated(db, keep=keep, actor=principal.actor_name)
    return {"removed": removed, "count": len(removed)}
