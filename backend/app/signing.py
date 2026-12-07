"""合同签署办理 —— 本地模拟签署端（不接真实证书、不代用户操作真实签名）。

设计要点（对应题目约束）：
1. 双方经办"接受了条款" ≠ "公司授权签署人已签过"；签署页多一个名字也不证明他签的是这份正文。
   因此本模块把"协商接受"与"合同签署"彻底分开：签署只认【主体管理员核准的授权】+【本人签署动作】。
2. 主体、授权签署人、可签金额及事项、授权起止日与所有必须签的人，由主体管理员核准；
   普通经办（officer）不能自行把自己列为有权代表——授权表只由 entity_admin 写入。
3. 正式发起签署必须冻结【双方已接受的主任务完整文字及组成】（来源=双方同哈希接受的确定稿快照），
   逐人展示可读全文并明确确认后，由本地模拟签署端保存：签署人、时刻、冻结内容摘要、动作号。
4. 只输入姓名 / 收到提醒 / 下载文书一律不算签署；模拟端回执未知时按【原动作号】查询，绝不创建第二次签。
5. 同文签署两种组织：
   - joint（追加签署本）：固定顺序在同一文件追加，最终一本文书，各人看到先前签署；后签者须等前一份文件。
   - separate（独立副本）：各必签者分别对同一冻结正文签自己的副本，可并行且少看他人笔迹，
     但完成时要核【每副本同文 + 签署权限】，完整完成时保留全部副本清单。
6. 实际可签时间由【推进日历】+【账号动作】共同产生，不能仅给两种模式写两个完成日期；
   若某签署人不再可签，两路均保持"未齐"，绝不用经办接受补齐。
7. 签署期间改一字/一附件 -> 另建文本、重新确认、发起新流程；原签不迁移；
   同合同号不能证明同文（每个流程独立编号 + 冻结摘要）。
8. 独立副本若某份内容不符 -> 单列不合格并通知重签，其他人对原文的真实已签事实不删除。
9. 某签署人权限在其签前被撤回 -> 不能新签；签后才发现当时范围不足 -> 交主体核查，
   平台停后续归档并保留事实，不自认定真假合同。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any

from . import protocol as P
from .db import (
    ROLE_ENTITY_ADMIN,
    ROLE_OFFICER,
    ROLE_SIGNER,
    add_fact,
    connect,
    new_id,
    now_iso,
)
from .services import ApiError

# 签署端协议（题型要求"平台选择一个签署端协议"）。
# 采用 SIGN-ACTION/1.0：冻结正文摘要 + 逐人确认 + 动作号 + 回执查询。
SIGN_PROTOCOL = "local-sign-action/1.0"

# 组织模式常量
ORG_JOINT = "joint"          # 同一追加签署本
ORG_SEPARATE = "separate"    # 各人独立同文副本

# 推进日历的起点（虚构基准日；实际可签日 = 基准日 + 流程日序号）。
CAL_BASE_DATE = date(2026, 12, 7)


# --------------------------------------------------------------------------- #
# 纯函数：摘要、冻结、组成
# --------------------------------------------------------------------------- #
def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def frozen_doc_hash(doc: dict[str, Any]) -> str:
    """冻结正文摘要 —— 与协商稿的 doc_hash 同一口径（规范化 JSON 的 sha256），
    使"签署所指向的正文"可独立于流程元数据被核验。"""
    return P.doc_hash(doc)


def attachment_manifest_hash(manifest: list[dict[str, Any]]) -> str:
    return sha256_hex(P.canonical_json(manifest))


def frozen_text(doc: dict[str, Any]) -> str:
    """把冻结正文渲染为逐人展示的可读全文（标记解析为当前序号与变量值）。"""
    lines = [doc.get("title", ""), ""]
    lines.append(f"甲方：{doc.get('party_a', '')}")
    lines.append(f"乙方：{doc.get('party_b', '')}")
    lines.append("")
    for i, clause in enumerate(P.render_doc(doc)):
        lines.append(f"第{i + 1}条　{clause['title']}")
        lines.append(clause["text"])
        lines.append("")
    return "\n".join(lines).strip()


def frozen_text_chars(doc: dict[str, Any]) -> int:
    return sum(len(c.get("text", "")) for c in doc.get("clauses", []))


def calendar_day(day_index: int) -> str:
    """流程日序号（0 起）-> 推进日历 ISO 日期。"""
    return (CAL_BASE_DATE + timedelta(days=int(day_index))).isoformat()


def parse_day(d: str) -> date:
    return date.fromisoformat(d)


def day_within(day: str, valid_from: str, valid_to: str) -> bool:
    return parse_day(valid_from) <= parse_day(day) <= parse_day(valid_to)


def _window_list(party: dict[str, Any]) -> list[int] | None:
    w = party.get("available_windows")
    if not w:
        return None
    try:
        return [int(x) for x in json.loads(w)]
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _party_window_ok(party: dict[str, Any], current_day: int) -> bool:
    """某签署人在当前推进日是否可签：有窗口则须落在窗口内；否则需 >= 最早可签日。"""
    windows = _window_list(party)
    if windows is not None:
        return current_day in windows
    return current_day >= int(party.get("available_day", 0))


def _window_label(party: dict[str, Any]) -> str:
    windows = _window_list(party)
    if windows is not None:
        return "D+" + "/D+".join(str(x) for x in windows)
    return f"D+{int(party.get('available_day', 0))} 起"


# --------------------------------------------------------------------------- #
# 金额抽取：从冻结正文的金额变量取最高值，用于与授权金额上限对齐
# --------------------------------------------------------------------------- #
def contract_amount(doc: dict[str, Any]) -> float | None:
    best = None
    for v in doc.get("variables", []):
        if v.get("kind") != "amount":
            continue
        try:
            num = float(str(v.get("value", "")).replace(",", ""))
        except (ValueError, TypeError):
            continue
        best = num if best is None else max(best, num)
    return best


def authorization_covers_amount(auth: dict[str, Any], amount: float | None) -> bool:
    """授权金额上限（null=不限）是否覆盖合同金额。金额更高一方，代理会被拒。"""
    limit = auth.get("amount_limit")
    if limit is None:
        return True
    if amount is None:
        return True
    return amount <= float(limit)


def authorization_covers_scope(auth: dict[str, Any], scope_kind: str) -> bool:
    try:
        kinds = json.loads(auth.get("scope_kinds_json") or "[]")
    except json.JSONDecodeError:
        kinds = []
    return scope_kind in kinds or "all" in kinds


# --------------------------------------------------------------------------- #
# 基础读取 / 权限
# ------------------------------------------------------------------------------------------------------------------------------------------ #
def _require_signer(actor: dict[str, Any]) -> None:
    if actor.get("role") != ROLE_SIGNER:
        raise ApiError(403, "FORBIDDEN_ROLE",
                       f"账号 {actor.get('display_name')}（{actor.get('role')}）不是授权签署人；"
                       "签署只能由已核准的签署人本人完成")


def _require_admin(actor: dict[str, Any], entity_id: str | None = None) -> None:
    if actor.get("role") != ROLE_ENTITY_ADMIN:
        raise ApiError(403, "FORBIDDEN_ROLE",
                       "只有主体管理员可以核准主体/授权签署人/可签金额事项/起止日/必签人；"
                       "普通经办不能自行把自己列为有权代表")
    if entity_id is not None and actor.get("entity_side") != entity_id:
        raise ApiError(403, "FORBIDDEN_ENTITY",
                       f"主体管理员 {actor.get('display_name')} 只能核准本方（{actor.get('entity_side')}）"
                       f"的签署授权，不能替他方（{entity_id}）核准")


def _get_contract(conn, cid: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM contracts WHERE id=?", (cid,)).fetchone()
    if row is None:
        raise ApiError(404, "CONTRACT_NOT_FOUND", f"合同不存在：{cid}")
    return dict(row)


def _account(conn, account_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    if row is None:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", f"账号不存在：{account_id}")
    return dict(row)


def _name_map(conn) -> dict[str, str]:
    return {r["id"]: r["display_name"] for r in conn.execute("SELECT id,display_name FROM accounts")}


def load_frozen_doc(conn, process: dict[str, Any]) -> dict[str, Any]:
    return json.loads(process["frozen_doc_json"])


def demo_setup(officer: dict[str, Any], legal: dict[str, Any], approver: dict[str, Any],
               counter: dict[str, Any], admin_a: dict[str, Any], admin_b: dict[str, Any]) -> dict[str, Any]:
    """一键准备可交互的签署演示：建合同 -> 双方同哈希接受（但不签署/不定稿）+ 核准 A/B/C 与代理授权。

    签署流程不预先生成，留给用户在 UI 里按组织模式发起与逐人签署。
    """
    from . import services as S
    d = S.create_contract(officer, {"template": "story", "demo_tag": "signing_demo"})
    cid = d["contract"]["id"]
    rev = d["contract"]["work_revision"]
    S.submit_review(officer, cid)
    rid = S.contract_detail(officer, cid)["review_rounds"][-1]["id"]
    S.legal_decide(legal, rid, {"decision": "clear"})
    S.approve_review(approver, rid, {"decision": "approved"})
    sent = S.issue_package(officer, cid, {"format": "full", "base_revision": rev})
    S.apply_package(counter, sent["package"]["id"])
    S.accept_draft(counter, cid, {})
    S.accept_draft(officer, cid, {})
    # 幂等：若已有同签授权跳过（按 signer+entity+active 去重）
    conn = connect()
    try:
        existing = {(r["signer_account_id"], r["entity_id"]) for r in conn.execute(
            "SELECT signer_account_id,entity_id FROM signing_authorizations WHERE status='active'").fetchall()}
    finally:
        conn.close()
    made = []
    for admin, ent, signers in ((admin_a, "A", ["acc_signer_a", "acc_proxy"]), (admin_b, "B", ["acc_signer_b", "acc_signer_c"])):
        for sid in signers:
            if (sid, ent) in existing:
                continue
            body = {"entity_id": ent, "signer_account_id": sid, "scope_kinds": ["contract"],
                    "valid_from": "2026-12-01", "valid_to": "2027-01-31"}
            if sid == "acc_proxy":
                body["amount_limit"] = 1000000
                body["note"] = "代理仅授权较低金额；高额合同不能由其签"
            made.append(grant_authorization(admin, body)["id"])
    return {"contract_id": cid, "ready": True, "authorizations": made}


def reset_signing_tables(conn) -> None:
    """清空签署相关表（仅用于演示/自检重置；不影响协商合同与接受事实）。"""
    for table in ("signing_actions", "signing_copies", "signing_completions", "signing_parties",
                  "signing_processes", "signing_required", "signing_authorizations"):
        conn.execute(f"DELETE FROM {table}")


# ----------------------------------------------------------------- #
# 主体管理员：管理授权
# ----------------------------------------------------------------- #
def list_authorizations(conn, entity_id: str | None = None) -> list[dict[str, Any]]:
    q = "SELECT * FROM signing_authorizations"
    args: tuple = ()
    if entity_id:
        q += " WHERE entity_id=?"
        args = (entity_id,)
    q += " ORDER BY created_at, rowid"
    names = _name_map(conn)
    out = []
    for r in conn.execute(q, args).fetchall():
        d = dict(r)
        d["signer_name"] = names.get(d["signer_account_id"], d["signer_account_id"])
        d["granted_by_name"] = names.get(d["granted_by"], d["granted_by"])
        try:
            d["scope_kinds"] = json.loads(d["scope_kinds_json"])
        except json.JSONDecodeError:
            d["scope_kinds"] = []
        out.append(d)
    return out


def grant_authorization(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """主体管理员核准一名授权签署人：可签金额上限/事项/授权起止日。"""
    _require_admin(actor)
    entity_id = body.get("entity_id")
    if entity_id not in ("A", "B"):
        raise ApiError(422, "VALIDATION", "entity_id 必须是 A 或 B")
    _require_admin(actor, entity_id)
    signer_account_id = body.get("signer_account_id")
    scope_kinds = body.get("scope_kinds") or ["contract"]
    if not isinstance(scope_kinds, list) or not scope_kinds:
        raise ApiError(422, "VALIDATION", "scope_kinds 至少包含一个可签事项类型（如 contract）")
    valid_from = body.get("valid_from")
    valid_to = body.get("valid_to")
    if not valid_from or not valid_to:
        raise ApiError(422, "VALIDATION", "授权起止日（valid_from / valid_to）必填（YYYY-MM-DD）")
    try:
        if parse_day(valid_from) > parse_day(valid_to):
            raise ApiError(422, "VALIDATION", "授权起始日不能晚于截止日")
    except ValueError:
        raise ApiError(422, "VALIDATION", "授权起止日格式必须为 YYYY-MM-DD")
    limit = body.get("amount_limit")
    if limit is not None:
        try:
            limit = float(limit)
        except (ValueError, TypeError):
            raise ApiError(422, "VALIDATION", "amount_limit 必须是数值或留空表示不限")
    conn = connect()
    try:
        signer = _account(conn, signer_account_id)
        if signer["role"] != ROLE_SIGNER:
            raise ApiError(422, "SIGNER_NOT_SIGNER",
                           f"账号 {signer['display_name']} 不是签署人角色，不能授予签署授权")
        if signer.get("entity_side") and signer.get("entity_side") != entity_id:
            raise ApiError(422, "SIGNER_ENTITY_MISMATCH",
                           f"签署人 {signer['display_name']} 归属主体 {signer.get('entity_side')}，"
                           f"不能被 {entity_id} 主体管理员核准")
        ts = now_iso()
        aid = new_id("auth")
        conn.execute(
            "INSERT INTO signing_authorizations(id,entity_id,party_name,signer_account_id,scope_kinds_json,"
            "amount_limit,amount_currency,valid_from,valid_to,granted_by,status,note,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, entity_id, signer["org"], signer_account_id,
             json.dumps(scope_kinds, ensure_ascii=False), limit,
             body.get("amount_currency", "元"), valid_from, valid_to, actor["id"], "active",
             body.get("note", ""), ts, ts),
        )
        add_fact(conn, "__authorizations__", "signing_authorization_granted", account_id=actor["id"],
                 side=entity_id, detail={"authorization_id": aid, "signer": signer_account_id,
                                         "amount_limit": limit, "scope_kinds": scope_kinds,
                                         "valid_from": valid_from, "valid_to": valid_to}, created_at=ts)
        conn.commit()
        row = conn.execute("SELECT * FROM signing_authorizations WHERE id=?", (aid,)).fetchone()
        d = dict(row)
        d["scope_kinds"] = scope_kinds
        d["signer_name"] = signer["display_name"]
        return d
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def revoke_authorization(actor: dict[str, Any], auth_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """撤回某签署人的授权：其签前撤回则不能再新签；已签事实保留（签后不足交主体核查）。"""
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM signing_authorizations WHERE id=?", (auth_id,)).fetchone()
        if row is None:
            raise ApiError(404, "AUTHORIZATION_NOT_FOUND", auth_id)
        auth = dict(row)
        _require_admin(actor, auth["entity_id"])
        conn.execute("UPDATE signing_authorizations SET status='revoked', updated_at=? WHERE id=?",
                     (now_iso(), auth_id))
        add_fact(conn, "__authorizations__", "signing_authorization_revoked", account_id=actor["id"],
                 side=auth["entity_id"], detail={"authorization_id": auth_id,
                                                 "signer": auth["signer_account_id"],
                                                 "reason": body.get("reason", "")})
        conn.commit()
        return {"authorization_id": auth_id, "status": "revoked"}
    finally:
        conn.close()


# ----------------------------------------------------------------- #
# 发起签署：冻结双方已接受的主任务完整文字及组成
# ----------------------------------------------------------------- #
def _accepted_snapshot(conn, cid: str) -> dict[str, Any]:
    """找到双方就同一哈希接受齐备的确定稿快照（签署冻结的唯一合法来源）。"""
    row = conn.execute(
        "SELECT * FROM snapshots WHERE contract_id=? ORDER BY seq DESC LIMIT 1", (cid,)).fetchone()
    if row is None:
        raise ApiError(409, "NO_SNAPSHOT", "合同尚无可冻结的完整确定稿")
    latest = dict(row)
    h = latest["content_hash"]
    a = conn.execute(
        "SELECT 1 FROM acceptances WHERE contract_id=? AND side='A' AND content_hash=? AND superseded=0",
        (cid, h)).fetchone()
    b = conn.execute(
        "SELECT 1 FROM acceptances WHERE contract_id=? AND side='B' AND content_hash=? AND superseded=0",
        (cid, h)).fetchone()
    if not (a and b):
        raise ApiError(409, "NOT_BOTH_ACCEPTED",
                       "正式发起签署前，双方必须已就同一完整文字（同哈希）接受齐备；"
                       "经办接受或单方接受不构成签署前提，且绝不替代签署。",
                       details={"hash": h[:12], "a_accepted": bool(a), "b_accepted": bool(b)})
    return latest


def initiate_signing(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    """冻结主任务完整正文及组成，按主体管理员核准的必签人开一个新签署流程。

    改一字/一附件都应另建文本重开新流程（本函数即"发起新流程"）。
    """
    # 发起方：经办/批准人（代表我方办理发起手续），或主体管理员；签署人本人不能自发起。
    if actor.get("role") not in (ROLE_OFFICER, ROLE_ENTITY_ADMIN):
        raise ApiError(403, "FORBIDDEN_ROLE",
                       "发起签署须由采购经办或主体管理员在本方工作台办理；签署人只能对已发起流程签署")
    org_mode = body.get("org_mode", ORG_JOINT)
    if org_mode not in (ORG_JOINT, ORG_SEPARATE):
        raise ApiError(422, "BAD_ORG_MODE", "org_mode 必须是 joint（追加签署本）或 separate（独立同文副本）")
    scope_kind = body.get("scope_kind", "contract")
    attachments = body.get("attachments") or []
    if not isinstance(attachments, list):
        raise ApiError(422, "VALIDATION", "attachments 必须是清单（可为空）")

    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = _get_contract(conn, cid)
        if c["status"] == "terminated":
            raise ApiError(409, "CONTRACT_TERMINATED", "合同已退出，不能发起签署")
        snap = _accepted_snapshot(conn, cid)
        doc = json.loads(snap["doc_json"])
        # 冻结正文时必须与来源快照哈希一致（防夹带）。
        if frozen_doc_hash(doc) != snap["content_hash"]:
            raise ApiError(409, "FROZEN_HASH_MISMATCH", "冻结正文与双方接受确定稿哈希不一致，拒绝发起")

        # 按组织模式确定必签人序列。独立副本=A/B两侧必签人同时并行；追加=A侧全部再B侧。
        required = _resolve_required(conn, body, org_mode)
        frozen_hash = frozen_doc_hash(doc)
        text = frozen_text(doc)
        manifest = [{"name": a.get("name", ""), "sha256": a.get("sha256", "")} for a in attachments]
        manifest_hash = attachment_manifest_hash(manifest)

        # 同一流程内每人必须依凭"发起时刻仍有效"的授权快照；金额须在授权上限内。
        amount = contract_amount(doc)
        snapshots = []
        for req in required:
            auth = _active_authorization(conn, req["entity_id"], req["signer_account_id"],
                                         scope_kind, amount, snapshot_of=req.get("authorization_id"))
            req["authorization"] = auth
            snapshots.append({"party": req["signer_account_id"], "authorization_id": auth["id"]})

        pid = new_id("sproc")
        ts = now_iso()
        code = body.get("code") or f"SIGN-{c['code']}-{pid[-6:].upper()}"
        # 新流程取代同合同当前未完成的旧流程（改字重签）。原签不迁移。
        # separate（独立副本）可并行共存；joint（追加签署本）同一时刻只能有一本在签。
        prev = None
        if org_mode == ORG_JOINT:
            prev = conn.execute(
                "SELECT id FROM signing_processes WHERE contract_id=? AND status IN ('open','blocked') "
                "ORDER BY created_at DESC LIMIT 1", (cid,)).fetchone()
            if prev:
                # 旧流程被新文本取代：标记 superseded；其旧动作从此不再能证明齐备（原签不迁移）。
                conn.execute("UPDATE signing_processes SET status='superseded' WHERE id=?", (prev["id"],))
        conn.execute(
            "INSERT INTO signing_processes(id,contract_id,code,org_mode,scope_kind,frozen_doc_json,frozen_hash,"
            "frozen_text,frozen_clause_text_chars,attachment_manifest_json,status,current_day,created_by,"
            "created_at,opened_at,supersedes_process_id,source_snapshot_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, cid, code, org_mode, scope_kind, json.dumps(P._doc_core(doc), ensure_ascii=False), frozen_hash,
             text, frozen_text_chars(doc), json.dumps(manifest, ensure_ascii=False), "open", 0, actor["id"], ts,
             ts, prev["id"] if prev else None, snap["id"]),
        )
        for req in required:
            auth = req["authorization"]
            party_id = new_id("sparty")
            conn.execute(
                "INSERT INTO signing_parties(id,process_id,entity_id,signer_account_id,display_name,sign_order,"
                "available_day,available_windows,authorization_id,authorization_snapshot_json,status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (party_id, pid, req["entity_id"], req["signer_account_id"], req["display_name"],
                 req["sign_order"], int(req.get("available_day", 0)),
                 json.dumps(req["available_windows"], ensure_ascii=False) if req.get("available_windows") else None,
                 auth["id"], json.dumps(auth, ensure_ascii=False), "required"),
            )
        # 独立副本模式：为每个必签人签发一份同文副本。
        if org_mode == ORG_SEPARATE:
            for i, req in enumerate(required, start=1):
                conn.execute(
                    "INSERT INTO signing_copies(id,process_id,copy_no,entity_id,signer_account_id,doc_hash,"
                    "attachment_manifest_hash,content_ok,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (new_id("scopy"), pid, i, req["entity_id"], req["signer_account_id"], frozen_hash,
                     manifest_hash, 1, "issued", ts),
                )
        add_fact(conn, cid, "signing_process_opened", account_id=actor["id"], side="A",
                 detail={"process_id": pid, "code": code, "org_mode": org_mode,
                         "frozen_hash": frozen_hash[:16], "required": len(required),
                         "source_snapshot": snap["id"], "supersedes": prev["id"] if prev else None},
                 created_at=ts)
        conn.commit()
        return process_detail(conn, pid, actor)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _resolve_required(conn, body: dict[str, Any], org_mode: str) -> list[dict[str, Any]]:
    """确定并校验必签人序列：必须全部来自主体管理员已核准的授权签署人，普通经办不能自列。"""
    explicit = body.get("required")
    if explicit:
        required = []
        for i, r in enumerate(explicit, start=1):
            required.append({"entity_id": r.get("entity_id"), "signer_account_id": r.get("signer_account_id"),
                             "display_name": r.get("display_name") or "", "sign_order": int(r.get("sign_order", i)),
                             "available_day": int(r.get("available_day", 0)),
                             "available_windows": r.get("available_windows"),
                             "authorization_id": r.get("authorization_id")})
        # 顺序必须明确且唯一（追加模式尤其要紧）。
        orders = [x["sign_order"] for x in required]
        if sorted(orders) != list(range(1, len(orders) + 1)):
            raise ApiError(422, "REQUIRED_ORDER", "必签人 sign_order 必须是从 1 开始的连续无重复序号")
        for x in required:
            if x["entity_id"] not in ("A", "B"):
                raise ApiError(422, "REQUIRED_ENTITY", "必签人 entity_id 必须是 A 或 B")
            signer = _account(conn, x["signer_account_id"])
            if signer.get("entity_side") and signer.get("entity_side") != x["entity_id"]:
                raise ApiError(422, "REQUIRED_ENTITY_MISMATCH",
                               f"必签人 {signer['display_name']} 归属 {signer.get('entity_side')}，"
                               f"与声明 {x['entity_id']} 不符")
            x["display_name"] = x["display_name"] or signer["display_name"]
        return required
    # 无显式清单：取 A、B 两侧全部 active 授权签署人，A 全序在前、B 在后（追加语义）；独立副本同序并行。
    rows = conn.execute(
        "SELECT * FROM signing_authorizations WHERE status='active' ORDER BY entity_id, created_at, rowid"
    ).fetchall()
    if not rows:
        raise ApiError(409, "NO_AUTHORIZED_SIGNERS",
                       "尚无任何主体管理员核准的授权签署人，不能发起签署；"
                       "请管理员先核准主体、可签金额事项、起止日与必签人")
    required = []
    order = 1
    for r in rows:
        d = dict(r)
        required.append({"entity_id": d["entity_id"], "signer_account_id": d["signer_account_id"],
                         "display_name": _account(conn, d["signer_account_id"])["display_name"],
                         "sign_order": order, "available_day": 0, "authorization_id": d["id"]})
        order += 1
    return required


def _active_authorization(conn, entity_id: str, signer_account_id: str, scope_kind: str,
                          amount: float | None, snapshot_of: str | None = None) -> dict[str, Any]:
    """取发起时刻有效（未被撤回、日期覆盖、金额事项足够）的授权；缺一即拒。"""
    if snapshot_of:
        row = conn.execute("SELECT * FROM signing_authorizations WHERE id=?", (snapshot_of,)).fetchone()
        if row is None:
            raise ApiError(404, "AUTHORIZATION_NOT_FOUND", snapshot_of)
        auth = dict(row)
    else:
        row = conn.execute(
            "SELECT * FROM signing_authorizations WHERE entity_id=? AND signer_account_id=? AND status='active' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (entity_id, signer_account_id)).fetchone()
        if row is None:
            raise ApiError(403, "NO_ACTIVE_AUTHORIZATION",
                           f"签署人 {signer_account_id} 在主体 {entity_id} 没有有效授权，不能列入必签人")
        auth = dict(row)
    if auth["status"] != "active":
        raise ApiError(403, "AUTHORIZATION_REVOKED",
                       f"签署人 {auth['signer_name'] if 'signer_name' in auth else auth['signer_account_id']} "
                       "的授权已被撤回，不能新签或列入新流程")
    if auth["entity_id"] != entity_id:
        raise ApiError(403, "AUTHORIZATION_ENTITY_MISMATCH", "授权主体与必签主体不一致")
    if not authorization_covers_scope(auth, scope_kind):
        raise ApiError(403, "OUT_OF_SCOPE",
                       f"授权范围 {auth['scope_kinds_json']} 不包含本次事项类型 {scope_kind}，不能发起")
    if not authorization_covers_amount(auth, amount):
        raise ApiError(403, "AMOUNT_EXCEEDS_AUTHORIZATION",
                       f"合同金额 {amount} 超出签署人授权上限 {auth['amount_limit']}，不能由其签署",
                       details={"contract_amount": amount, "amount_limit": auth["amount_limit"]})
    # 授权起止日相对发起当天（推进日历 day 0 = 基准日）必须覆盖。
    today = calendar_day(0)
    if not day_within(today, auth["valid_from"], auth["valid_to"]):
        raise ApiError(403, "AUTHORIZATION_EXPIRED",
                       f"授权起止日 {auth['valid_from']} ~ {auth['valid_to']} 不覆盖发起日 {today}")
    return auth


# ----------------------------------------------------------------- #
# 签署动作：本人签署 / 未知回执按动作号查询
# ----------------------------------------------------------------- #
def _find_party(conn, process_id: str, account_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM signing_parties WHERE process_id=? AND signer_account_id=?",
        (process_id, account_id)).fetchone()
    if row is None:
        raise ApiError(403, "NOT_A_PARTY",
                       "当前账号不是本签署流程的必签人；只输入姓名或收到提醒不能替代本人签署")
    return dict(row)


def _get_process(conn, process_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM signing_processes WHERE id=?", (process_id,)).fetchone()
    if row is None:
        raise ApiError(404, "PROCESS_NOT_FOUND", process_id)
    return dict(row)


def sign(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """本人签署：逐人展示可读全文 -> 明确确认 -> 模拟端保存签署人/时刻/冻结摘要/动作号。

    client_ref 幂等：同一 ref 重复调用返回同一动作，不创建第二次签。
    """
    _require_signer(actor)
    client_ref = body.get("client_ref")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        proc = _get_process(conn, process_id)
        cid = proc["contract_id"]
        party = _find_party(conn, process_id, actor["id"])
        # 幂等：同一 client_ref 已签过 -> 返回原动作，绝不第二次签。
        if client_ref:
            existing = conn.execute(
                "SELECT * FROM signing_actions WHERE process_id=? AND party_id=? AND client_ref=?",
                (process_id, party["id"], client_ref)).fetchone()
            if existing:
                conn.commit()
                return {"idempotent": True, "action": _action_view(conn, dict(existing)),
                        "process": process_detail(conn, process_id, actor)}
        a = conn.execute(
            "SELECT * FROM signing_actions WHERE process_id=? AND party_id=? AND status='signed'",
            (process_id, party["id"])).fetchone()
        if a is not None:
            conn.commit()
            return {"idempotent": True, "action": _action_view(conn, dict(a)),
                    "process": process_detail(conn, process_id, actor)}
        if proc["status"] not in ("open", "blocked"):
            raise ApiError(409, "PROCESS_NOT_OPEN", f"签署流程状态为 {proc['status']}，不能签署")
        # 逐人确认：必须提交他看到并确认的冻结全文摘要，必须与流程冻结摘要一致。
        seen_hash = body.get("seen_doc_hash")
        if not seen_hash or seen_hash != proc["frozen_hash"]:
            raise ApiError(422, "TEXT_NOT_CONFIRMED",
                           "签署前必须逐人展示并确认冻结全文；seen_doc_hash 缺失或与冻结摘要不一致，"
                           "只输入姓名/收到提醒/下载文书都不算签署",
                           details={"expected": proc["frozen_hash"][:16], "got": (seen_hash or "")[:16]})
        # 授权现时校验：撤回 -> 不能新签。
        auth_snap = json.loads(party["authorization_snapshot_json"])
        live = _active_authorization(conn, party["entity_id"], party["signer_account_id"],
                                     body.get("scope_kind", "contract"), contract_amount(load_frozen_doc(conn, proc)),
                                     snapshot_of=party["authorization_id"])
        # 若发起时授权的起止日不含当前推进日 -> 视为已不可签（授权过期）。
        today = calendar_day(int(proc["current_day"]))
        if not day_within(today, live["valid_from"], live["valid_to"]):
            raise ApiError(403, "AUTHORIZATION_NOT_ACTIVE_TODAY",
                           f"当前推进日 {today} 不在授权期 {live['valid_from']}~{live['valid_to']}，不能签署")
        # 金额/事项仍须覆盖（避免代理越权签高额）。
        if not authorization_covers_amount(live, contract_amount(load_frozen_doc(conn, proc))):
            raise ApiError(403, "AMOUNT_EXCEEDS_AUTHORIZATION", "合同金额超出该签署人授权上限，不能签")
        if not authorization_covers_scope(live, body.get("scope_kind", "contract")):
            raise ApiError(403, "OUT_OF_SCOPE", "本次签署事项不在该签署人授权范围")
        # 同文追加签署本：必须先有前一顺序的签署动作（后签者等前一份文件）。
        if proc["org_mode"] == ORG_JOINT:
            earlier = conn.execute(
                "SELECT signer_account_id, display_name, sign_order FROM signing_parties "
                "WHERE process_id=? AND sign_order<? AND status='required'", (process_id, party["sign_order"])
            ).fetchall()
            if earlier:
                names = "、".join(f"第{e['sign_order']}序 {e['display_name']}" for e in earlier)
                raise ApiError(409, "PREVIOUS_SIGNATURE_MISSING",
                               f"追加签署本须按顺序：{names} 尚未签署，本签署人不能先签（须等前一份文件）",
                               details={"pending_before": [dict(e) for e in earlier]})
        # 逐人可签时间：须到本签署人最早可签推进日；若声明了窗口，则当前推进日必须落在某窗口内。
        if not _party_window_ok(party, int(proc["current_day"])):
            raise ApiError(409, "SIGNER_NOT_AVAILABLE_YET",
                           f"当前推进日 {calendar_day(int(proc['current_day']))} 不在 {party['display_name']} "
                           f"的可签时间（{_window_label(party)}），暂不能签署"
                           f"（流程保持未齐，不以经办接受补齐）",
                           details={"current_day": int(proc["current_day"]),
                                    "available_day": int(party["available_day"]),
                                    "windows": _window_list(party)})
        # 独立副本：确认该副本正文与流程同文；不符则不能签（须单列不合格并通知重签）。
        copy_id = None
        if proc["org_mode"] == ORG_SEPARATE:
            cpy = conn.execute(
                "SELECT * FROM signing_copies WHERE process_id=? AND signer_account_id=? "
                "AND status IN ('issued','defective') ORDER BY copy_no LIMIT 1",
                (process_id, actor["id"])).fetchone()
            if cpy is None:
                raise ApiError(409, "NO_COPY", "当前签署人在独立副本模式没有待签副本")
            cpy = dict(cpy)
            if cpy["content_ok"] != 1 or cpy["doc_hash"] != proc["frozen_hash"]:
                raise ApiError(409, "COPY_CONTENT_MISMATCH",
                               "该独立副本内容与冻结正文不符，不能签署；须单列不合格并通知重签",
                               details={"copy_id": cpy["id"]})
            copy_id = cpy["id"]
        # 形成签署动作。
        ts = now_iso()
        current_day = int(proc["current_day"])
        today = calendar_day(current_day)
        action_no = f"SA-{proc['code']}-{party['sign_order']}-{sha256_hex(ts + actor['id'] + party['id'])[:10].upper()}"
        sig_digest = sha256_hex(P.canonical_json({
            "protocol": SIGN_PROTOCOL, "action_no": action_no, "process": process_id,
            "signer": actor["id"], "doc_hash": proc["frozen_hash"], "text_hash": proc["frozen_hash"],
            "signed_at": ts, "mode": "joint_append" if proc["org_mode"] == ORG_JOINT else "separate_copy",
        }))
        act_id = new_id("sact")
        conn.execute(
            "INSERT INTO signing_actions(id,process_id,contract_id,party_id,entity_id,signer_account_id,action_no,"
            "doc_hash,frozen_text_hash,sign_seen_doc_hash,sign_mode,copy_id,client_ref,signed_at,signed_day,"
            "appointment_day,signature_digest,status,receipt_status,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (act_id, process_id, cid, party["id"], party["entity_id"], actor["id"], action_no,
             proc["frozen_hash"], proc["frozen_hash"], seen_hash,
             "joint_append" if proc["org_mode"] == ORG_JOINT else "separate_copy", copy_id, client_ref,
             ts, today, calendar_day(int(party["available_day"]),
                                     ), sig_digest, "signed",
             "unknown" if body.get("receipt_unknown") else "returned", ts),
            )
        conn.execute("UPDATE signing_parties SET status='signed', signature_id=? WHERE id=?",
                     (act_id, party["id"]))
        if copy_id:
            conn.execute("UPDATE signing_copies SET status='signed', signature_action_no=? WHERE id=?",
                         (action_no, copy_id))
        add_fact(conn, cid, "signing_action_recorded", account_id=actor["id"], side=party["entity_id"],
                 detail={"process_id": process_id, "action_no": action_no, "signer": actor["display_name"],
                         "doc_hash": proc["frozen_hash"][:16], "mode": proc["org_mode"],
                         "day": calendar_day(int(proc["current_day"]))}, created_at=ts)
        conn.commit()
        return {"action": _action_view(conn, dict(conn.execute(
                    "SELECT * FROM signing_actions WHERE id=?", (act_id,)).fetchone())),
                "process": process_detail(conn, process_id, actor)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def lookup_action(actor: dict[str, Any], action_no: str) -> dict[str, Any]:
    """未知回执时按原动作号查询：返回真实端内记录，不创建第二次签。"""
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM signing_actions WHERE action_no=?", (action_no,)).fetchone()
        if row is None:
            raise ApiError(404, "ACTION_NOT_FOUND",
                           f"签署端动作号 {action_no} 无本地记录；未知回执不能凭猜测重签，"
                           "请按原动作号继续查询")
        act = dict(row)
        # 仅签署人本人、主体管理员或经办可查。
        if not (actor.get("role") in (ROLE_ENTITY_ADMIN, ROLE_OFFICER) or actor["id"] == act["signer_account_id"]):
            raise ApiError(403, "FORBIDDEN_ROLE", "无权查询该签署动作")
        conn.commit()
        return _action_view(conn, act)
    finally:
        conn.close()


def _action_view(conn, act: dict[str, Any]) -> dict[str, Any]:
    names = _name_map(conn)
    proc = conn.execute("SELECT * FROM signing_processes WHERE id=?", (act["process_id"],)).fetchone()
    d = dict(act)
    d["signer_name"] = names.get(d["signer_account_id"], d["signer_account_id"])
    d["process_code"] = proc["code"] if proc else ""
    d["frozen_hash_matches"] = bool(proc and d["doc_hash"] == proc["frozen_hash"])
    return d


# ----------------------------------------------------------------- #
# 独立副本：标记某副本内容不符（单列不合格并通知重签）
# ----------------------------------------------------------------- #
def flag_copy_defective(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = connect()
    try:
        proc = _get_process(conn, process_id)
        if proc["org_mode"] != ORG_SEPARATE:
            raise ApiError(400, "NOT_SEPARATE_MODE", "只有独立副本模式存在副本清单")
        if actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
            raise ApiError(403, "FORBIDDEN_ROLE", "仅经办/主体管理员可对副本做核查标记")
        copy_no = int(body.get("copy_no"))
        row = conn.execute("SELECT * FROM signing_copies WHERE process_id=? AND copy_no=?",
                           (process_id, copy_no)).fetchone()
        if row is None:
            raise ApiError(404, "COPY_NOT_FOUND", f"副本序号 {copy_no} 不存在")
        cpy = dict(row)
        conn.execute(
            "UPDATE signing_copies SET content_ok=0, status='defective', defect_note=? WHERE id=?",
            (body.get("note", "副本内容与冻结正文不符，须重签"), cpy["id"]),
        )
        # 其他人对原文的已签事实不删除；仅将该副本对应签署人的状态标为 invalid（待重签）。
        conn.execute("UPDATE signing_parties SET status='invalid', note=? WHERE process_id=? AND signer_account_id=?",
                     ("副本内容不符，须重签", process_id, cpy["signer_account_id"]))
        add_fact(conn, proc["contract_id"], "signing_copy_defective", account_id=actor["id"],
                 side=cpy["entity_id"],
                 detail={"process_id": process_id, "copy_no": copy_no, "signer": cpy["signer_account_id"],
                         "note": body.get("note", "")})
        conn.commit()
        return {"copy_id": cpy["id"], "copy_no": copy_no, "status": "defective"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def reissue_copy(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """为不合格副本的签署人重新签发一份同文副本（保持其他人已签事实）。"""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        proc = _get_process(conn, process_id)
        if proc["status"] not in ("open", "blocked"):
            raise ApiError(409, "PROCESS_NOT_OPEN", f"流程状态 {proc['status']} 不能重签副本")
        if actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
            raise ApiError(403, "FORBIDDEN_ROLE", "仅经办/主体管理员可重签副本")
        signer = body.get("signer_account_id")
        if not signer:
            raise ApiError(422, "VALIDATION", "需指定 signer_account_id 以重签其副本")
        max_no = conn.execute("SELECT COALESCE(MAX(copy_no),0) m FROM signing_copies WHERE process_id=?",
                              (process_id,)).fetchone()["m"]
        old = conn.execute("SELECT entity_id FROM signing_parties WHERE process_id=? AND signer_account_id=?",
                           (process_id, signer)).fetchone()
        if old is None:
            raise ApiError(404, "NOT_A_PARTY", "该账号不是本流程必签人")
        ts = now_iso()
        # 旧副本 superseded（事实保留），新副本同文签发。
        conn.execute("UPDATE signing_copies SET status='superseded' WHERE process_id=? AND signer_account_id=? "
                     "AND status='defective'", (process_id, signer))
        new_idv = new_id("scopy")
        conn.execute(
            "INSERT INTO signing_copies(id,process_id,copy_no,entity_id,signer_account_id,doc_hash,"
            "attachment_manifest_hash,content_ok,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (new_idv, process_id, int(max_no) + 1, old["entity_id"], signer, proc["frozen_hash"],
             attachment_manifest_hash(json.loads(proc["attachment_manifest_json"] or "[]")), 1, "issued", ts),
        )
        conn.execute("UPDATE signing_parties SET status='required', note='' WHERE process_id=? AND signer_account_id=?",
                     (process_id, signer))
        add_fact(conn, proc["contract_id"], "signing_copy_reissued", account_id=actor["id"], side=old["entity_id"],
                 detail={"process_id": process_id, "copy_id": new_idv, "copy_no": int(max_no) + 1, "signer": signer},
                 created_at=ts)
        conn.commit()
        return {"copy_id": new_idv, "copy_no": int(max_no) + 1, "status": "issued"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ----------------------------------------------------------------- #
# 推进日历：由管理员推进；实际可签日由动作产生
# ----------------------------------------------------------------- #
def advance_calendar(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = connect()
    try:
        proc = _get_process(conn, process_id)
        if actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
            raise ApiError(403, "FORBIDDEN_ROLE", "仅经办/主体管理员可推进演示日历")
        if proc["status"] not in ("open", "blocked"):
            raise ApiError(409, "PROCESS_NOT_OPEN", f"流程状态 {proc['status']} 不能推进日历")
        delta = int(body.get("days", 1))
        if delta < 0:
            raise ApiError(422, "VALIDATION", "推进天数不能为负")
        new_day = int(proc["current_day"]) + delta
        conn.execute("UPDATE signing_processes SET current_day=? WHERE id=?", (new_day, process_id))
        add_fact(conn, proc["contract_id"], "signing_calendar_advanced", account_id=actor["id"],
                 detail={"process_id": process_id, "day": new_day, "date": calendar_day(new_day)})
        conn.commit()
        return {"process_id": process_id, "current_day": new_day, "current_date": calendar_day(new_day)}
    finally:
        conn.close()


# ----------------------------------------------------------------- #
# 完成组成与核验：真实端内记录 + 当前流程 + 确切文字三者同时证明
# ----------------------------------------------------------------- #
def completion_status(conn, proc: dict[str, Any]) -> dict[str, Any]:
    parties = [dict(r) for r in conn.execute(
        "SELECT * FROM signing_parties WHERE process_id=? ORDER BY sign_order", (proc["id"],)).fetchall()]
    actions = [dict(r) for r in conn.execute(
        "SELECT * FROM signing_actions WHERE process_id=? AND status='signed' ORDER BY signed_at",
        (proc["id"],)).fetchall()]
    reasons: list[str] = []
    # 1) 必须是当前有效流程（未取消、未被新流程取代、未停归档）。
    if proc["status"] == "cancelled":
        reasons.append("流程已被取消，旧页/旧动作不能归档")
    elif proc["status"] == "blocked":
        reasons.append("流程已因签后权限不足移交主体核查，归档已暂停")
    elif proc["status"] not in ("open", "completed"):
        reasons.append(f"流程状态 {proc['status']} 不是当前有效流程")
    # 2) 每个必签人都有本人真实动作（不只姓名/提醒）。
    for p in parties:
        if p["status"] != "signed":
            reasons.append(f"{p['display_name']}（第{p['sign_order']}序）尚未由本人签署"
                           if p["status"] != "invalid" else
                           f"{p['display_name']}（第{p['sign_order']}序）副本不合格待重签")
    # 3) 动作所指摘要必须等于冻结正文摘要（确切文字）。
    actions_ok = [a for a in actions if a["doc_hash"] == proc["frozen_hash"]
                  and a["frozen_text_hash"] == proc["frozen_hash"]
                  and a["sign_seen_doc_hash"] == proc["frozen_hash"]]
    if len(actions_ok) != len(actions):
        reasons.append(f"{len(actions) - len(actions_ok)} 个签署动作所指摘要与冻结正文不一致")
    # 4) 独立副本模式：每份副本须同文且合格；不合格单列，其他人已签事实保留但不构成齐备。
    copies: list[dict[str, Any]] = []
    if proc["org_mode"] == ORG_SEPARATE:
        for c in conn.execute("SELECT * FROM signing_copies WHERE process_id=? ORDER BY copy_no",
                              (proc["id"],)).fetchall():
            c = dict(c)
            if c["status"] == "superseded":
                continue
            if c["status"] == "defective" or c["content_ok"] == 0:
                reasons.append(f"第{c['copy_no']}号副本（{c['signer_account_id']}）内容不符，单列不合格待重签")
            elif c["doc_hash"] != proc["frozen_hash"]:
                reasons.append(f"第{c['copy_no']}号副本与冻结正文不同文")
            elif c["status"] == "signed":
                copies.append(c)
        signed_copies = [c for c in copies]
        if len(signed_copies) != len(parties):
            reasons.append("独立副本齐备需全部副本均已分别签署并同文")
    # 5) 同文追加：动作数量须等于必签人数且相互顺序连续（后签者看到先前签署）。
    if proc["org_mode"] == ORG_JOINT:
        if len(actions_ok) != len(parties):
            reasons.append("追加签署本须每个必签者依次在同一文件上追加签署")
    complete = (not reasons) and len(parties) > 0 and all(p["status"] == "signed" for p in parties)
    return {"complete": complete, "reasons": reasons, "parties": parties,
            "actions": actions_ok, "copies": copies, "required_count": len(parties),
            "signed_count": sum(1 for p in parties if p["status"] == "signed"),
            "org_mode": proc["org_mode"],
            "earliest_possible_day": _earliest_possible(proc, parties)}


def finalize_signing(actor: dict[str, Any], process_id: str) -> dict[str, Any]:
    """签齐核验 -> 生成完成组成记录（保留全部副本清单 / 组合摘要）。"""
    if actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
        raise ApiError(403, "FORBIDDEN_ROLE", "签齐核验与定稿归档须由经办/主体管理员办理")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        proc = _get_process(conn, process_id)
        existing = conn.execute("SELECT * FROM signing_completions WHERE process_id=?", (process_id,)).fetchone()
        if existing:
            conn.commit()
            return {"completion": dict(existing), "idempotent": True}
        status = completion_status(conn, proc)
        if not status["complete"]:
            raise ApiError(409, "SIGNING_NOT_COMPLETE",
                           "签署尚未由真实端内记录、当前有效流程与确切冻结文字共同证明齐备，不能归档",
                           details={"reasons": status["reasons"],
                                    "required": status["required_count"], "signed": status["signed_count"]})
        doc = load_frozen_doc(conn, proc)
        if frozen_doc_hash(doc) != proc["frozen_hash"]:
            raise ApiError(409, "FROZEN_HASH_MISMATCH", "冻结正文哈希核验失败，停止归档")
        # 组合摘要：冻结摘要 + 每个必签人的动作号（独立副本另含全部副本清单）。
        action_nos = sorted([a["action_no"] for a in status["actions"]])
        copies_manifest = []
        if proc["org_mode"] == ORG_SEPARATE:
            for c in status["copies"]:
                copies_manifest.append({"copy_no": c["copy_no"], "copy_id": c["id"],
                                        "signer": c["signer_account_id"], "doc_hash": c["doc_hash"],
                                        "action_no": c["signature_action_no"]})
        completion_digest = sha256_hex(P.canonical_json({
            "protocol": SIGN_PROTOCOL, "process_id": process_id, "frozen_hash": proc["frozen_hash"],
            "actions": action_nos, "copies": copies_manifest, "org_mode": proc["org_mode"]}))
        # 实际齐备的推进日历日：取所有签署动作 signed_day 的最大值（真实动作产生）。
        days = [a["signed_day"] for a in status["actions"]] or [calendar_day(0)]
        complete_day = max(days, key=lambda d: parse_day(d))
        # 两路理论最早齐备日对照。
        earliest_possible = _earliest_possible(proc, status["parties"])
        ts = now_iso()
        comp_id = new_id("scomp")
        conn.execute(
            "INSERT INTO signing_completions(id,process_id,contract_id,org_mode,doc_hash,frozen_text_hash,"
            "required_count,signed_count,completion_digest,copies_manifest_json,earliest_complete_day,"
            "earliest_possible_day,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (comp_id, process_id, proc["contract_id"], proc["org_mode"], proc["frozen_hash"],
             proc["frozen_hash"], status["required_count"], status["signed_count"], completion_digest,
             json.dumps(copies_manifest, ensure_ascii=False), complete_day, earliest_possible,
             actor["id"], ts),
        )
        conn.execute("UPDATE signing_processes SET status='completed', completed_at=?, completion_id=? WHERE id=?",
                     (ts, comp_id, process_id))
        add_fact(conn, proc["contract_id"], "signing_completed", account_id=actor["id"], side="A",
                 detail={"process_id": process_id, "completion_id": comp_id, "doc_hash": proc["frozen_hash"][:16],
                         "signed": status["signed_count"], "complete_day": complete_day,
                         "org_mode": proc["org_mode"], "copies": len(copies_manifest)}, created_at=ts)
        conn.commit()
        row = conn.execute("SELECT * FROM signing_completions WHERE id=?", (comp_id,)).fetchone()
        return {"completion": dict(row)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _earliest_possible(proc: dict[str, Any], parties: list[dict[str, Any]]) -> str:
    """该组织模式的理论最早齐备日（仅作对照说明，实际以真实动作产生的 complete_day 为准）。

    - separate（独立副本，并行）：每人只需在自己的可签窗口里出现一次即可并行签署，取各自最早可签日的最大值；
    - joint（追加签署本，串行）：第 i 序须等前序签完，故逐序贪心地取「≥ 前序完成次日」的最小可签日。
    """
    def earliest_of(p: dict[str, Any], not_before: int) -> int:
        windows = _window_list(p)
        avail = int(p.get("available_day", 0))
        if windows:
            cand = [w for w in windows if w >= not_before]
            return min(cand) if cand else max(windows)  # 窗口全在前 -> 取最大窗口（实际上不可达）
        return max(avail, not_before)

    if proc["org_mode"] == ORG_JOINT:
        day = -1
        for p in parties:
            day = earliest_of(p, day + 1)
        return calendar_day(max(day, 0))
    return calendar_day(max([earliest_of(p, 0) for p in parties] or [0]))


# ----------------------------------------------------------------- #
# 签署后权限不足：交主体核查、停归档、保留事实
# ----------------------------------------------------------------- #
def flag_scope_deficiency(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """签后才发现当时范围不足 -> 停止后续归档并保留事实，交主体核查，不自行认定真假合同。"""
    conn = connect()
    try:
        proc = _get_process(conn, process_id)
        if actor.get("role") != ROLE_ENTITY_ADMIN:
            raise ApiError(403, "FORBIDDEN_ROLE", "只有主体管理员可以发起签后权限核查并停归档")
        if actor.get("entity_side") not in (None, "A", "B"):
            pass
        ts = now_iso()
        reason = body.get("reason", "签后核查发现签署时授权范围不足")
        conn.execute("UPDATE signing_processes SET status='blocked', block_reason=? WHERE id=?",
                     (reason, process_id))
        add_fact(conn, proc["contract_id"], "signing_scope_flagged", account_id=actor["id"], side="A",
                 detail={"process_id": process_id, "reason": reason,
                         "note": "平台停后续归档并保留已签事实，不自行认定合同真假，交主体核查"}, created_at=ts)
        conn.commit()
        return {"process_id": process_id, "status": "blocked", "block_reason": reason}
    finally:
        conn.close()


# ----------------------------------------------------------------- #
# 取消流程：取消后旧页/旧动作不能重签；事实保留
# ----------------------------------------------------------------- #
def cancel_process(actor: dict[str, Any], process_id: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        proc = _get_process(conn, process_id)
        if actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
            raise ApiError(403, "FORBIDDEN_ROLE", "仅经办/主体管理员可取消签署流程")
        if proc["status"] in ("completed", "cancelled"):
            conn.commit()
            return {"process_id": process_id, "status": proc["status"], "idempotent": True}
        ts = now_iso()
        reason = body.get("reason", "发起方取消本次签署流程")
        conn.execute("UPDATE signing_processes SET status='cancelled', cancelled_at=?, cancelled_by=?, "
                     "cancel_reason=? WHERE id=?", (ts, actor["id"], reason, process_id))
        # 已产生的签署动作标记 void（作废但不删除事实）。
        conn.execute("UPDATE signing_actions SET status='void' WHERE process_id=? AND status='signed'",
                     (process_id,))
        add_fact(conn, proc["contract_id"], "signing_cancelled", account_id=actor["id"], side="A",
                 detail={"process_id": process_id, "reason": reason,
                         "note": "取消后旧签署页/旧动作不能再签；已签动作事实保留并作废"}, created_at=ts)
        conn.commit()
        return {"process_id": process_id, "status": "cancelled", "cancelled_at": ts, "reason": reason}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ----------------------------------------------------------------- #
# 读取：流程详情 / 列表
# ----------------------------------------------------------------- #
def my_signing_queue(conn, actor: dict[str, Any]) -> list[dict[str, Any]]:
    """授权签署人的"我的待签"：跨合同列出本人被列入的全部签署流程。"""
    rows = conn.execute(
        "SELECT p.*, sp.status AS me_status, sp.sign_order, sp.available_day, sp.available_windows, "
        "sp.entity_id AS my_entity FROM signing_parties sp JOIN signing_processes p ON p.id=sp.process_id "
        "WHERE sp.signer_account_id=? ORDER BY p.created_at DESC", (actor["id"],)).fetchall()
    names = _name_map(conn)
    titles = {r["id"]: r["title"] for r in conn.execute("SELECT id,title FROM contracts").fetchall()}
    out = []
    for r in rows:
        d = dict(r)
        out.append({
            "process_id": d["id"], "process_code": d["code"], "contract_id": d["contract_id"],
            "contract_title": titles.get(d["contract_id"], d["contract_id"]),
            "org_mode": d["org_mode"], "process_status": d["status"], "current_day": d["current_day"],
            "frozen_hash": d["frozen_hash"], "me_status": d["me_status"],
            "sign_order": d["sign_order"], "available_day": d["available_day"],
            "available_windows": _window_list(d), "entity_id": d["my_entity"],
            "signed_count": conn.execute("SELECT COUNT(*) n FROM signing_parties WHERE process_id=? AND status='signed'",
                                          (d["id"],)).fetchone()["n"],
            "required_count": conn.execute("SELECT COUNT(*) n FROM signing_parties WHERE process_id=?",
                                            (d["id"],)).fetchone()["n"],
            "can_sign_now": d["me_status"] == "required" and d["status"] == "open"
                            and _party_window_ok(d, int(d["current_day"])) and (
                                d["org_mode"] != ORG_JOINT or all(
                                    x["status"] == "signed" for x in conn.execute(
                                        "SELECT status FROM signing_parties WHERE process_id=? AND sign_order<?",
                                        (d["id"], d["sign_order"]))),
                            ),
        })
    return out


def process_detail(conn, process_id: str, actor: dict[str, Any], _open_conn_ok: bool = False) -> dict[str, Any]:
    proc = _get_process(conn, process_id)
    names = _name_map(conn)
    parties = []
    for r in conn.execute("SELECT * FROM signing_parties WHERE process_id=? ORDER BY sign_order",
                          (process_id,)).fetchall():
        d = dict(r)
        d["authorization_snapshot"] = json.loads(d.pop("authorization_snapshot_json") or "{}")
        d["available_windows"] = _window_list(d)
        d["has_action"] = d["status"] == "signed"
        parties.append(d)
    actions = []
    for r in conn.execute("SELECT * FROM signing_actions WHERE process_id=? ORDER BY signed_at",
                          (process_id,)).fetchall():
        a = dict(r)
        a["signer_name"] = names.get(a["signer_account_id"], a["signer_account_id"])
        actions.append(a)
    copies = [dict(r) for r in conn.execute(
        "SELECT * FROM signing_copies WHERE process_id=? ORDER BY copy_no", (process_id,)).fetchall()]
    attachments = json.loads(proc["attachment_manifest_json"] or "[]")
    doc = load_frozen_doc(conn, proc)
    status = completion_status(conn, proc)
    # 当前签署人的"可签视图"：完整冻结全文 + 今天是否可签 + 顺序前置/日历/副本是否就绪。
    today = calendar_day(int(proc["current_day"]))
    my_party = next((p for p in parties if p["signer_account_id"] == actor["id"]), None)
    can_sign_now, my_block_reason = False, ""
    if my_party and proc["status"] in ("open", "blocked"):
        if my_party["status"] == "signed":
            my_block_reason = "已签署"
        elif my_party["status"] == "invalid":
            my_block_reason = "副本不合格待重签"
        elif not _party_window_ok(my_party, int(proc["current_day"])):
            my_block_reason = (f"须在可签时间 {_window_label(my_party)}（当前 {today}）")
        elif proc["org_mode"] == ORG_JOINT:
            pending_before = [p for p in parties
                              if p["sign_order"] < my_party["sign_order"] and p["status"] != "signed"]
            if pending_before:
                my_block_reason = "须等待前序签署完成：" + "、".join(p["display_name"] for p in pending_before)
            else:
                can_sign_now = True
        else:
            can_sign_now = True
    detail = {
        "process": {k: proc[k] for k in (
            "id", "contract_id", "code", "org_mode", "frozen_hash", "frozen_clause_text_chars",
            "status", "current_day", "created_at", "opened_at", "completed_at", "cancelled_at",
            "cancelled_by", "cancel_reason", "block_reason", "completion_id", "supersedes_process_id",
            "source_snapshot_id")},
        "process_doc": doc,
        "frozen_text": proc["frozen_text"],
        "attachments": attachments,
        "parties": parties,
        "actions": actions,
        "copies": copies,
        "completion_status": {
            "complete": status["complete"], "reasons": status["reasons"],
            "required_count": status["required_count"], "signed_count": status["signed_count"],
            "earliest_possible_day": status.get("earliest_possible_day"),
        },
        "calendar": {"current_day": int(proc["current_day"]), "current_date": today,
                     "base_date": CAL_BASE_DATE.isoformat()},
        "me": {"account_id": actor["id"], "is_party": bool(my_party),
               "party": my_party, "can_sign_now": can_sign_now, "block_reason": my_block_reason},
        "protocol": SIGN_PROTOCOL,
    }
    comp = conn.execute("SELECT * FROM signing_completions WHERE process_id=?", (process_id,)).fetchone()
    detail["completion"] = dict(comp) if comp else None
    return detail


def list_processes(conn, cid: str, actor: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    names = _name_map(conn)
    for r in conn.execute("SELECT * FROM signing_processes WHERE contract_id=? ORDER BY created_at DESC",
                          (cid,)).fetchall():
        p = dict(r)
        parties = conn.execute("SELECT status FROM signing_parties WHERE process_id=?",
                               (p["id"],)).fetchall()
        p["required_count"] = len(parties)
        p["signed_count"] = sum(1 for x in parties if x["status"] == "signed")
        p["created_by_name"] = names.get(p["created_by"], p["created_by"])
        out.append({k: p[k] for k in (
            "id", "code", "org_mode", "status", "frozen_hash", "current_day", "created_at",
            "completed_at", "cancelled_at", "required_count", "signed_count", "created_by_name",
            "supersedes_process_id", "source_snapshot_id", "block_reason")})
    return out


def get_frozen_text_for_signer(conn, process_id: str, actor: dict[str, Any]) -> dict[str, Any]:
    """给签署人逐人展示可读全文（本人、经办、主体管理员可读）。"""
    proc = _get_process(conn, process_id)
    party = conn.execute("SELECT 1 FROM signing_parties WHERE process_id=? AND signer_account_id=?",
                         (process_id, actor["id"])).fetchone()
    if not party and actor.get("role") not in (ROLE_ENTITY_ADMIN, ROLE_OFFICER):
        raise ApiError(403, "NOT_A_PARTY", "只有本流程必签人或经办/主体管理员可读取冻结全文")
    doc = load_frozen_doc(conn, proc)
    rendered = P.render_doc(doc)
    return {"process_id": process_id, "code": proc["code"], "frozen_hash": proc["frozen_hash"],
            "frozen_text": proc["frozen_text"], "doc": doc, "rendered": rendered,
            "attachments": json.loads(proc["attachment_manifest_json"] or "[]"),
            "org_mode": proc["org_mode"],
            "note": "这是签署将指向的冻结全文；确认后签署动作绑定该摘要，改一字即需另开新流程"}
