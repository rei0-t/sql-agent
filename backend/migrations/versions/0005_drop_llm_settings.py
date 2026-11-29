"""删掉旧的单档配置体系（llm_settings）。

多档模型上线后，`llm_settings` 表已无人读写；兼容接口也一并移除。
迁移 0004 已把有 Key 的行搬进 model_profiles，这里只负责把空壳删掉。

revision: 0005_drop_llm_settings
down_revision: 0004_model_profiles
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_drop_llm_settings"
down_revision = "0004_model_profiles"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return name in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _has_table("llm_settings"):
        op.drop_table("llm_settings")


def downgrade() -> None:
    # 回滚时重建空表即可；数据已在 0004 搬进 model_profiles，无法还原成单档
    if _has_table("llm_settings"):
        return
    op.create_table(
        "llm_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("base_url", sa.String(255), nullable=False, server_default=""),
        sa.Column("model", sa.String(128), nullable=False, server_default=""),
        sa.Column("api_key_enc", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_llm_settings_workspace_id", "llm_settings", ["workspace_id"])