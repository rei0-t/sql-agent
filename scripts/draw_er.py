"""画 ER 图：六张表、列类型、主外键、关系。

用 PIL 排版，产出 2x 位图。布局：左列 workspaces / api_keys，
右列四张从属表，连接线走正交路由，不穿过任何表体。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(r"E:\deepseekHarness\sql-agent\docs\images\er-diagram.png")
SCALE = 2

BG = (250, 250, 250)
CARD = (255, 255, 255)
BORDER = (228, 228, 231)
HEADER = (244, 244, 245)
INK = (13, 13, 13)
INK2 = (74, 74, 82)
INK3 = (139, 139, 150)
PK = (180, 120, 20)
FK = (40, 100, 190)
ENC = (120, 60, 160)
RO = (30, 130, 90)
RW = (170, 60, 60)
LINE = (168, 168, 178)

TAG_COLOR = {"PK": PK, "UK": PK, "FK": FK, "IDX": FK, "ENC": ENC, "RO": RO, "RW": RW}

TABLES = {
    "workspaces": {
        "note": "租户边界 · 额度账本在这",
        "cols": [
            ("id", "int", "PK"),
            ("name", "varchar(128)", ""),
            ("questions_used", "int", ""),
            ("created_at", "timestamptz", ""),
        ],
    },
    "users": {
        "note": "登录身份",
        "cols": [
            ("id", "int", "PK"),
            ("username", "varchar(64)", "UK"),
            ("password_hash", "varchar(255)", ""),
            ("role", "varchar(32)", ""),
            ("is_active", "bool", ""),
            ("token_version", "int", ""),
            ("workspace_id", "int", "FK"),
            ("created_at", "timestamptz", ""),
        ],
    },
    "datasources": {
        "note": "目标库连接 · 读写凭证分列",
        "cols": [
            ("id", "int", "PK"),
            ("workspace_id", "int", "FK"),
            ("name", "varchar(128)", ""),
            ("type", "varchar(16)", ""),
            ("host / port", "varchar / int", ""),
            ("database", "varchar(255)", ""),
            ("username", "varchar(128)", ""),
            ("password_enc", "text", "RO"),
            ("writable_username", "varchar(128)", ""),
            ("writable_password_enc", "text", "RW"),
            ("safety_level", "varchar(4)", ""),
            ("is_prod / last_check", "bool / dt", ""),
            ("created_at", "timestamptz", ""),
        ],
    },
    "model_profiles": {
        "note": "模型档位（BYOK，可多档）",
        "cols": [
            ("id", "int", "PK"),
            ("workspace_id", "int", "FK"),
            ("label", "varchar(64)", ""),
            ("base_url", "varchar(255)", ""),
            ("model", "varchar(128)", ""),
            ("api_key_enc", "text", "ENC"),
            ("created_at", "timestamptz", ""),
            ("last_used_at", "timestamptz", ""),
        ],
    },
    "audit_logs": {
        "note": "只追加 · 无外键（历史事实不能被级联删）",
        "cols": [
            ("id", "int", "PK"),
            ("workspace_id", "int", "IDX"),
            ("actor_id / actor_name", "int / varchar", ""),
            ("action", "varchar(64)", "IDX"),
            ("target_type / target_id", "varchar", ""),
            ("result", "varchar(16)", ""),
            ("detail", "text (JSON)", ""),
            ("created_at", "timestamptz", "IDX"),
        ],
    },
    "api_keys": {
        "note": "开发者调用凭证 · 只存哈希",
        "cols": [
            ("id", "int", "PK"),
            ("workspace_id", "int", "IDX"),
            ("name", "varchar(64)", ""),
            ("prefix", "varchar(16)", ""),
            ("key_hash", "varchar(64)", "UK"),
            ("created_at", "timestamptz", ""),
            ("last_used_at", "timestamptz", ""),
            ("revoked_at", "timestamptz", ""),
        ],
    },
}

BOX_W = 400
HEAD_H = 58
ROW_H = 27
PAD = 12
GAP_V = 26          # 右列内部表间距
MARGIN = 48
COL_GAP = 150       # 左右两列之间的路由空间


def font(size: float, bold: bool = False, mono: bool = False):
    paths = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\segoeuib.ttf"] if bold
        else ([r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\msyh.ttc"] if mono
              else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf"])
    )
    for p in paths:
        try:
            return ImageFont.truetype(p, int(size * SCALE))
        except OSError:
            continue
    return ImageFont.load_default()


def table_height(name: str) -> int:
    return HEAD_H + len(TABLES[name]["cols"]) * ROW_H + PAD


def main() -> None:
    f_name = font(17, bold=True)
    f_note = font(11.5)
    f_col = font(13.5, mono=True)
    f_type = font(11.5, mono=True)
    f_tag = font(10.5, bold=True)
    f_small = font(12)
    f_title = font(22, bold=True)
    f_mono_s = font(11.5, mono=True)

    right = ["users", "datasources", "model_profiles", "audit_logs"]
    right_h = sum(table_height(n) for n in right) + GAP_V * (len(right) - 1)
    left_h = table_height("workspaces") + 40 + table_height("api_keys")

    width = MARGIN * 2 + BOX_W * 2 + COL_GAP
    height = MARGIN + 46 + max(left_h, right_h) + 110

    img = Image.new("RGB", (width * SCALE, height * SCALE), BG)
    d = ImageDraw.Draw(img)
    box: dict[str, tuple[int, int, int, int]] = {}

    def draw_table(name: str, x: int, y: int, dashed: bool = False) -> tuple[int, int, int, int]:
        spec = TABLES[name]
        h = table_height(name)
        w = BOX_W
        d.rounded_rectangle([x * SCALE, y * SCALE, (x + w) * SCALE, (y + h) * SCALE],
                            radius=9 * SCALE, fill=CARD, outline=BORDER, width=2)
        d.rounded_rectangle([x * SCALE, y * SCALE, (x + w) * SCALE, (y + HEAD_H) * SCALE],
                            radius=9 * SCALE, fill=HEADER, outline=BORDER, width=2)
        d.rectangle([x * SCALE, (y + HEAD_H - 10) * SCALE, (x + w) * SCALE, (y + HEAD_H) * SCALE], fill=HEADER)
        d.text(((x + 14) * SCALE, (y + 9) * SCALE), name, font=f_name, fill=INK)
        d.text(((x + 14) * SCALE, (y + 34) * SCALE), spec["note"], font=f_note, fill=INK3)

        row_y = y + HEAD_H + PAD / 2
        for cname, ctype, tag in spec["cols"]:
            d.text(((x + 14) * SCALE, row_y * SCALE), cname, font=f_col, fill=INK2)
            tw = d.textlength(ctype, font=f_type) / SCALE
            tx = x + w - 14 - tw - (30 if tag else 0)
            d.text((tx * SCALE, (row_y + 1) * SCALE), ctype, font=f_type, fill=INK3)
            if tag:
                d.text(((x + w - 34) * SCALE, row_y * SCALE), tag, font=f_tag, fill=TAG_COLOR[tag])
            row_y += ROW_H
        return (x, y, x + w, y + h)

    # 左列
    lx = MARGIN
    top = MARGIN + 46
    box["workspaces"] = draw_table("workspaces", lx, top)
    box["api_keys"] = draw_table("api_keys", lx, box["workspaces"][3] + 40)

    # 右列
    rx = MARGIN + BOX_W + COL_GAP
    y = top
    for name in right:
        box[name] = draw_table(name, rx, y)
        y = box[name][3] + GAP_V

    # 路由：workspaces 右侧的竖直总线
    ws = box["workspaces"]
    bus_x = ws[2] + COL_GAP // 2
    d.line([ws[2] * SCALE, (ws[1] + 30) * SCALE, bus_x * SCALE, (ws[1] + 30) * SCALE], fill=LINE, width=2 * SCALE)
    for name in right:
        b = box[name]
        mid_y = b[1] + HEAD_H // 2
        d.line([bus_x * SCALE, (ws[1] + 30) * SCALE, bus_x * SCALE, mid_y * SCALE], fill=LINE, width=2 * SCALE)
        d.line([bus_x * SCALE, mid_y * SCALE, b[0] * SCALE, mid_y * SCALE], fill=LINE, width=2 * SCALE)
        d.text((bus_x * SCALE + 6 * SCALE, (mid_y - 14) * SCALE), "1:N", font=f_tag, fill=LINE)

    # api_keys：无外键，单独标注
    ak = box["api_keys"]
    d.text((ak[0] * SCALE, (ak[3] + 8) * SCALE),
           "workspace_id 是普通整数：租户删除后，审计与 Key 记录要保留", font=f_small, fill=INK3)

    # 左下补一张「设计取舍」卡片，填掉空白同时提供面试素材
    notes = [
        ("可写凭证为 NULL", "就是物理不可写，不靠 allow_write 开关"),
        ("额度存在 workspace", "持久账本：重启不还额度，可审计"),
        ("档位独立成表", "要按 id 定位、要能单独删，JSON 列做不到"),
        ("审计不建外键", "租户删了，历史事实仍要可读"),
        ("Key 只存哈希", "明文只在创建响应出现一次"),
        ("时间统一 UTC", "SQLite 不存时区，否则前端差 8 小时"),
    ]
    nx, ny = lx, ak[3] + 44
    nw = BOX_W
    nh = 46 + len(notes) * 34 + 10
    d.rounded_rectangle([nx * SCALE, ny * SCALE, (nx + nw) * SCALE, (ny + nh) * SCALE],
                        radius=9 * SCALE, fill=(247, 247, 248), outline=BORDER, width=2)
    d.text(((nx + 14) * SCALE, (ny + 12) * SCALE), "六条设计取舍", font=f_name, fill=INK)
    for i, (head, desc) in enumerate(notes):
        yy = ny + 44 + i * 34
        d.ellipse([(nx + 16) * SCALE, (yy + 6) * SCALE, (nx + 21) * SCALE, (yy + 11) * SCALE], fill=FK)
        d.text(((nx + 30) * SCALE, yy * SCALE), head, font=f_note, fill=INK2)
        d.text(((nx + 30) * SCALE, (yy + 15) * SCALE), desc, font=f_small, fill=INK3)

    # 图例
    legend = [("PK", "主键", PK), ("UK", "唯一索引", PK), ("FK", "外键", FK),
              ("IDX", "普通索引", FK), ("ENC", "加密存储", ENC),
              ("RO / RW", "只读 / 可写凭证", RO)]
    for i, (tag, desc, color) in enumerate(legend):
        row, col = divmod(i, 3)
        x = MARGIN + col * 300
        ly = height - 74 + row * 26
        d.text((x * SCALE, ly * SCALE), tag, font=f_tag, fill=color)
        d.text(((x + 62) * SCALE, ly * SCALE), desc, font=f_small, fill=INK3)

    # 第二张卡片：查询热路径（说明索引为什么这么建）
    hot = [
        ("登录", "users.username  (UK)"),
        ("API Key 鉴权", "api_keys.key_hash  (UK)"),
        ("数据源列表", "datasources.workspace_id"),
        ("档位解析", "model_profiles.workspace_id"),
        ("审计页筛选", "audit_logs.workspace_id / action / created_at"),
    ]
    hy = ny + nh + 26
    hh = 46 + len(hot) * 32 + 8
    d.rounded_rectangle([nx * SCALE, hy * SCALE, (nx + nw) * SCALE, (hy + hh) * SCALE],
                        radius=9 * SCALE, fill=(247, 247, 248), outline=BORDER, width=2)
    d.text(((nx + 14) * SCALE, (hy + 12) * SCALE), "查询热路径 → 走的索引", font=f_name, fill=INK)
    for i, (q, idx) in enumerate(hot):
        yy = hy + 44 + i * 32
        d.text(((nx + 16) * SCALE, yy * SCALE), q, font=f_small, fill=INK2)
        d.text(((nx + 118) * SCALE, (yy + 1) * SCALE), idx, font=f_mono_s, fill=INK3)

    d.text((MARGIN * SCALE, (MARGIN - 8) * SCALE), "SQL-agent 元数据库 · 6 张表", font=f_title, fill=INK)
    d.text((MARGIN * SCALE, (MARGIN + 22) * SCALE),
           "PostgreSQL（线上）/ SQLite（本地）；迁移 0001 → 0005", font=f_small, fill=INK3)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, "PNG")
    print(f"  {OUT}  {img.size[0]}x{img.size[1]}  {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()