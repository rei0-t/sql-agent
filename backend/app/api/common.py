"""两个问答通道共用的准备步骤。

`/chat/stream` 和 `/query` 都要「解析档位 → 检查站点有没有配模型」，
早期各写一遍，后来出现过"一个通道改了、另一个没跟上"的漂移。
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import Principal, model_for_request
from app.engine.llm import ChatModel

MODEL_NOT_CONFIGURED = (
    "站点还没有配置模型密钥，请联系管理员（或在「设置 → 模型」里加一档自己的 Key）"
)


async def ensure_model_ready(
    request, session: AsyncSession, principal: Principal, profile_id: int | None
) -> ChatModel:
    """解析这次要用的模型；站点完全没配 Key 时直接 400。

    必须在扣额度**之前**调用：没配 Key 属于配置故障，不该消耗用户的试用次数。
    """
    model = await model_for_request(request, session, principal.workspace_id, profile_id)
    if not getattr(model, "configured", True):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, MODEL_NOT_CONFIGURED)
    return model