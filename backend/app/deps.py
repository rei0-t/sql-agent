"""FastAPI 依赖：会话、当前用户、模型客户端、API Key 身份。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import csrf
from app.apikeys import hash_api_key, looks_like_api_key
from app.audit import Actor, Auditor
from app.config import settings
from app.csrf import SAFE_METHODS, SESSION_COOKIE
from app.db import SessionLocal
from app.engine.llm import ChatModel, OpenAICompatibleModel, get_default_model
from app.models import ApiKey, ModelProfile, User, utcnow
from app.security import decode_access_token, get_secret_box

bearer_scheme = HTTPBearer(auto_error=False)

UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="未登录或凭证无效",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass
class Principal:
    """调用者身份：登录用户或开发者 API Key。"""

    workspace_id: int
    actor_id: int | None
    actor_name: str
    via: Literal["session", "api_key"]
    # admin 能看到跨租户的安全事件（例如「未知用户名的登录失败」，落在 workspace 0）
    role: str = "member"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    # 兼容 User 的字段名，方便路由里同一套代码同时服务两种身份
    @property
    def id(self) -> int | None:
        return self.actor_id

    @property
    def username(self) -> str:
        return self.actor_name


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


def _session_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> tuple[str | None, bool]:
    """取出凭证，返回 (token, 是否来自 cookie)。

    Authorization 头优先（API Key、脚本、curl 都走这条）；
    没有头才读 cookie（浏览器）。
    """
    if credentials is not None:
        return credentials.credentials, False
    token = request.cookies.get(SESSION_COOKIE)
    return (token, True) if token else (None, False)


def _check_csrf(request: Request, from_cookie: bool) -> None:
    """cookie 认证 + 写操作 → 必须带匹配的 CSRF 头（双提交）。"""
    if not from_cookie or request.method in SAFE_METHODS:
        return
    if not csrf.matches(request.headers.get(csrf.CSRF_HEADER), request.cookies.get(csrf.CSRF_COOKIE)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF 校验失败，请刷新页面后重试")


async def verify_csrf(request: Request) -> None:
    """只做 CSRF 校验，不要求登录态。

    给 ``/auth/logout`` 这类"没有登录也能调"的写接口用：
    跨站 POST 过来强行登出同样属于 CSRF，不能因为它不需要鉴权就跳过校验。
    """
    token = request.cookies.get(SESSION_COOKIE)
    if token is None:
        return
    _check_csrf(request, from_cookie=True)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> User:
    token, from_cookie = _session_token(request, credentials)
    if token is None:
        raise UNAUTHORIZED
    _check_csrf(request, from_cookie)
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise UNAUTHORIZED
    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        raise UNAUTHORIZED from None

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise UNAUTHORIZED
    # 改过密码的老令牌立即失效
    if int(payload.get("ver", 0)) != user.token_version:
        raise UNAUTHORIZED
    return user


async def get_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
) -> Principal:
    """同时接受会话（cookie 或 Bearer）、开发者 API Key。"""
    token, from_cookie = _session_token(request, credentials)
    if token is None:
        raise UNAUTHORIZED
    _check_csrf(request, from_cookie)
    if looks_like_api_key(token):
        record = await session.scalar(
            select(ApiKey).where(ApiKey.key_hash == hash_api_key(token))
        )
        if record is None or record.revoked_at is not None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "API Key 无效或已吊销",
                headers={"WWW-Authenticate": "Bearer"},
            )
        record.last_used_at = utcnow()
        await session.commit()
        return Principal(
            workspace_id=record.workspace_id,
            actor_id=None,
            actor_name=f"api-key:{record.name or record.prefix}",
            via="api_key",
        )

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        raise UNAUTHORIZED
    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        raise UNAUTHORIZED from None

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise UNAUTHORIZED
    return Principal(
        workspace_id=user.workspace_id,
        actor_id=user.id,
        actor_name=user.username,
        via="session",
        role=user.role,
    )


async def get_auditor(principal: Principal = Depends(get_principal)) -> Auditor:
    """绑定当前调用者的审计写入器（JWT 与 API Key 都适用）。"""
    return Auditor(actor=Actor.of(principal))


async def resolve_profile(
    session: AsyncSession, workspace_id: int, profile_id: int | None = None
) -> ModelProfile | None:
    """取要用的那档模型。

    约定：
    - ``None``（或请求里根本没这个字段）= **默认档**，即用户最早创建的那档；
      没有任何档位时自然回退到平台额度
    - ``0`` = **显式选择平台额度**（前端"切回试用"就发 0）
    - 正整数 = 指定档位

    为什么不用 null 表示平台：脚本调 ``/api/v1/query`` 时通常不传这个字段，
    如果 null 就是平台，那用户配了自己的 Key 却永远用不上。
    """
    if profile_id == 0:
        return None
    if profile_id is None:
        return await session.scalar(
            select(ModelProfile)
            .where(ModelProfile.workspace_id == workspace_id)
            .order_by(ModelProfile.id)
            .limit(1)
        )
    return await session.scalar(
        select(ModelProfile).where(
            ModelProfile.id == profile_id,
            ModelProfile.workspace_id == workspace_id,
        )
    )


async def build_model(
    session: AsyncSession, workspace_id: int, profile_id: int | None = None
) -> ChatModel:
    """按工作空间 + 选中的档位解析模型：有档位用档位，没有回退到环境变量。"""
    profile = await resolve_profile(session, workspace_id, profile_id)
    if profile is not None and profile.api_key_enc:
        return OpenAICompatibleModel(
            base_url=profile.base_url or settings.llm_base_url,
            api_key=get_secret_box().decrypt(profile.api_key_enc),
            model=profile.model or settings.llm_model,
            timeout=settings.llm_timeout,
            temperature=settings.llm_temperature,
            seed=settings.llm_seed,
        )
    return get_default_model()


async def get_model(
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ChatModel:
    """取模型客户端。

    测试里把 `app.state.llm` 换成 FakeModel 即可，不需要打补丁或 monkeypatch。
    """
    override = getattr(request.app.state, "llm", None)
    if override is not None:
        return override
    return await build_model(session, user.workspace_id)


async def get_model_for_principal(
    request: Request,
    principal: Principal = Depends(get_principal),
    session: AsyncSession = Depends(get_session),
) -> ChatModel:
    """开发者接口用：按 API Key 所属工作空间解析模型。"""
    override = getattr(request.app.state, "llm", None)
    if override is not None:
        return override
    return await build_model(session, principal.workspace_id)


async def model_for_request(
    request: Request,
    session: AsyncSession,
    workspace_id: int,
    profile_id: int | None = None,
) -> ChatModel:
    """路由内解析模型（能读请求体里的 profile_id）。

    测试里把 ``app.state.llm`` 换成 FakeModel 时优先用它。
    """
    override = getattr(request.app.state, "llm", None)
    if override is not None:
        return override
    return await build_model(session, workspace_id, profile_id)