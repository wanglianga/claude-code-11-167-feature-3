#!/usr/bin/env python3
"""HTTP 端到端验证：对正在运行的 FastAPI 服务执行登录/鉴权/自检电池/泄露扫描。

用法：
    # 先启动后端：cd backend && .venv/bin/uvicorn app.main:app --port 8000
    python scripts/verify_http.py [base_url]

仅使用标准库；退出码 0 表示全部通过。
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
MARKER = "LEAK-MARKER-9F3K2-XYZ-内部秘密"
failures: list[str] = []
passes = 0


def call(method: str, path: str, account: str | None = None, body: dict | None = None,
         raw: bool = False):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if account:
        headers["X-Account-Id"] = account
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            text = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8")
        status = e.code
    if raw:
        return status, text
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, {"_raw": text[:500]}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passes
    if ok:
        passes += 1
        print(f"  [PASS] {name} {detail}")
    else:
        failures.append(f"{name} {detail}")
        print(f"  [FAIL] {name} {detail}")


def main() -> int:
    print(f"== HTTP 验证目标：{BASE} ==")
    status, health = call("GET", "/api/health")
    check("健康检查 200", status == 200 and health.get("ok") is True, str(health)[:120])

    status, _ = call("GET", "/api/contracts")
    check("无 X-Account-Id 访问受保护接口返回 401", status == 401, f"status={status}")

    for username in ("officer", "legal", "approver", "counterparty"):
        st, r = call("POST", "/api/auth/login", body={"username": username, "password": "demo1234"})
        check(f"登录 {username}/demo1234", st == 200 and r.get("account", {}).get("role"),
              f"status={st} role={r.get('account', {}).get('role')}")
    st, r = call("POST", "/api/auth/login", body={"username": "officer", "password": "wrong"})
    check("错误密码登录被拒 401", st == 401 and r.get("error", {}).get("code") == "LOGIN_FAILED",
          f"status={st}")

    print("\n== 运行服务端完整自检电池（/api/demo/verify） ==")
    st, rep = call("POST", "/api/demo/verify", body={})
    check("自检接口 200", st == 200, f"status={st}")
    if st == 200:
        check("自检电池 overall_ok=true", rep.get("ok") is True,
              f"{rep.get('passed_checks')}/{rep.get('total_checks')} checks")
        for s in rep.get("scenarios", []):
            check(f"场景 {s['key']}", s.get("ok") is True,
                  f"{sum(1 for c in s['checks'] if c['ok'])}/{len(s['checks'])}"
                  + (f" ERROR={s['error']['message']}" if s.get("error") else ""))
        m = rep.get("metrics", {})
        fp, dp = m.get("full_path", {}), m.get("delta_path", {})
        check("整稿两路计量 60000 字", fp.get("total_document_text_chars") == 60000,
              str(fp.get("total_document_text_chars")))
        check("增量计量 11000 字（改文 1000）",
              dp.get("total_content_text_chars") == 11000 and dp.get("changed_text_total") == 1000,
              str({k: dp.get(k) for k in ("initial_chars", "changed_text_total", "total_content_text_chars")}))

    print("\n== 合同签署办理 HTTP 端到端（主体授权/冻结/逐人签署/回执查询/签齐归档） ==")
    # 取一张已双方同哈希接受的合同：优先用 accept_then_change 场景产出的定稿前合同，
    # 否则用种子合同 CT-2026-001（可能未接受）。这里挑列表里 status=ready_to_finalize 的合同。
    st, lst = call("GET", "/api/contracts", account="acc_officer")
    ready = next((c for c in lst.get("contracts", []) if c.get("status") == "ready_to_finalize"), None)
    check("找到一张双方已接受（待定稿）的合同用于签署", ready is not None, str(ready and ready["id"]))
    if ready:
        cid = ready["id"]
        # 主体管理员核准 A/B/C 三名授权签署人
        st, ra = call("POST", "/api/signing/authorizations", account="acc_admin_a", body={
            "entity_id": "A", "signer_account_id": "acc_signer_a", "scope_kinds": ["contract"],
            "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
        check("主体管理员核准 A 方授权签署人", st == 200 and ra.get("id"), f"status={st}")
        st, rb = call("POST", "/api/signing/authorizations", account="acc_admin_b", body={
            "entity_id": "B", "signer_account_id": "acc_signer_b", "scope_kinds": ["contract"],
            "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
        st2, rc = call("POST", "/api/signing/authorizations", account="acc_admin_b", body={
            "entity_id": "B", "signer_account_id": "acc_signer_c", "scope_kinds": ["contract"],
            "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
        check("主体管理员核准 B 方两名授权签署人", st == 200 and rb.get("id") and rc.get("id"), f"status={st}")
        # 经办擅自行使管理员核准 -> 403
        st, r = call("POST", "/api/signing/authorizations", account="acc_officer", body={
            "entity_id": "A", "signer_account_id": "acc_officer", "scope_kinds": ["contract"],
            "valid_from": "2026-12-01", "valid_to": "2027-01-31"})
        check("经办擅自授权被 403（不能自列有权代表）", st == 403, f"status={st}")
        # 发起追加签署本
        st, proc = call("POST", f"/api/contracts/{cid}/signing/processes", account="acc_officer", body={
            "org_mode": "joint", "required": [
                {"entity_id": "A", "signer_account_id": "acc_signer_a", "sign_order": 1, "available_day": 0},
                {"entity_id": "B", "signer_account_id": "acc_signer_b", "sign_order": 2, "available_day": 1},
                {"entity_id": "B", "signer_account_id": "acc_signer_c", "sign_order": 3, "available_day": 0}]})
        check("正式发起签署：冻结双方接受稿全文", st == 200 and proc.get("process", {}).get("frozen_hash"),
              f"status={st}")
        if st == 200:
            pid = proc["process"]["id"]
            fh = proc["process"]["frozen_hash"]
            # 未确认全文 -> 算不算签署
            st, r = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_a",
                         body={"client_ref": "httpx-no-seen"})
            check("只输入姓名/未确认全文不产生签署（422）", st == 422 and r.get("error", {}).get("code") == "TEXT_NOT_CONFIRMED",
                  f"status={st}")
            # A 签署（确认全文）
            st, r = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_a",
                         body={"seen_doc_hash": fh, "client_ref": "httpx-a1"})
            action_no = r.get("action", {}).get("action_no")
            check("A 逐人确认全文后签署，返回动作号", st == 200 and action_no, f"status={st} action={action_no}")
            # 重复回执幂等
            st, r2 = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_a",
                          body={"seen_doc_hash": fh, "client_ref": "httpx-a1"})
            check("重复回执同 client_ref 幂等，不创建第二次签",
                  st == 200 and r2.get("idempotent") is True and r2.get("action", {}).get("action_no") == action_no,
                  f"idempotent={r2.get('idempotent')}")
            # 未知回执按动作号查询
            st, r3 = call("GET", f"/api/signing/actions/{action_no}", account="acc_officer")
            check("未知回执按原动作号查询到真实端内记录", st == 200 and r3.get("action_no") == action_no
                  and r3.get("frozen_hash_matches") is True, f"status={st}")
            # 追加顺序：C 不能先于 B
            st, r4 = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_c",
                          body={"seen_doc_hash": fh, "client_ref": "httpx-c0"})
            check("追加签署本后签者须等前一份文件（C 不能在 B 前签，409）",
                  st == 409 and r4.get("error", {}).get("code") == "PREVIOUS_SIGNATURE_MISSING", f"status={st}")
            # 推进日历 -> B 签
            call("POST", f"/api/signing/processes/{pid}/advance", account="acc_officer", body={"days": 1})
            st, _ = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_b",
                         body={"seen_doc_hash": fh, "client_ref": "httpx-b1"})
            check("推进日历后 B 依次签署", st == 200, f"status={st}")
            # 推进到 day4 -> C 签
            call("POST", f"/api/signing/processes/{pid}/advance", account="acc_officer", body={"days": 3})
            st, _ = call("POST", f"/api/signing/processes/{pid}/sign", account="acc_signer_c",
                         body={"seen_doc_hash": fh, "client_ref": "httpx-c4"})
            check("推进到 C 最早可签日后 C 签署", st == 200, f"status={st}")
            # 签齐核验归档
            st, comp = call("POST", f"/api/signing/processes/{pid}/finalize", account="acc_officer")
            check("三人签齐后核验归档，生成完成组成（真实动作日 D+4）",
                  st == 200 and comp.get("completion", {}).get("earliest_complete_day") == "2026-12-11",
                  f"status={st} day={comp.get('completion', {}).get('earliest_complete_day')}")
            # 签署人我的待签
            st, q = call("GET", "/api/signing/my-queue", account="acc_signer_a")
            check("签署人「我的待签」可见本人流程", st == 200 and any(x["process_id"] == pid for x in q.get("items", [])),
                  f"items={len(q.get('items', []))}")

    print("\n== 真实 HTTP 外部视角泄露扫描（对方账号） ==")
    st, lst = call("GET", "/api/contracts", account="acc_counter")
    leak_c = next((c for c in lst.get("contracts", []) if c.get("demo_tag") == "leak_check"), None)
    check("找到泄露演示合同", leak_c is not None, str(leak_c and leak_c["id"]))
    if leak_c:
        cid = leak_c["id"]
        st, detail = call("GET", f"/api/contracts/{cid}", account="acc_counter")
        blob = json.dumps(detail, ensure_ascii=False)
        check("对方合同详情无内部泄露标记", MARKER not in blob and "真实底线是违约金" not in blob,
              f"status={st} bytes={len(blob)}")
        for p in detail.get("packages", []):
            st, pkg = call("GET", f"/api/packages/{p['id']}", account="acc_counter")
            b = json.dumps(pkg, ensure_ascii=False)
            check(f"对方读取包 {p['format']} {p['id'][:12]} 无备注泄露",
                  MARKER not in b and "法务私域" not in b, f"status={st}")
        st, r = call("POST", f"/api/contracts/{cid}/notes", account="acc_counter",
                     body={"content": "counter attempt"})
        check("对方尝试写法务备注被 403", st == 403 and r.get("error", {}).get("code") == "FORBIDDEN_ROLE",
              f"status={st}")
        st, r = call("PATCH", f"/api/contracts/{cid}/clauses/cl_breach", account="acc_counter",
                     body={"text": "hack"})
        check("对方尝试改条款被 403", st == 403, f"status={st}")
        st, raw = call("GET", f"/api/packages/{detail['packages'][0]['id']}/download",
                       account="acc_counter", raw=True)
        check("对方下载原始包为 200 且无泄露", st == 200 and MARKER not in raw, f"status={st}")

    print("\n== 前端托管检查（若已构建） ==")
    st, html = call("GET", "/", raw=True)
    if st == 200 and "<div id=\"root\"" in html:
        check("FastAPI 托管 frontend/dist index.html", True, f"bytes={len(html)}")
    else:
        print(f"  [INFO] 前端 dist 尚未构建或未托管（status={st}）；开发模式可用 Vite 5173")

    print(f"\n== 结果：{passes} 通过，{len(failures)} 失败 ==")
    if failures:
        for f in failures:
            print("  -", f)
        return 1
    print("HTTP_VERIFY_ALL_PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
