"""模型配置（BYOK）：一个工作空间可以有多档，对话页当场切换。

三条设计约束：

1. **平台额度是一档，但它不暴露端点**。试用用户看得到"平台额度（试用）· 还剩 N 次"，
   看不到站点用的 Base URL 与模型名 —— 那是站长的配置，不是他的。
2. **Key 只进不出**。落库存密文，接口只回显 ``sk-ab…wxyz`` 形式的掩码。
3. **没有第二套入口**。旧的 ``/settings/llm``（单档）已随 0005 迁移删除，
   读写配置只有 ``/settings/models`` 这一组接口。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Auditor
from app.config import settings
from app.deps import Principal, get_auditor, get_principal, get_session
from app.engine.llm import probe_endpoint
from app.models import ModelProfile, Workspace
from app.netguard import UnsafeUrlError, check_base_url
from app.quota import limit, remaining
from app.schemas import (
    LlmTestOut,
    ModelProfileIn,
    ModelProfileListOut,
    ModelProfileOut,
    PlatformProfileOut,
)
from app.security import get_secret_box

router = APIRouter(prefix="/settings", tags=["settings"])

PLATFORM_LABEL = "平台额度（试用）"


def _safe_base_url(url: str) -> str:
    """校验用户填的模型端点：不允许指向内网（BYOK 的 SSRF 面）。"""
    try:
        return check_base_url(url, allow_private=settings.llm_allow_private_hosts)
    except UnsafeUrlError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


def _mask(key: str) -> str:
    if len(key) <= 10:
        return "已配置"
    return f"{key[:5]}…{key[-4:]}"


def _to_out(row: ModelProfile) -> ModelProfileOut:
    plaintext = get_secret_box().decrypt(row.api_key_enc or "")
    return ModelProfileOut(
        id=row.id,
        label=row.label or "我的模型",
        base_url=row.base_url,
        model=row.model,
        api_key_masked=_mask(plaintext),
        created_at=row.created_at,
        last_used_at=row.last_used_at,
    )


async def profiles_of(session: AsyncSession, workspace_id: int) -> list[ModelProfile]:
    result = await session.scalars(
        select(ModelProfile)
        .where(ModelProfile.workspace_id == workspace_id)
        .order_by(ModelProfile.id)
    )
    return list(result)


async def default_profile(session: AsyncSession, workspace_id: int) -> ModelProfile | None:
    rows = await profiles_of(session, workspace_id)
    return rows[0] if rows else None


# ---------------- 多档配置 ----------------


@router.get("/models", response_model=ModelProfileListOut)
async def list_models(
    principal: Principal = Depends(get_principal),
    session: AsyncSession = Depends(get_session),
) -> ModelProfileListOut:
    rows = await profiles_of(session, principal.workspace_id)
    # 平台这一档永远按"已用掉多少次"算，不因用户自带 Key 而豁免
    left = None
    if not principal.is_admin and limit() > 0:
        workspace = await session.get(Workspace, principal.workspace_id)
        left = remaining(workspace.questions_used if workspace else 0)
    return ModelProfileListOut(
        platform=PlatformProfileOut(
            label=PLATFORM_LABEL,
            available=bool(settings.llm_api_key),
            remaining=left,
        ),
        items=[_to_out(row) for row in rows],
    )


@router.post("/models", response_model=ModelProfileOut, status_code=status.HTTP_201_CREATED)
async def create_model(
    body: ModelProfileIn,
    principal: Principal = Depends(get_principal),
    auditor: Auditor = Depends(get_auditor),
    session: AsyncSession = Depends(get_session),
) -> ModelProfileOut:
    row = ModelProfile(
        workspace_id=principal.workspace_id,
        label=(body.label or "我的模型").strip()[:64],
        base_url=_safe_base_url(body.base_url),
        model=body.model.strip(),
        api_key_enc=get_secret_box().encrypt(body.api_key.strip()),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)

    await auditor.log(
        "settings.model.create",
        target_type="model_profile",
        target_id=row.id,
        detail={"label": row.label, "base_url": row.base_url, "model": row.model},
    )
    return _to_out(row)


@router.delete("/models/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model(
    profile_id: int,
    principal: Principal = Depends(get_principal),
    auditor: Auditor = Depends(get_auditor),
    session: AsyncSession = Depends(get_session),
) -> Response:
    row = await session.scalar(
        select(ModelProfile).where(
            ModelProfile.id == profile_id,
            ModelProfile.workspace_id == principal.workspace_id,
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "这档配置不存在")
    await session.delete(row)
    await session.commit()
    await auditor.log(
        "settings.model.delete", target_type="model_profile", target_id=profile_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/models/{profile_id}/test", response_model=LlmTestOut)
async def test_model(
    profile_id: int,
    principal: Principal = Depends(get_principal),
    auditor: Auditor = Depends(get_auditor),
    session: AsyncSession = Depends(get_session),
) -> LlmTestOut:
    row = await session.scalar(
        select(ModelProfile).where(
            ModelProfile.id == profile_id,
            ModelProfile.workspace_id == principal.workspace_id,
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "这档配置不存在")

    result = await probe_endpoint(
        base_url=row.base_url or settings.llm_base_url,
        api_key=get_secret_box().decrypt(row.api_key_enc or ""),
        model=row.model or settings.llm_model,
    )
    await auditor.log(
        "settings.model.test",
        result="ok" if result.ok else "error",
        target_type="model_profile",
        target_id=profile_id,
        detail={"message": result.message[:200]},
    )
    return LlmTestOut(
        ok=result.ok,
        message=result.message,
        latency_ms=result.latency_ms,
        model=result.model or row.model,
    )


