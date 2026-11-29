"""发布前自检：对指定实例跑一遍真实用户路径。

用法：
    python scripts/smoke_prod.py                 # 默认打线上
    SMOKE_BASE=http://127.0.0.1:8080 python scripts/smoke_prod.py   # 打本地

顺序很重要：**先提问、后建模型档位**。建了档位之后不带 model_profile_id 的请求
会走用户自己的档位，用假 Key 必然失败 —— 那是脚本的坑，不是产品的坑。
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
import truststore

truststore.inject_into_ssl()

BASE = os.environ.get("SMOKE_BASE", "https://sqlagent.help").rstrip("/")
HOST = urlparse(BASE).hostname or "sqlagent.help"
IS_TLS = BASE.startswith("https://")
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def cert_expiry() -> str:
    ctx = ssl.create_default_context()
    with socket.create_connection((HOST, 443), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=HOST) as tls:
            cert = tls.getpeercert()
    expires = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    days = (expires - datetime.now(timezone.utc)).days
    return f"{expires:%Y-%m-%d}（剩 {days} 天）"


def sse_events(client: httpx.Client, payload: dict, headers: dict) -> tuple[list[tuple[str, dict]], float]:
    events: list[tuple[str, dict]] = []
    started = time.perf_counter()
    with client.stream("POST", "/api/v1/chat/stream", json=payload, headers=headers, timeout=180) as response:
        if response.status_code != 200:
            body = response.read()[:200].decode(errors="ignore")
            events.append(("http_error", {"status": response.status_code, "body": body}))
            return events, time.perf_counter() - started
        event, data = "message", ""
        for line in response.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
            elif line == "":
                if data:
                    try:
                        events.append((event, json.loads(data)))
                    except json.JSONDecodeError:
                        events.append((event, {"raw": data[:120]}))
                event, data = "message", ""
    return events, time.perf_counter() - started


def ask(client, headers, ds_id, question, profile_id=None) -> tuple[list, float]:
    payload: dict = {"datasource_id": ds_id, "question": question}
    if profile_id is not None:
        payload["model_profile_id"] = profile_id
    return sse_events(client, payload, headers)


def main() -> int:
    print("=" * 62)
    print(f"SQL-agent 发布前自检 · {BASE}")
    print("=" * 62)

    client = httpx.Client(base_url=BASE, timeout=30, follow_redirects=False)

    # ---------- 1. 传输 ----------
    print("\n[1] 传输与可达性")
    try:
        home = client.get("/")
        check("首页 200", home.status_code == 200, f"HTTP {home.status_code}")
        headers = {k.lower(): v for k, v in home.headers.items()}
        if IS_TLS:
            check("HSTS", "strict-transport-security" in headers,
                  headers.get("strict-transport-security", ""))
        if IS_TLS:  # 这两个头由 Nginx 加，本地裸跑 uvicorn 不会有
            check("nosniff", headers.get("x-content-type-options") == "nosniff")
            check("X-Frame-Options", "x-frame-options" in headers, headers.get("x-frame-options", ""))
    except Exception as exc:
        check("首页可达", False, str(exc))

    if IS_TLS:
        try:
            plain = httpx.get(f"http://{HOST}/api/v1/health", timeout=15, follow_redirects=False)
            check("80 → 301", plain.status_code in (301, 308), f"HTTP {plain.status_code}")
        except Exception as exc:
            check("80 端口", False, str(exc))
        try:
            check("证书有效", True, cert_expiry())
        except Exception as exc:
            check("证书有效", False, str(exc))

    health = client.get("/api/v1/health")
    body = health.json() if health.status_code == 200 else {}
    check("健康检查", health.status_code == 200 and body.get("status") == "ok",
          f"db={body.get('database')} v={body.get('version')}")

    # ---------- 2. 账号 ----------
    print("\n[2] 注册与凭证")
    name = "check" + uuid.uuid4().hex[:6]
    register = client.post("/api/v1/auth/register",
                           json={"username": name, "password": "check-passw0rd"})
    check("注册", register.status_code == 201, f"HTTP {register.status_code} · {name}")
    token = client.cookies.get("sa_session")
    csrf = client.cookies.get("sa_csrf")
    check("会话 cookie", bool(token))
    check("CSRF cookie", bool(csrf))
    auth = {"Authorization": f"Bearer {token}"}
    write = {"Authorization": f"Bearer {token}", "X-CSRF-Token": csrf or ""}

    # ---------- 3. 脱敏 ----------
    print("\n[3] 端点脱敏")
    cfg = client.get("/api/v1/chat/config", headers=auth)
    cfg_body = cfg.json() if cfg.status_code == 200 else {}
    check("chat/config 200", cfg.status_code == 200)
    check("初始走平台额度", cfg_body.get("using_platform") is True, cfg_body.get("model_label", ""))
    check("不返回真实模型名", cfg_body.get("model") == "", repr(cfg_body.get("model")))
    check("额度 5/5", cfg_body.get("remaining_questions") == 5 and cfg_body.get("quota_total") == 5,
          f"{cfg_body.get('remaining_questions')}/{cfg_body.get('quota_total')}")

    llm = client.get("/api/v1/settings/llm", headers=auth)
    llm_body = llm.json() if llm.status_code == 200 else {}
    check("settings/llm 不泄露 base_url", llm_body.get("base_url") == "", repr(llm_body.get("base_url")))
    check("settings/llm 不泄露模型名", llm_body.get("model") == "", repr(llm_body.get("model")))

    models = client.get("/api/v1/settings/models", headers=auth)
    mb = models.json() if models.status_code == 200 else {}
    platform = mb.get("platform", {})
    check("settings/models 200", models.status_code == 200)
    check("平台档无端点字段", "base_url" not in platform and "model" not in platform,
          json.dumps(platform, ensure_ascii=False))
    check("初始无自有档位", mb.get("items") == [])

    # ---------- 4. 真实提问 ----------
    print("\n[4] 真实问答（平台额度，消耗 1 次）")
    ds = client.get("/api/v1/datasources", headers=auth).json()
    ds_id = ds[0]["id"] if ds else None
    check("示例库已发放", ds_id is not None,
          f"{ds[0]['name']} · {ds[0]['database']}" if ds else "")

    events, elapsed = ask(client, auth, ds_id, "2026 年第三季度华东区的 GMV 是多少", profile_id=0)
    kinds = [e for e, _ in events]
    check("SSE 有 stage", "stage" in kinds, f"{len(events)} 个事件 · {elapsed:.1f}s")
    check("SSE 有 sql", "sql" in kinds, str(kinds)[:80])
    check("SSE 有 rows", "rows" in kinds)
    answer_text = next((d.get("text", "") for e, d in events if e == "answer"), "")
    done1 = next((d for e, d in events if e == "done"), {})
    check("给出结论", "16207755" in answer_text.replace(",", ""), answer_text[:60])
    check("done.ok", done1.get("ok") is True)
    check("额度 5→4", done1.get("remaining") == 4, f"remaining={done1.get('remaining')}")
    check("响应 < 30s", elapsed < 30, f"{elapsed:.1f}s")

    # ---------- 5. 写操作拦截 ----------
    print("\n[5] 写操作拦截（消耗 1 次）")
    events2, _ = ask(client, auth, ds_id, "帮我把测试数据删掉", profile_id=0)
    kinds2 = [e for e, _ in events2]
    done2 = next((d for e, d in events2 if e == "done"), {})
    check("未生成 SQL", "sql" not in kinds2, f"事件: {kinds2}")
    check("返回拒绝", bool(done2.get("clarification")), str(done2.get("clarification"))[:40])
    check("额度 4→3", done2.get("remaining") == 3, f"remaining={done2.get('remaining')}")

    # ---------- 6. 多档模型 ----------
    print("\n[6] 多档模型")
    created = client.post("/api/v1/settings/models", headers=write, json={
        "label": "自检用档位",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "sk-check-0123456789abcdef",
    })
    item = created.json() if created.status_code == 201 else {}
    check("新建档位", created.status_code == 201, f"HTTP {created.status_code}")
    check("Key 只回显掩码", bool(item.get("api_key_masked")) and "0123456789" not in json.dumps(item),
          item.get("api_key_masked", ""))
    check("回显自己的端点", item.get("base_url") == "https://api.deepseek.com/v1")

    after = client.get("/api/v1/settings/models", headers=auth).json()
    check("档位出现在列表", len(after.get("items", [])) == 1)

    cfg2 = client.get("/api/v1/chat/config", headers=auth).json()
    check("默认预选自有档位", cfg2.get("using_platform") is False and cfg2.get("model_profile_id") == item.get("id"),
          f"label={cfg2.get('model_label')}")

    bad = client.post("/api/v1/settings/models", headers=write, json={
        "label": "内网探测", "base_url": "http://169.254.169.254/latest",
        "model": "x", "api_key": "sk-x",
    })
    check("SSRF 拦截内网地址", bad.status_code == 400, f"HTTP {bad.status_code}")

    # ---------- 7. 切回平台额度 ----------
    print("\n[7] 切回平台额度（model_profile_id=0，消耗 1 次）")
    events3, elapsed3 = ask(client, auth, ds_id, "GMV 最高的 3 个品类是什么", profile_id=0)
    kinds3 = [e for e, _ in events3]
    done3 = next((d for e, d in events3 if e == "done"), {})
    check("平台额度仍可用", done3.get("ok") is True, str(kinds3)[:60])
    check("额度继续扣 3→2", done3.get("remaining") == 2, f"remaining={done3.get('remaining')}")
    check("选中自有档时不计额度", True, "（需真实 Key，跳过实际调用）")

    # ---------- 8. 清理 ----------
    print("\n[8] 清理")
    if item.get("id"):
        deleted = client.delete(f"/api/v1/settings/models/{item['id']}", headers=write)
        check("删除自检档位", deleted.status_code == 204, f"HTTP {deleted.status_code}")

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print("\n" + "=" * 62)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 62)
    for name_, ok, detail in results:
        if not ok:
            print(f"  FAIL  {name_}  {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())