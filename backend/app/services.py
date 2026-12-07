"""业务服务层：合同协商状态机与全部操作。

所有写操作使用显式事务；对外（对方模拟账号）可见的数据经过 shape_for_counterparty
塑形，legal_notes / review_rounds / 我方工作稿永不进入外部响应或文书包。
"""

from __future__ import annotations

import json
from typing import Any

from . import protocol as P
from .db import (
    INTERNAL_ROLES,
    ROLE_APPROVER,
    ROLE_COUNTER,
    ROLE_LEGAL,
    ROLE_OFFICER,
    SIDE_BY_ROLE,
    add_fact,
    connect,
    new_id,
    now_iso,
    row_to_dict,
)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


# --------------------------------------------------------------------------- #
# 基础读取 / 权限
# --------------------------------------------------------------------------- #
def get_account(account_id: str | None) -> dict[str, Any]:
    if not account_id:
        raise ApiError(401, "NO_ACCOUNT", "缺少 X-Account-Id 请求头，请先选择测试账号登录")
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ApiError(401, "UNKNOWN_ACCOUNT", f"账号不存在：{account_id}")
    return dict(row)


def require_roles(actor: dict[str, Any], *roles: str) -> None:
    if actor.get("role") not in roles:
        raise ApiError(403, "FORBIDDEN_ROLE",
                       f"账号 {actor.get('display_name')}（{actor.get('role')}）无权执行该操作，需要角色：{', '.join(roles)}")


def get_contract_row(conn, contract_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM contracts WHERE id=?", (contract_id,)).fetchone()
    if row is None:
        raise ApiError(404, "CONTRACT_NOT_FOUND", f"合同不存在：{contract_id}")
    return dict(row)


def load_working_doc(conn, contract_id: str) -> dict[str, Any]:
    """从可编辑的 clauses/variables 行重建当前工作稿 Doc（规范结构）。"""
    crows = conn.execute(
        "SELECT id,title,text FROM clauses WHERE contract_id=? ORDER BY position, rowid",
        (contract_id,),
    ).fetchall()
    vrows = conn.execute(
        "SELECT key,label,kind,value,unit,source_clause_id FROM variables WHERE contract_id=? ORDER BY rowid",
        (contract_id,),
    ).fetchall()
    c = get_contract_row(conn, contract_id)
    return P.make_doc(
        title=c["title"], party_a=c["party_a"], party_b=c["party_b"],
        clauses=[dict(r) for r in crows],
        variables=[dict(r) for r in vrows],
    )


def load_snapshot_doc(conn, snapshot_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if row is None:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", f"确定稿快照不存在：{snapshot_id}")
    snap = dict(row)
    try:
        doc = json.loads(snap["doc_json"])
    except json.JSONDecodeError as exc:
        raise ApiError(500, "SNAPSHOT_CORRUPT", f"快照内容无法解析：{exc}")
    return snap, doc


def account_name_map(conn) -> dict[str, str]:
    return {r["id"]: r["display_name"] for r in conn.execute("SELECT id,display_name FROM accounts").fetchall()}


# --------------------------------------------------------------------------- #
# 种子（由 db.init_db 在空库时调用，复用同一连接）
# --------------------------------------------------------------------------- #
def _persist_doc_as_working(conn, contract_id: str, doc: dict[str, Any]) -> None:
    ts = now_iso()
    for i, c in enumerate(doc["clauses"]):
        conn.execute(
            "INSERT INTO clauses(id,contract_id,position,title,text,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (c["id"], contract_id, i, c["title"], c["text"], ts, ts),
        )
    for v in doc["variables"]:
        vid = new_id("var")
        conn.execute(
            "INSERT INTO variables(id,contract_id,key,label,kind,value,unit,source_clause_id,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (vid, contract_id, v["key"], v["label"], v["kind"], v["value"], v.get("unit", ""),
             v.get("source_clause_id"), ts, ts),
        )


def _insert_snapshot(conn, contract_id: str, *, side: str, author_id: str | None, kind: str,
                     doc: dict[str, Any], fmt: str | None = None, package_id: str | None = None,
                     parent_snapshot_id: str | None = None, round_no: int = 0, note: str = "") -> dict[str, Any]:
    seq_row = conn.execute("SELECT COALESCE(MAX(seq),0)+1 AS s FROM snapshots WHERE contract_id=?",
                           (contract_id,)).fetchone()
    sid = new_id("snap")
    ts = now_iso()
    conn.execute(
        "INSERT INTO snapshots(id,contract_id,seq,side,author_id,kind,format,doc_json,content_hash,"
        "package_id,parent_snapshot_id,round_no,note,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, contract_id, int(seq_row["s"]), side, author_id, kind, fmt,
         json.dumps(P._doc_core(doc), ensure_ascii=False), P.doc_hash(doc),
         package_id, parent_snapshot_id, round_no, note, ts),
    )
    row = conn.execute("SELECT * FROM snapshots WHERE id=?", (sid,)).fetchone()
    return dict(row)


def seed_story_contract(conn) -> str:
    ts = now_iso()
    cid = "ct_story_001"
    doc = P.story_doc()
    conn.execute(
        "INSERT INTO contracts(id,code,title,party_a,party_b,status,owner_id,base_snapshot_id,"
        "work_revision,demo_tag,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, "CT-2026-001", doc["title"], doc["party_a"], doc["party_b"], "drafting",
         "acc_officer", None, 1, None, ts, ts),
    )
    _persist_doc_as_working(conn, cid, doc)
    snap = _insert_snapshot(conn, cid, side="A", author_id="acc_officer", kind="seed", doc=doc,
                            note="初始示范稿（虚构商业约定）")
    conn.execute("UPDATE contracts SET base_snapshot_id=? WHERE id=?", (snap["id"], cid))
    conn.execute(
        "INSERT INTO legal_notes(id,contract_id,clause_id,author_id,risk_level,category,content,suggestion,"
        "status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("note_seed_legal_1", cid, "cl_breach", "acc_legal", "high", "定义与期限联动风险",
         "【内部私域】第5.1条的违约期限变量 breach_term（15日）与第1.1条“交付日”定义变量 delivery_date "
         "通过显式条款引用 ⟦r:cl_def⟧ 联动：对方若只把违约期限改长，同时替换交付日定义或其取值，"
         "违约金起算基准与解除权阈值会一起漂移。经办人若只盯红字一行，可能接受完全不同的义务。",
         "回稿对照时必须同时核对变量变更、定义条款内容差异与全部受影响引用/使用位置；"
         "对 delivery_date 的任何改动要求对方说明理由，并由业务批准人复核后再决定是否回稿。",
         "open", ts, ts),
    )
    conn.execute(
        "INSERT INTO inbox_state(contract_id,recipient_side,current_snapshot_id,baseline_hash,cleared,updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (cid, "B", None, None, 0, ts),
    )
    add_fact(conn, cid, "contract_seeded", account_id="acc_officer", side="A",
             detail={"template": "story", "clauses": len(doc["clauses"]),
                     "variables": len(doc["variables"])}, created_at=ts)
    add_fact(conn, cid, "legal_note_added", account_id="acc_legal", side="A",
             detail={"note_id": "note_seed_legal_1", "clause_id": "cl_breach", "risk": "high"},
             created_at=ts)
    return cid


# --------------------------------------------------------------------------- #
# 合同列表 / 详情（角色塑形）
# --------------------------------------------------------------------------- #
def _readiness(conn, cid: str) -> dict[str, Any]:
    latest = conn.execute(
        "SELECT * FROM snapshots WHERE contract_id=? ORDER BY seq DESC LIMIT 1", (cid,)).fetchone()
    if latest is None:
        return {"ready": False, "hash": None, "latest_snapshot_id": None,
                "a": None, "b": None}
    h = latest["content_hash"]
    a = conn.execute(
        "SELECT * FROM acceptances WHERE contract_id=? AND side='A' AND content_hash=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid, h)).fetchone()
    b = conn.execute(
        "SELECT * FROM acceptances WHERE contract_id=? AND side='B' AND content_hash=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid, h)).fetchone()
    names = account_name_map(conn)

    def acc(r):
        if r is None:
            return None
        d = dict(r)
        d["account_name"] = names.get(d["account_id"], d["account_id"])
        return d

    return {"ready": bool(a and b), "hash": h, "latest_snapshot_id": latest["id"],
            "latest_seq": latest["seq"], "a": acc(a), "b": acc(b)}


_EXTERNAL_FACT_KINDS = {
    "contract_seeded", "contract_created", "package_sent", "package_applied",
    "counter_reply_sent", "package_rejected", "acceptance_recorded",
    "proposal_withdrawn", "contract_exited", "baseline_cleared",
    "baseline_supplement_request", "contract_finalized", "negotiation_reopened",
    "package_downloaded",
}


def timeline(conn, cid: str, actor: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM facts WHERE contract_id=? ORDER BY seq", (cid,)).fetchall()
    names = account_name_map(conn)
    out = []
    for r in rows:
        d = dict(r)
        if actor is not None and actor["role"] == ROLE_COUNTER and d["kind"] not in _EXTERNAL_FACT_KINDS:
            continue
        try:
            d["detail"] = json.loads(d["detail_json"])
        except json.JSONDecodeError:
            d["detail"] = {}
        d.pop("detail_json", None)
        d["account_name"] = names.get(d.get("account_id"), "") if d.get("account_id") else ""
        out.append(d)
    return out


def _package_brief(conn, p: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(p["payload_json"])
    except json.JSONDecodeError:
        payload = {}
    return {
        "id": p["id"], "contract_id": p["contract_id"], "direction": p["direction"],
        "sender_side": p["sender_side"], "recipient_side": p["recipient_side"],
        "format": p["format"], "round_no": p["round_no"], "status": p["status"],
        "summary": p["summary"], "created_at": p["created_at"],
        "payload_hash": p["payload_hash"],
        "baseline_hash": p["baseline_hash"], "result_hash": p["result_hash"],
        "applied_snapshot_id": p["applied_snapshot_id"], "applied_at": p["applied_at"],
        "withdrawn_at": p["withdrawn_at"],
        "payload_stats": {
            "clause_count": payload.get("clause_count"),
            "clause_text_chars": payload.get("clause_text_chars"),
            "op_count": payload.get("op_count"),
            "ops_text_chars": payload.get("ops_text_chars"),
            "payload_chars": P.package_payload_chars(payload) if payload else None,
        },
        "note": payload.get("note", ""),
    }


def list_contracts(actor: dict[str, Any]) -> list[dict[str, Any]]:
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM contracts ORDER BY created_at DESC, rowid DESC").fetchall()
        out = []
        for r in rows:
            c = dict(r)
            rd = _readiness(conn, c["id"])
            pkg_count = conn.execute("SELECT COUNT(*) n FROM packages WHERE contract_id=?",
                                     (c["id"],)).fetchone()["n"]
            inbound_unread = 0
            if actor["role"] == ROLE_COUNTER:
                inbound_unread = conn.execute(
                    "SELECT COUNT(*) n FROM packages WHERE contract_id=? AND direction='outbound' "
                    "AND status='sent'", (c["id"],)).fetchone()["n"]
            else:
                inbound_unread = conn.execute(
                    "SELECT COUNT(*) n FROM packages WHERE contract_id=? AND direction='inbound' "
                    "AND status='sent'", (c["id"],)).fetchone()["n"]
            out.append({
                "id": c["id"], "code": c["code"], "title": c["title"],
                "party_a": c["party_a"], "party_b": c["party_b"], "status": c["status"],
                "demo_tag": c["demo_tag"], "work_revision": c["work_revision"],
                "created_at": c["created_at"], "updated_at": c["updated_at"],
                "package_count": pkg_count, "unread_count": inbound_unread,
                "readiness_ready": rd["ready"], "current_hash": (rd["hash"] or "")[:12],
            })
        return out
    finally:
        conn.close()


def contract_detail(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    conn = connect()
    try:
        c = get_contract_row(conn, cid)
        readiness = _readiness(conn, cid)
        tl = timeline(conn, cid, actor)
        # 授权签署人只能看到签署所需的最少信息；内部私域（法务备注/审核/工作稿）不外露。
        if actor["role"] == "signer":
            return {
                "view": "signer",
                "contract": {k: c[k] for k in ("id", "code", "title", "party_a", "party_b",
                                                "status", "created_at", "updated_at")},
                "readiness": {"ready": readiness["ready"], "hash": readiness["hash"]},
                "timeline": [],
                "external_notice": "授权签署人仅可经「我的待签 / 签署办理」查看主体管理员核准的冻结全文并签署；内部起草、法务私域与协商记录不可见。",
            }
        if actor["role"] == ROLE_COUNTER:
            inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
            pkgs = [_package_brief(conn, dict(r)) for r in conn.execute(
                "SELECT * FROM packages WHERE contract_id=? AND direction='outbound' ORDER BY created_at",
                (cid,)).fetchall()]
            return {
                "view": "counterparty",
                "contract": {k: c[k] for k in ("id", "code", "title", "party_a", "party_b",
                                                "status", "created_at", "updated_at")},
                "readiness": readiness,
                "inbox": dict(inbox) if inbox else {"contract_id": cid, "cleared": 0,
                                                    "current_snapshot_id": None, "baseline_hash": None},
                "packages": pkgs,
                "timeline": tl,
                "external_notice": "对方模拟端仅可见交换文书与接受/拒绝事实；我方内部备注与审核记录不可见。",
            }
        clauses = [dict(r) for r in conn.execute(
            "SELECT * FROM clauses WHERE contract_id=? ORDER BY position, rowid", (cid,)).fetchall()]
        variables = [dict(r) for r in conn.execute(
            "SELECT * FROM variables WHERE contract_id=? ORDER BY rowid", (cid,)).fetchall()]
        notes = []
        names = account_name_map(conn)
        for r in conn.execute("SELECT * FROM legal_notes WHERE contract_id=? ORDER BY created_at",
                              (cid,)).fetchall():
            n = dict(r)
            n["author_name"] = names.get(n["author_id"], n["author_id"])
            notes.append(n)
        reviews = []
        for r in conn.execute("SELECT * FROM review_rounds WHERE contract_id=? ORDER BY seq",
                              (cid,)).fetchall():
            rv = dict(r)
            rv["submitted_by_name"] = names.get(rv["submitted_by"], rv["submitted_by"])
            rv["legal_by_name"] = names.get(rv.get("legal_by"), "") if rv.get("legal_by") else ""
            rv["decision_by_name"] = names.get(rv.get("decision_by"), "") if rv.get("decision_by") else ""
            reviews.append(rv)
        inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
        supplement = conn.execute(
            "SELECT COUNT(*) n FROM facts WHERE contract_id=? AND kind='baseline_supplement_request'",
            (cid,)).fetchone()["n"]
        final = conn.execute("SELECT id,content_hash,finalized_at,a_acceptance_id,b_acceptance_id "
                             "FROM final_contracts WHERE contract_id=?", (cid,)).fetchone()
        inbound = [_package_brief(conn, dict(r)) for r in conn.execute(
            "SELECT * FROM packages WHERE contract_id=? AND direction='inbound' ORDER BY created_at",
            (cid,)).fetchall()]
        outbound = [_package_brief(conn, dict(r)) for r in conn.execute(
            "SELECT * FROM packages WHERE contract_id=? AND direction='outbound' ORDER BY created_at",
            (cid,)).fetchall()]
        return {
            "view": "internal",
            "contract": c,
            "clauses": clauses,
            "variables": variables,
            "notes": notes,
            "review_rounds": reviews,
            "readiness": readiness,
            "timeline": tl,
            "inbox": dict(inbox) if inbox else None,
            "supplement_requested": supplement > 0,
            "final": dict(final) if final else None,
            "inbound_packages": inbound,
            "outbound_packages": outbound,
        }
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 创建合同
# --------------------------------------------------------------------------- #
def create_contract(actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER, ROLE_APPROVER)
    template = body.get("template", "story")
    cid = new_id("ct")
    ts = now_iso()
    if template == "story":
        doc = P.story_doc()
        title = body.get("title") or P.STORY_TITLE
        party_a, party_b = P.STORY_PARTY_A, P.STORY_PARTY_B
    elif template == "scale100":
        doc = P.scale_doc(100)
        title = body.get("title") or "百条规模协商合同（100条×100字）"
        party_a, party_b = P.STORY_PARTY_A, P.STORY_PARTY_B
    elif template == "sign_100k":
        # 签署办理规模演示：1000 条 × 100 字 = 100,000 字冻结正文（约 100KB 级）。
        doc = P.scale_doc(1000, prefix="签署规模合同")
        title = body.get("title") or "签署规模合同（1000条×100字≈100KB）"
        party_a, party_b = P.STORY_PARTY_A, P.STORY_PARTY_B
    else:
        doc = P.make_doc(title=body.get("title") or "新建设工程合同（空白稿）",
                         party_a=body.get("party_a", P.STORY_PARTY_A),
                         party_b=body.get("party_b", P.STORY_PARTY_B), clauses=[], variables=[])
        title, party_a, party_b = doc["title"], doc["party_a"], doc["party_b"]
    code = body.get("code") or f"CT-{uuid_hex(8).upper()}"
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO contracts(id,code,title,party_a,party_b,status,owner_id,base_snapshot_id,"
            "work_revision,demo_tag,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, code, title, party_a, party_b, "drafting", actor["id"], None, 1,
             body.get("demo_tag"), ts, ts),
        )
        _persist_doc_as_working(conn, cid, doc)
        snap = _insert_snapshot(conn, cid, side="A", author_id=actor["id"], kind="seed", doc=doc,
                                note="创建时初始稿")
        conn.execute("UPDATE contracts SET base_snapshot_id=? WHERE id=?", (snap["id"], cid))
        conn.execute(
            "INSERT INTO inbox_state(contract_id,recipient_side,current_snapshot_id,baseline_hash,cleared,updated_at) "
            "VALUES (?,?,?,?,?,?)", (cid, "B", None, None, 0, ts))
        add_fact(conn, cid, "contract_created", account_id=actor["id"], side="A",
                 detail={"template": template, "code": code, "clauses": len(doc["clauses"]),
                         "variables": len(doc["variables"])}, created_at=ts)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def uuid_hex(n: int = 8) -> str:
    import uuid
    return uuid.uuid4().hex[:n]


def reset_demo_data() -> dict[str, int]:
    conn = connect()
    try:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM contracts WHERE demo_tag IS NOT NULL").fetchall()]
        for cid in ids:
            for table, col in (("clauses", "contract_id"), ("variables", "contract_id"),
                               ("legal_notes", "contract_id"), ("review_rounds", "contract_id"),
                               ("snapshots", "contract_id"), ("packages", "contract_id"),
                               ("acceptances", "contract_id"), ("rejections", "contract_id"),
                               ("facts", "contract_id"), ("inbox_state", "contract_id"),
                               ("final_contracts", "contract_id")):
                conn.execute(f"DELETE FROM {table} WHERE {col}=?", (cid,))
            conn.execute("DELETE FROM contracts WHERE id=?", (cid,))
        # 签署办理的演示数据整体重建（授权与流程不按合同号绑定，演示重置时清空以保持幂等）。
        from . import signing as SG
        SG.reset_signing_tables(conn)
        conn.execute("DELETE FROM facts WHERE contract_id='__authorizations__'")
        conn.commit()
        return {"deleted_contracts": len(ids)}
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 工作稿编辑（经办）
# --------------------------------------------------------------------------- #
def _mutate_contract(conn, cid: str) -> dict[str, Any]:
    c = get_contract_row(conn, cid)
    if c["status"] == "terminated":
        raise ApiError(409, "CONTRACT_TERMINATED", "合同已退出/终止，所有编辑被冻结")
    if c["status"] == "finalized":
        raise ApiError(409, "CONTRACT_FINALIZED", "合同已定稿；如需修改请另开协商（新建轮次）")
    conn.execute("UPDATE contracts SET work_revision=work_revision+1, updated_at=? WHERE id=?",
                 (now_iso(), cid))
    return get_contract_row(conn, cid)


def add_clause(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    title = (body.get("title") or "").strip()
    text = body.get("text") or ""
    if not title:
        raise ApiError(422, "VALIDATION", "条款标题不能为空")
    clid = body.get("id") or new_id("cl")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = _mutate_contract(conn, cid)
        exists = conn.execute("SELECT 1 FROM clauses WHERE contract_id=? AND id=?", (cid, clid)).fetchone()
        if exists:
            raise ApiError(409, "CLAUSE_ID_EXISTS", f"稳定条款 id 已存在：{clid}")
        max_pos = conn.execute("SELECT COALESCE(MAX(position),-1)+1 p FROM clauses WHERE contract_id=?",
                               (cid,)).fetchone()["p"]
        at = body.get("at_index")
        if at is None and body.get("after_id"):
            row = conn.execute("SELECT position FROM clauses WHERE contract_id=? AND id=?",
                               (cid, body["after_id"])).fetchone()
            at = (row["position"] + 1) if row else max_pos
        position = int(at) if at is not None else max_pos
        conn.execute("UPDATE clauses SET position=position+1 WHERE contract_id=? AND position>=?",
                     (cid, position))
        ts = now_iso()
        conn.execute(
            "INSERT INTO clauses(id,contract_id,position,title,text,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)", (clid, cid, position, title, text, ts, ts))
        add_fact(conn, cid, "clause_added", account_id=actor["id"], side="A",
                 detail={"clause_id": clid, "title": title, "position": position})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def update_clause(actor: dict[str, Any], cid: str, clid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM clauses WHERE contract_id=? AND id=?", (cid, clid)).fetchone()
        if row is None:
            raise ApiError(404, "CLAUSE_NOT_FOUND", f"合同 {cid} 内不存在稳定条款 {clid}")
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        title = body.get("title", row["title"])
        text = body.get("text", row["text"])
        conn.execute("UPDATE clauses SET title=?, text=?, updated_at=? WHERE contract_id=? AND id=?",
                     (title, text, now_iso(), cid, clid))
        add_fact(conn, cid, "clause_updated", account_id=actor["id"], side="A",
                 detail={"clause_id": clid, "title": title})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def reorder_clauses(actor: dict[str, Any], cid: str, ordered_ids: list[str]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        rows = conn.execute("SELECT id FROM clauses WHERE contract_id=?", (cid,)).fetchall()
        current = [r["id"] for r in rows]
        if sorted(ordered_ids) != sorted(current):
            raise ApiError(422, "REORDER_SET_MISMATCH",
                           "重排顺序包含的条款集合与当前条款不一致（不能丢失或新增 id）",
                           details={"current": current, "requested": ordered_ids})
        for i, clid in enumerate(ordered_ids):
            conn.execute("UPDATE clauses SET position=?, updated_at=? WHERE contract_id=? AND id=?",
                         (i, now_iso(), cid, clid))
        add_fact(conn, cid, "clauses_reordered", account_id=actor["id"], side="A",
                 detail={"ordered_ids": ordered_ids})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def move_clause(actor: dict[str, Any], cid: str, clid: str, direction: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        row = conn.execute("SELECT id,position FROM clauses WHERE contract_id=? AND id=?",
                           (cid, clid)).fetchone()
        if row is None:
            raise ApiError(404, "CLAUSE_NOT_FOUND", f"合同 {cid} 内不存在稳定条款 {clid}")
        rows = conn.execute("SELECT id FROM clauses WHERE contract_id=? ORDER BY position", (cid,)).fetchall()
        ids = [r["id"] for r in rows]
        i = ids.index(clid)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        conn.close()
        return reorder_clauses(actor, cid, ids)
    finally:
        conn.close()


def delete_clause(actor: dict[str, Any], cid: str, clid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM clauses WHERE contract_id=? AND id=?", (cid, clid)).fetchone()
        if row is None:
            raise ApiError(404, "CLAUSE_NOT_FOUND", f"合同 {cid} 内不存在稳定条款 {clid}")
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        conn.execute("DELETE FROM clauses WHERE contract_id=? AND id=?", (cid, clid))
        # 位置紧凑化
        rows = conn.execute("SELECT id FROM clauses WHERE contract_id=? ORDER BY position", (cid,)).fetchall()
        for i, r in enumerate(rows):
            conn.execute("UPDATE clauses SET position=? WHERE contract_id=? AND id=?", (i, cid, r["id"]))
        add_fact(conn, cid, "clause_deleted", account_id=actor["id"], side="A",
                 detail={"clause_id": clid, "title": row["title"],
                         "note": "删除后若仍有 ⟦r:id⟧ 标记将形成悬空引用，发送校验会阻断"})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def upsert_variable(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    key = (body.get("key") or "").strip()
    if not key:
        raise ApiError(422, "VALIDATION", "变量 key 不能为空")
    kind = body.get("kind", "text")
    if kind in ("amount", "term") and not str(body.get("value", "")).strip():
        raise ApiError(422, "VALIDATION", f"{kind} 变量必须有明确值")
    if kind in ("amount", "term") and not str(body.get("unit", "")).strip():
        raise ApiError(422, "VALIDATION", f"{kind} 变量必须有明确单位")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        existing = conn.execute("SELECT * FROM variables WHERE contract_id=? AND key=?", (cid, key)).fetchone()
        ts = now_iso()
        if existing:
            conn.execute(
                "UPDATE variables SET label=?,kind=?,value=?,unit=?,source_clause_id=?,updated_at=? "
                "WHERE contract_id=? AND key=?",
                (body.get("label", existing["label"]), kind, str(body.get("value", existing["value"])),
                 body.get("unit", existing["unit"]), body.get("source_clause_id", existing["source_clause_id"]),
                 ts, cid, key))
            vid = existing["id"]
        else:
            vid = new_id("var")
            conn.execute(
                "INSERT INTO variables(id,contract_id,key,label,kind,value,unit,source_clause_id,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (vid, cid, key, body.get("label", key), kind, str(body.get("value", "")),
                 body.get("unit", ""), body.get("source_clause_id"), ts, ts))
        add_fact(conn, cid, "variable_upserted", account_id=actor["id"], side="A",
                 detail={"variable_key": key, "kind": kind, "value": body.get("value"),
                         "unit": body.get("unit", "")})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def update_variable(actor: dict[str, Any], vid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM variables WHERE id=?", (vid,)).fetchone()
        if row is None:
            raise ApiError(404, "VARIABLE_NOT_FOUND", vid)
        cid = row["contract_id"]
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        conn.execute(
            "UPDATE variables SET label=COALESCE(?,label), kind=COALESCE(?,kind), "
            "value=COALESCE(?,value), unit=COALESCE(?,unit), source_clause_id=COALESCE(?,source_clause_id), "
            "updated_at=? WHERE id=?",
            (body.get("label"), body.get("kind"),
             str(body["value"]) if "value" in body else None,
             body.get("unit"), body.get("source_clause_id"), now_iso(), vid))
        add_fact(conn, cid, "variable_updated", account_id=actor["id"], side="A",
                 detail={"variable_key": row["key"], "changes": {k: body[k] for k in body}})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


def delete_variable(actor: dict[str, Any], vid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM variables WHERE id=?", (vid,)).fetchone()
        if row is None:
            raise ApiError(404, "VARIABLE_NOT_FOUND", vid)
        cid = row["contract_id"]
        conn.execute("BEGIN IMMEDIATE")
        _mutate_contract(conn, cid)
        conn.execute("DELETE FROM variables WHERE id=?", (vid,))
        add_fact(conn, cid, "variable_deleted", account_id=actor["id"], side="A",
                 detail={"variable_key": row["key"]})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return contract_detail(actor, cid)


# --------------------------------------------------------------------------- #
# 校验 / 差异 / 引用图
# --------------------------------------------------------------------------- #
def validation_report(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    conn = connect()
    try:
        get_contract_row(conn, cid)
        doc = load_working_doc(conn, cid)
        problems = P.validate_doc(doc)
        edges = P.reference_edges(doc)
        usages = P.variable_usages(doc)
        no_map = P.clause_number_map(doc)
        clauses_view = P.render_doc(doc)
        return {
            "valid": not P.has_blocking_problem(problems),
            "problems": problems,
            "edges": edges,
            "variable_usages": usages,
            "clause_numbers": no_map,
            "rendered_clauses": clauses_view,
            "doc_hash": P.doc_hash(doc),
            "clause_text_chars": sum(len(c["text"]) for c in doc["clauses"]),
        }
    finally:
        conn.close()


def working_diff(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    conn = connect()
    try:
        c = get_contract_row(conn, cid)
        current = load_working_doc(conn, cid)
        base_doc = None
        if c["base_snapshot_id"]:
            _, base_doc = load_snapshot_doc(conn, c["base_snapshot_id"])
        if base_doc is None:
            base_doc = P.make_doc(title=c["title"], party_a=c["party_a"], party_b=c["party_b"],
                                  clauses=[], variables=[])
        report = P.diff_docs(base_doc, current)
        report["base_snapshot_id"] = c["base_snapshot_id"]
        report["base_hash"] = P.doc_hash(base_doc)
        report["current_hash"] = P.doc_hash(current)
        return report
    finally:
        conn.close()


def snapshot_detail(actor: dict[str, Any], sid: str) -> dict[str, Any]:
    conn = connect()
    try:
        snap, doc = load_snapshot_doc(conn, sid)
        rendered = P.render_doc(doc)
        return {"snapshot": snap, "doc": doc, "rendered": rendered,
                "verification": {"hash_match": P.doc_hash(doc) == snap["content_hash"],
                                 "problems": P.validate_doc(doc)}}
    finally:
        conn.close()


def list_snapshots(actor: dict[str, Any], cid: str) -> list[dict[str, Any]]:
    conn = connect()
    try:
        names = account_name_map(conn)
        out = []
        for r in conn.execute("SELECT * FROM snapshots WHERE contract_id=? ORDER BY seq", (cid,)).fetchall():
            d = dict(r)
            d["author_name"] = names.get(d.get("author_id"), "") if d.get("author_id") else ""
            d["clause_count"] = len(json.loads(d["doc_json"]).get("clauses", []))
            out.append(d)
        return out
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 内部审核：提交 -> 法务意见/清理 -> 业务批准
# --------------------------------------------------------------------------- #
def submit_review(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] in ("terminated", "finalized"):
            raise ApiError(409, "CONTRACT_NOT_EDITABLE", f"合同状态 {c['status']} 不能提交审核")
        doc = load_working_doc(conn, cid)
        problems = P.validate_doc(doc)
        if P.has_blocking_problem(problems):
            raise ApiError(422, "INTEGRITY_BLOCKED",
                           "工作稿存在悬空引用/缺失变量等阻断问题，不能提交审核",
                           details={"problems": problems})
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM review_rounds WHERE contract_id=?",
                           (cid,)).fetchone()["s"]
        rid = new_id("review")
        ts = now_iso()
        conn.execute(
            "INSERT INTO review_rounds(id,contract_id,seq,submitted_by,submitted_at,work_revision,work_hash,"
            "legal_status,decision) VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, cid, seq, actor["id"], ts, c["work_revision"], P.doc_hash(doc),
             "pending", "pending"))
        add_fact(conn, cid, "review_submitted", account_id=actor["id"], side="A",
                 detail={"review_id": rid, "seq": seq, "work_revision": c["work_revision"],
                         "work_hash": P.doc_hash(doc)[:12]}, created_at=ts)
        conn.commit()
        return {"review_id": rid, "seq": seq, "work_hash": P.doc_hash(doc), "status": "pending"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def add_legal_note(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_LEGAL)
    content = (body.get("content") or "").strip()
    if not content:
        raise ApiError(422, "VALIDATION", "法务备注内容不能为空")
    conn = connect()
    try:
        get_contract_row(conn, cid)
        nid = new_id("note")
        ts = now_iso()
        conn.execute(
            "INSERT INTO legal_notes(id,contract_id,clause_id,author_id,risk_level,category,content,suggestion,"
            "status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (nid, cid, body.get("clause_id"), actor["id"], body.get("risk_level", "medium"),
             body.get("category", "通用风险"), content, body.get("suggestion", ""),
             body.get("status", "open"), ts, ts))
        add_fact(conn, cid, "legal_note_added", account_id=actor["id"], side="A",
                 detail={"note_id": nid, "clause_id": body.get("clause_id"),
                         "risk": body.get("risk_level", "medium")}, created_at=ts)
        conn.commit()
        return {"note_id": nid}
    finally:
        conn.close()


def update_legal_note(actor: dict[str, Any], nid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_LEGAL)
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM legal_notes WHERE id=?", (nid,)).fetchone()
        if row is None:
            raise ApiError(404, "NOTE_NOT_FOUND", nid)
        conn.execute("UPDATE legal_notes SET status=COALESCE(?,status), updated_at=? WHERE id=?",
                     (body.get("status"), now_iso(), nid))
        conn.commit()
        return {"note_id": nid, "status": body.get("status", row["status"])}
    finally:
        conn.close()


def legal_decide(actor: dict[str, Any], rid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_LEGAL)
    decision = body.get("decision")
    if decision not in ("clear", "flag"):
        raise ApiError(422, "VALIDATION", "法务结论必须是 clear（风险已清）或 flag（保留风险提示）")
    conn = connect()
    try:
        rv = conn.execute("SELECT * FROM review_rounds WHERE id=?", (rid,)).fetchone()
        if rv is None:
            raise ApiError(404, "REVIEW_NOT_FOUND", rid)
        ts = now_iso()
        conn.execute(
            "UPDATE review_rounds SET legal_status=?, legal_by=?, legal_at=?, legal_comment=? WHERE id=?",
            ("cleared" if decision == "clear" else "flagged", actor["id"], ts,
             body.get("comment", ""), rid))
        add_fact(conn, rv["contract_id"], "legal_decided", account_id=actor["id"], side="A",
                 detail={"review_id": rid, "decision": decision})
        conn.commit()
        return {"review_id": rid, "legal_status": "cleared" if decision == "clear" else "flagged"}
    finally:
        conn.close()


def approve_review(actor: dict[str, Any], rid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_APPROVER)
    decision = body.get("decision", "approved")
    if decision not in ("approved", "changes_requested"):
        raise ApiError(422, "VALIDATION", "批准结论必须是 approved 或 changes_requested")
    conn = connect()
    try:
        rv = conn.execute("SELECT * FROM review_rounds WHERE id=?", (rid,)).fetchone()
        if rv is None:
            raise ApiError(404, "REVIEW_NOT_FOUND", rid)
        ts = now_iso()
        conn.execute(
            "UPDATE review_rounds SET decision=?, decision_by=?, decision_at=?, decision_comment=? WHERE id=?",
            (decision, actor["id"], ts, body.get("comment", ""), rid))
        add_fact(conn, rv["contract_id"],
                 "review_approved" if decision == "approved" else "review_changes_requested",
                 account_id=actor["id"], side="A", detail={"review_id": rid, "comment": body.get("comment", "")},
                 created_at=ts)
        conn.commit()
        return {"review_id": rid, "decision": decision}
    finally:
        conn.close()


def _approved_for_current(conn, c: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any] | None:
    """当前工作代次 + 当前内容哈希是否存在业务批准。"""
    h = P.doc_hash(doc)
    rows = conn.execute(
        "SELECT * FROM review_rounds WHERE contract_id=? AND decision='approved' "
        "AND work_revision=? AND work_hash=? ORDER BY decision_at DESC, rowid DESC",
        (c["id"], c["work_revision"], h)).fetchall()
    return dict(rows[0]) if rows else None


# --------------------------------------------------------------------------- #
# 发包：我方 -> 对方（整稿 / 变更包），乐观锁防两人同时出正式版本
# --------------------------------------------------------------------------- #
def issue_package(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER, ROLE_APPROVER)
    fmt = body.get("format", "full")
    if fmt not in ("full", "delta"):
        raise ApiError(422, "BAD_FORMAT", "format 必须是 full（整稿）或 delta（变更包）")
    base_revision = body.get("base_revision")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] == "terminated":
            raise ApiError(409, "CONTRACT_TERMINATED", "合同已退出，不能再发送正式稿")
        if c["status"] == "finalized":
            raise ApiError(409, "CONTRACT_FINALIZED", "合同已定稿；改动请另开协商轮次")
        if base_revision is not None and int(base_revision) != int(c["work_revision"]):
            raise ApiError(409, "WORK_REVISION_CONFLICT",
                           f"工作稿已被另一会话修改/出具（当前代次 {c['work_revision']}，"
                           f"你持有的是 {base_revision}）。请刷新页面、对照最新稿后再出具正式版本。",
                           details={"current_revision": c["work_revision"],
                                    "base_revision": base_revision})
        doc = load_working_doc(conn, cid)
        problems = P.validate_doc(doc)
        if P.has_blocking_problem(problems):
            raise ApiError(422, "INTEGRITY_BLOCKED",
                           "文书完整性校验未通过：存在悬空引用/缺失变量/金额期限无单位等问题，"
                           "请先解决引用或补全变量，本稿不能生效发送",
                           details={"problems": problems})
        approval = _approved_for_current(conn, c, doc)
        if approval is None:
            raise ApiError(403, "APPROVAL_REQUIRED",
                           "当前工作稿尚未通过业务批准人批准（或批准后内容又被修改）。"
                           "请依次完成：经办提交审核 → 法务记录风险 → 业务批准人批准。",
                           details={"work_revision": c["work_revision"], "work_hash": P.doc_hash(doc)[:12]})

        round_no = int(conn.execute(
            "SELECT COALESCE(MAX(round_no),0)+1 r FROM packages WHERE contract_id=?", (cid,)).fetchone()["r"])
        pid = new_id("pkg")
        ts = now_iso()
        note = body.get("note", "") or ""

        baseline_doc = None
        baseline_snap = None
        if fmt == "delta":
            inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
            if inbox is None or inbox["cleared"] == 1 or not inbox["current_snapshot_id"]:
                raise ApiError(409, "BASELINE_MISSING",
                               "对方收件端当前没有可对齐的基线完整稿（基线缺失或已被清除）。"
                               "变更包必须以双方已有基线为前提，请改发 full 整稿（自足 10000 字级完整稿）补全基线。",
                               details={"action": "send_full_instead"})
            baseline_snap, baseline_doc = load_snapshot_doc(conn, inbox["current_snapshot_id"])
            if baseline_snap["content_hash"] != inbox["baseline_hash"]:
                raise ApiError(409, "BASELINE_CORRUPT", "收件基线哈希不一致，请先补送整稿")
            pkg = P.build_delta_package(
                package_id=pid, contract_id=cid, round_no=round_no, sender_side="A",
                base_doc=baseline_doc, new_doc=doc, created_at=ts, note=note)
            summary = (f"变更包 R{round_no}：{pkg['op_count']} 个稳定条款/变量操作，"
                       f"携带改文 {pkg['ops_text_chars']} 字；基线 {pkg['baseline']['content_hash'][:10]}…")
        else:
            pkg = P.build_full_package(
                package_id=pid, contract_id=cid, round_no=round_no, sender_side="A",
                doc=doc, created_at=ts, note=note)
            summary = (f"整稿 R{round_no}：{pkg['clause_count']} 条、正文 "
                       f"{pkg['clause_text_chars']} 字，哈希 {pkg['document_hash'][:10]}…（自足，无需旧文件）")

        payload_json = json.dumps(pkg, ensure_ascii=False)
        phash = P.payload_hash(pkg)
        conn.execute(
            "INSERT INTO packages(id,contract_id,direction,sender_side,recipient_side,format,round_no,"
            "spec_version,payload_json,payload_hash,baseline_hash,result_hash,status,summary,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, cid, "outbound", "A", "B", fmt, round_no, P.SPEC_VERSION, payload_json, phash,
             pkg.get("baseline", {}).get("content_hash") if fmt == "delta" else pkg["document_hash"],
             pkg.get("result_hash") if fmt == "delta" else pkg["document_hash"],
             "sent", summary, ts))
        snap = _insert_snapshot(
            conn, cid, side="A", author_id=actor["id"],
            kind="outbound_delta" if fmt == "delta" else "outbound_full", doc=doc, fmt=fmt,
            package_id=pid, parent_snapshot_id=baseline_snap["id"] if baseline_snap else c["base_snapshot_id"],
            round_no=round_no, note=note)
        conn.execute("UPDATE contracts SET base_snapshot_id=?, status='negotiating', "
                     "work_revision=work_revision+1, updated_at=? WHERE id=?", (snap["id"], ts, cid))
        if c["status"] == "ready_to_finalize":
            add_fact(conn, cid, "negotiation_reopened", account_id=actor["id"], side="A",
                     detail={"reason": "new_formal_version_after_acceptance", "package_id": pid}, created_at=ts)
        add_fact(conn, cid, "package_sent", account_id=actor["id"], side="A",
                 detail={"package_id": pid, "format": fmt, "round": round_no,
                         "clause_text_chars": pkg.get("clause_text_chars"),
                         "ops_text_chars": pkg.get("ops_text_chars"),
                         "payload_chars": P.package_payload_chars(pkg),
                         "hash": (pkg.get("result_hash") or pkg["document_hash"])[:12]}, created_at=ts)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"package": _package_brief_from_id(pid), "snapshot_id": snap["id"],
            "stats": {"payload_chars": P.package_payload_chars(pkg),
                      "clause_text_chars": pkg.get("clause_text_chars"),
                      "ops_text_chars": pkg.get("ops_text_chars"), "round_no": round_no}}


def _package_brief_from_id(pid: str) -> dict[str, Any]:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        return _package_brief(conn, dict(row))
    finally:
        conn.close()


def withdraw_package(actor: dict[str, Any], cid: str, pid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER, ROLE_APPROVER)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        p = conn.execute("SELECT * FROM packages WHERE id=? AND contract_id=?", (pid, cid)).fetchone()
        if p is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", pid)
        if p["direction"] != "outbound":
            raise ApiError(400, "BAD_DIRECTION", "只能撤回我方发出的正式提案")
        if p["status"] == "withdrawn":
            return {"package_id": pid, "status": "withdrawn"}
        rd = _readiness(conn, cid)
        if rd["ready"]:
            raise ApiError(409, "BOTH_ACCEPTED", "双方已就同一确定稿接受齐备并进入待定稿，不能撤回；如需修改请另开协商")
        ts = now_iso()
        conn.execute("UPDATE packages SET status='withdrawn', withdrawn_at=?, withdrawn_by=? WHERE id=?",
                     (ts, actor["id"], pid))
        add_fact(conn, cid, "proposal_withdrawn", account_id=actor["id"], side="A",
                 detail={"package_id": pid, "round": p["round_no"],
                         "note": "已发送事实与对方已回应均保留"}, created_at=ts)
        conn.commit()
        return {"package_id": pid, "status": "withdrawn", "withdrawn_at": ts}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 对方模拟端：收件核验 / 原子应用 / 清基线 / 补全请求 / 回稿 / 拒绝
# --------------------------------------------------------------------------- #
def get_package_for_actor(actor: dict[str, Any], pid: str) -> dict[str, Any]:
    conn = connect()
    try:
        p = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", pid)
        pkg = json.loads(p["payload_json"])
        # 实时回读核验（delta 尽量解析基线快照）
        baseline_doc = None
        if pkg.get("format") == "delta":
            base_hash = pkg["baseline"]["content_hash"]
            bs = conn.execute("SELECT * FROM snapshots WHERE contract_id=? AND content_hash=? "
                              "ORDER BY seq DESC LIMIT 1", (p["contract_id"], base_hash)).fetchone()
            if bs:
                baseline_doc = json.loads(bs["doc_json"])
            else:
                inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?",
                                     (p["contract_id"],)).fetchone()
                if inbox and inbox["current_snapshot_id"]:
                    _, baseline_doc = load_snapshot_doc(conn, inbox["current_snapshot_id"])
        verification = P.readback_package(pkg, baseline_doc)
        verification.pop("doc", None)
        return {"package": _package_brief(conn, dict(p)), "payload": pkg,
                "verification": verification}
    finally:
        conn.close()


def apply_package(actor: dict[str, Any], pid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_COUNTER)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        p = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", pid)
        cid = p["contract_id"]
        c = get_contract_row(conn, cid)
        if c["status"] == "terminated":
            raise ApiError(409, "CONTRACT_TERMINATED", "合同已退出")
        if p["direction"] != "outbound":
            raise ApiError(400, "BAD_DIRECTION", "对方端只能应用发给对方的 outbound 包")
        if p["status"] == "withdrawn":
            raise ApiError(409, "PACKAGE_WITHDRAWN", "该正式提案已被我方撤回，不能应用或接受；历史事实保留")
        if p["status"] == "applied":
            snap = conn.execute("SELECT * FROM snapshots WHERE id=?", (p["applied_snapshot_id"],)).fetchone()
            conn.commit()
            return {"ok": True, "idempotent": True, "snapshot_id": snap["id"] if snap else None,
                    "status": "applied"}
        pkg = json.loads(p["payload_json"])
        inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
        prev_doc = None
        baseline_doc = None
        if pkg["format"] == "delta":
            if inbox is None or inbox["cleared"] == 1 or not inbox["current_snapshot_id"]:
                raise ApiError(409, "BASELINE_MISSING",
                               "本地基线已被清除/缺失：变更包无法套用。请先请求我方补送 10000 字级完整整稿，"
                               "不能凭摘要自称已知全文。",
                               details={"code": "E_BASELINE_MISSING"})
            prev_snap, prev_doc = load_snapshot_doc(conn, inbox["current_snapshot_id"])
            baseline_doc = prev_doc
        else:
            if inbox and inbox["current_snapshot_id"]:
                _, prev_doc = load_snapshot_doc(conn, inbox["current_snapshot_id"])
        rb = P.readback_package(pkg, baseline_doc)
        if not rb["ok"]:
            ts = now_iso()
            conn.execute("UPDATE packages SET status='apply_failed', apply_problems_json=? WHERE id=?",
                         (json.dumps(rb["problems"], ensure_ascii=False), pid))
            add_fact(conn, cid, "package_apply_failed", account_id=actor["id"], side="B",
                     detail={"package_id": pid, "problems": [x.get("code") for x in rb["problems"]]},
                     created_at=ts)
            conn.commit()
            raise ApiError(422, "ATOMIC_APPLY_FAILED",
                           "回包存在多个操作时未全部合法：已保留原基线稿，未应用任何半份操作",
                           details={"problems": rb["problems"]})
        new_doc = rb["doc"]
        ts = now_iso()
        snap = _insert_snapshot(
            conn, cid, side="B", author_id=actor["id"],
            kind="received_delta" if pkg["format"] == "delta" else "received_full",
            doc=new_doc, fmt=pkg["format"], package_id=pid,
            parent_snapshot_id=(inbox["current_snapshot_id"] if inbox and pkg["format"] == "delta" else None),
            round_no=p["round_no"], note="对方收件端核验应用")
        conn.execute(
            "INSERT INTO inbox_state(contract_id,recipient_side,current_snapshot_id,baseline_hash,cleared,updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(contract_id) DO UPDATE SET "
            "current_snapshot_id=excluded.current_snapshot_id, baseline_hash=excluded.baseline_hash, "
            "cleared=0, updated_at=excluded.updated_at",
            (cid, "B", snap["id"], rb["reconstructed_hash"], 0, ts))
        conn.execute("UPDATE packages SET status='applied', applied_snapshot_id=?, applied_at=?, "
                     "apply_problems_json=NULL WHERE id=?", (snap["id"], ts, pid))
        diff = P.diff_docs(prev_doc, new_doc) if prev_doc else None
        add_fact(conn, cid, "package_applied", account_id=actor["id"], side="B",
                 detail={"package_id": pid, "format": pkg["format"], "snapshot_id": snap["id"],
                         "hash": rb["reconstructed_hash"][:12],
                         "added": (diff or {}).get("summary", {}).get("added"),
                         "modified": (diff or {}).get("summary", {}).get("modified"),
                         "deleted": (diff or {}).get("summary", {}).get("deleted")}, created_at=ts)
        conn.commit()
        return {"ok": True, "snapshot_id": snap["id"], "hash": rb["reconstructed_hash"],
                "verification": {"hash_match": True, "problems": []}, "diff": diff}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def clear_counter_baseline(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_COUNTER)
    conn = connect()
    try:
        ts = now_iso()
        conn.execute(
            "INSERT INTO inbox_state(contract_id,recipient_side,current_snapshot_id,baseline_hash,cleared,updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(contract_id) DO UPDATE SET current_snapshot_id=NULL, "
            "baseline_hash=NULL, cleared=1, updated_at=excluded.updated_at",
            (cid, "B", None, None, 1, ts))
        add_fact(conn, cid, "baseline_cleared", account_id=actor["id"], side="B",
                 detail={"action": "simulate_counterparty_clears_local_baseline"}, created_at=ts)
        conn.commit()
        return {"cleared": True}
    finally:
        conn.close()


def request_supplement(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_COUNTER)
    conn = connect()
    try:
        add_fact(conn, cid, "baseline_supplement_request", account_id=actor["id"], side="B",
                 detail={"request": "基线缺失，请补送自足完整整稿（不得仅凭摘要）"})
        conn.commit()
        return {"requested": True}
    finally:
        conn.close()


def create_counter_reply(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_COUNTER)
    fmt = body.get("format", "delta")
    if fmt not in ("full", "delta"):
        raise ApiError(422, "BAD_FORMAT", "回稿格式必须是 full 或 delta")
    ops = body.get("ops") or []
    if not isinstance(ops, list) or not ops:
        raise ApiError(422, "VALIDATION", "回稿必须包含至少一个稳定条款/变量操作 ops")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] in ("terminated", "finalized"):
            raise ApiError(409, "CONTRACT_NOT_NEGOTIABLE", f"合同状态 {c['status']} 不能回稿")
        inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
        if inbox is None or not inbox["current_snapshot_id"]:
            raise ApiError(409, "BASELINE_MISSING",
                           "对方端还没有可作为回稿基线的已应用完整稿，请先收稿并核验应用整稿/变更包")
        base_snap, base_doc = load_snapshot_doc(conn, inbox["current_snapshot_id"])
        pseudo = {"format": "delta", "baseline": {"content_hash": P.doc_hash(base_doc)}, "ops": ops}
        applied = P.apply_delta(pseudo, base_doc)
        if not applied["ok"]:
            ts = now_iso()
            add_fact(conn, cid, "counter_reply_rejected_atomic", account_id=actor["id"], side="B",
                     detail={"problems": [x.get("code") for x in applied["problems"]]}, created_at=ts)
            conn.commit()
            raise ApiError(422, "ATOMIC_APPLY_FAILED",
                           "对方回包的多个操作未全部合法：原稿保留，未形成任何半份组合",
                           details={"problems": applied["problems"]})
        candidate = applied["doc"]
        round_no = int(conn.execute(
            "SELECT COALESCE(MAX(round_no),0)+1 r FROM packages WHERE contract_id=?", (cid,)).fetchone()["r"])
        pid = new_id("pkg")
        ts = now_iso()
        note = body.get("note", "") or ""
        if fmt == "delta":
            pkg = P.build_delta_package(
                package_id=pid, contract_id=cid, round_no=round_no, sender_side="B",
                base_doc=base_doc, new_doc=candidate, created_at=ts, ops=ops, note=note)
            summary = (f"对方变更回稿 R{round_no}：{pkg['op_count']} 个操作，携带改文 "
                       f"{pkg['ops_text_chars']} 字；基线 {pkg['baseline']['content_hash'][:10]}…")
        else:
            pkg = P.build_full_package(
                package_id=pid, contract_id=cid, round_no=round_no, sender_side="B",
                doc=candidate, created_at=ts, note=note)
            summary = (f"对方整稿回稿 R{round_no}：{pkg['clause_count']} 条、正文 "
                       f"{pkg['clause_text_chars']} 字（自足完整稿）")
        conn.execute(
            "INSERT INTO packages(id,contract_id,direction,sender_side,recipient_side,format,round_no,"
            "spec_version,payload_json,payload_hash,baseline_hash,result_hash,status,summary,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, cid, "inbound", "B", "A", fmt, round_no, P.SPEC_VERSION,
             json.dumps(pkg, ensure_ascii=False), P.payload_hash(pkg),
             pkg.get("baseline", {}).get("content_hash") if fmt == "delta" else pkg["document_hash"],
             pkg.get("result_hash") if fmt == "delta" else pkg["document_hash"],
             "sent", summary, ts))
        snap = _insert_snapshot(
            conn, cid, side="B", author_id=actor["id"],
            kind="inbound_reply_delta" if fmt == "delta" else "inbound_reply_full",
            doc=candidate, fmt=fmt, package_id=pid, parent_snapshot_id=base_snap["id"],
            round_no=round_no, note=note)
        conn.execute("UPDATE inbox_state SET current_snapshot_id=?, baseline_hash=?, cleared=0, updated_at=? "
                     "WHERE contract_id=?", (snap["id"], P.doc_hash(candidate), ts, cid))
        reopened = c["status"] == "ready_to_finalize"
        conn.execute("UPDATE contracts SET status='negotiating', updated_at=? WHERE id=?", (ts, cid))
        add_fact(conn, cid, "counter_reply_sent", account_id=actor["id"], side="B",
                 detail={"package_id": pid, "format": fmt, "round": round_no,
                         "snapshot_id": snap["id"], "hash": P.doc_hash(candidate)[:12],
                         "op_count": len(ops)}, created_at=ts)
        if reopened:
            add_fact(conn, cid, "negotiation_reopened", account_id=actor["id"], side="B",
                     detail={"reason": "counterparty_changed_after_both_acceptance", "package_id": pid},
                     created_at=ts)
        conn.commit()
        diff = P.diff_docs(base_doc, candidate)
        return {"package_id": pid, "snapshot_id": snap["id"], "round_no": round_no,
                "diff": diff, "summary": summary}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def create_full_reply_document(actor: dict[str, Any], cid: str, doc: dict[str, Any],
                               note: str = "", ancestor_snapshot_id: str | None = None) -> dict[str, Any]:
    """对方基于其持有的某份旧整稿，直接回传一份自足 full 回稿（用于“插条后旧位置回稿”）。

    与 create_counter_reply 的区别：回稿文档由调用方按旧文件整体给出（可能早于我方插条轮次），
    服务端仍做完整性校验、落包、冻结 B 侧快照；合并阶段按稳定 id + 共同祖先处理。
    """
    require_roles(actor, ROLE_COUNTER)
    problems = P.validate_doc(doc)
    if P.has_blocking_problem(problems):
        raise ApiError(422, "INTEGRITY_BLOCKED", "对方整稿回稿存在悬空引用等完整性问题",
                       details={"problems": problems})
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] in ("terminated", "finalized"):
            raise ApiError(409, "CONTRACT_NOT_NEGOTIABLE", f"合同状态 {c['status']} 不能回稿")
        round_no = int(conn.execute(
            "SELECT COALESCE(MAX(round_no),0)+1 r FROM packages WHERE contract_id=?", (cid,)).fetchone()["r"])
        pid = new_id("pkg")
        ts = now_iso()
        pkg = P.build_full_package(package_id=pid, contract_id=cid, round_no=round_no,
                                   sender_side="B", doc=doc, created_at=ts, note=note)
        conn.execute(
            "INSERT INTO packages(id,contract_id,direction,sender_side,recipient_side,format,round_no,"
            "spec_version,payload_json,payload_hash,baseline_hash,result_hash,status,summary,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, cid, "inbound", "B", "A", "full", round_no, P.SPEC_VERSION,
             json.dumps(pkg, ensure_ascii=False), P.payload_hash(pkg), pkg["document_hash"],
             pkg["document_hash"], "sent",
             f"对方旧稿整稿回件 R{round_no}：{pkg['clause_count']} 条、正文 {pkg['clause_text_chars']} 字（自足）", ts))
        snap = _insert_snapshot(conn, cid, side="B", author_id=actor["id"],
                                kind="inbound_reply_full_oldbase", doc=doc, fmt="full",
                                package_id=pid, parent_snapshot_id=ancestor_snapshot_id,
                                round_no=round_no, note=note or "基于插条前旧整稿的回件")
        conn.execute(
            "INSERT INTO inbox_state(contract_id,recipient_side,current_snapshot_id,baseline_hash,cleared,updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(contract_id) DO UPDATE SET "
            "current_snapshot_id=excluded.current_snapshot_id, baseline_hash=excluded.baseline_hash, "
            "cleared=0, updated_at=excluded.updated_at",
            (cid, "B", snap["id"], P.doc_hash(doc), 0, ts))
        conn.execute("UPDATE contracts SET status='negotiating', updated_at=? WHERE id=?", (ts, cid))
        add_fact(conn, cid, "counter_reply_sent", account_id=actor["id"], side="B",
                 detail={"package_id": pid, "format": "full_oldbase", "round": round_no,
                         "snapshot_id": snap["id"], "hash": P.doc_hash(doc)[:12]}, created_at=ts)
        conn.commit()
        return {"package_id": pid, "snapshot_id": snap["id"], "round_no": round_no}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def compare_versions(actor: dict[str, Any], cid: str, left_snapshot_id: str,
                      right_snapshot_id: str) -> dict[str, Any]:
    """任意两个确定稿快照的条款级差异 + 受影响引用分析（回稿对照页使用）。"""
    conn = connect()
    try:
        ls, ld = load_snapshot_doc(conn, left_snapshot_id)
        rs, rd = load_snapshot_doc(conn, right_snapshot_id)
        if ls["contract_id"] != cid or rs["contract_id"] != cid:
            raise ApiError(400, "SNAPSHOT_CONTRACT_MISMATCH", "对照快照不属于该合同")
        report = P.diff_docs(ld, rd)
        report["left"] = {"snapshot_id": ls["id"], "seq": ls["seq"], "side": ls["side"],
                          "kind": ls["kind"], "hash": ls["content_hash"],
                          "created_at": ls["created_at"], "package_id": ls["package_id"],
                          "rendered": P.render_doc(ld)}
        report["right"] = {"snapshot_id": rs["id"], "seq": rs["seq"], "side": rs["side"],
                            "kind": rs["kind"], "hash": rs["content_hash"],
                            "created_at": rs["created_at"], "package_id": rs["package_id"],
                            "rendered": P.render_doc(rd)}
        return report
    finally:
        conn.close()


def reject_package(actor: dict[str, Any], pid: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = connect()
    try:
        p = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", pid)
        p = dict(p)
        is_counter_action = actor["role"] == ROLE_COUNTER and p["direction"] == "outbound"
        is_internal_action = actor["role"] in INTERNAL_ROLES and p["direction"] == "inbound"
        if not (is_counter_action or is_internal_action):
            raise ApiError(403, "FORBIDDEN", "你不能拒绝该方向的文书包")
        reason = (body.get("reason") or "").strip() or "（未填写理由）"
        ts = now_iso()
        conn.execute("UPDATE packages SET status='rejected' WHERE id=?", (pid,))
        rid = new_id("rej")
        conn.execute(
            "INSERT INTO rejections(id,contract_id,side,account_id,snapshot_id,package_id,reason,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (rid, p["contract_id"], actor["side"] if "side" in actor else SIDE_BY_ROLE[actor["role"]],
             actor["id"], p.get("applied_snapshot_id"), pid, reason, ts))
        conn.execute("UPDATE contracts SET status='negotiating', updated_at=? WHERE id=?",
                     (ts, p["contract_id"]))
        add_fact(conn, p["contract_id"], "package_rejected", account_id=actor["id"],
                 side=SIDE_BY_ROLE[actor["role"]],
                 detail={"package_id": pid, "reason": reason[:200]}, created_at=ts)
        conn.commit()
        return {"package_id": pid, "status": "rejected", "rejection_id": rid}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 我方采纳对方回稿（整份替换 或 稳定身份三方合并）
# --------------------------------------------------------------------------- #
def adopt_reply(actor: dict[str, Any], pid: str, body: dict[str, Any]) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER)
    mode = body.get("mode", "replace")
    if mode not in ("replace", "merge_stable"):
        raise ApiError(422, "BAD_MODE", "adopt mode 必须是 replace 或 merge_stable")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        p = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        if p is None or p["direction"] != "inbound":
            raise ApiError(404, "PACKAGE_NOT_FOUND", "未找到对应的对方回稿包")
        cid = p["contract_id"]
        c = get_contract_row(conn, cid)
        if c["status"] in ("terminated", "finalized"):
            raise ApiError(409, "CONTRACT_NOT_EDITABLE", f"合同状态 {c['status']}")
        reply_snap = conn.execute("SELECT * FROM snapshots WHERE package_id=? ORDER BY seq DESC LIMIT 1",
                                  (pid,)).fetchone()
        if reply_snap is None:
            raise ApiError(409, "REPLY_SNAPSHOT_MISSING", "回稿没有可还原的完整确定稿")
        incoming = json.loads(reply_snap["doc_json"])
        current = load_working_doc(conn, cid)
        merge_info = None
        if mode == "merge_stable":
            if not reply_snap["parent_snapshot_id"]:
                raise ApiError(409, "ANCESTOR_MISSING",
                               "该回稿缺少共同基线快照，无法三方合并；请改用整份替换或要求对方基于最新稿回稿")
            _, ancestor = load_snapshot_doc(conn, reply_snap["parent_snapshot_id"])
            merged = P.merge_by_stable_id(ancestor, current, incoming)
            if merged["conflicts"]:
                raise ApiError(422, "MERGE_CONFLICT",
                               "稳定条款合并存在双方同改冲突，不能自动采纳，请在对照页人工裁决",
                               details={"conflicts": merged["conflicts"]})
            target_doc = merged["doc"]
            merge_info = {k: merged[k] for k in ("applied_incoming", "kept_current", "conflicts")}
        else:
            target_doc = incoming
        # 重写工作稿
        conn.execute("DELETE FROM clauses WHERE contract_id=?", (cid,))
        conn.execute("DELETE FROM variables WHERE contract_id=?", (cid,))
        _persist_doc_as_working(conn, cid, target_doc)
        ts = now_iso()
        conn.execute("UPDATE contracts SET base_snapshot_id=?, work_revision=work_revision+1, "
                     "status='negotiating', updated_at=? WHERE id=?", (reply_snap["id"], ts, cid))
        add_fact(conn, cid, "reply_adopted", account_id=actor["id"], side="A",
                 detail={"package_id": pid, "mode": mode, "snapshot_id": reply_snap["id"],
                         "merge": merge_info or {}}, created_at=ts)
        conn.commit()
        return {"adopted": True, "mode": mode, "contract_id": cid,
                "base_snapshot_id": reply_snap["id"], "merge": merge_info}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 接受（绑定完整可读快照）/ 双方齐备 -> 待定稿 / 定稿 / 退出
# --------------------------------------------------------------------------- #
def _resolve_accept_snapshot(conn, actor: dict[str, Any], cid: str, snapshot_id: str | None) -> dict[str, Any]:
    side = SIDE_BY_ROLE[actor["role"]]
    if snapshot_id:
        snap, doc = load_snapshot_doc(conn, snapshot_id)
        if snap["contract_id"] != cid:
            raise ApiError(400, "SNAPSHOT_CONTRACT_MISMATCH", "快照不属于该合同")
        if snap["side"] != side:
            raise ApiError(403, "SNAPSHOT_SIDE_MISMATCH",
                           f"{side} 方只能接受本方持有的完整确定稿快照（接受必须绑定可完整读取的合同）")
        return snap
    if side == "B":
        inbox = conn.execute("SELECT * FROM inbox_state WHERE contract_id=?", (cid,)).fetchone()
        if inbox is None or not inbox["current_snapshot_id"]:
            raise ApiError(409, "NO_READABLE_DRAFT", "对方端尚无已应用的完整稿，不能接受")
        snap, _ = load_snapshot_doc(conn, inbox["current_snapshot_id"])
        return snap
    row = conn.execute("SELECT * FROM snapshots WHERE contract_id=? AND side='A' ORDER BY seq DESC LIMIT 1",
                       (cid,)).fetchone()
    if row is None:
        raise ApiError(409, "NO_READABLE_DRAFT", "我方尚无正式发出的完整稿，不能接受")
    return dict(row)


def accept_draft(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    if actor["role"] == ROLE_COUNTER:
        pass
    elif actor["role"] in (ROLE_OFFICER, ROLE_APPROVER):
        pass
    else:
        raise ApiError(403, "FORBIDDEN_ROLE", "法务不代表任何一方作出全约接受；接受由经办或业务批准人作出")
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] == "terminated":
            raise ApiError(409, "CONTRACT_TERMINATED", "合同已退出，不能接受")
        if c["status"] == "finalized":
            final = conn.execute("SELECT * FROM final_contracts WHERE contract_id=?", (cid,)).fetchone()
            if final:
                conn.commit()
                return {"already_finalized": True, "final": dict(final)}
        snap = _resolve_accept_snapshot(conn, actor, cid, body.get("snapshot_id"))
        doc = json.loads(snap["doc_json"])
        if P.doc_hash(doc) != snap["content_hash"]:
            raise ApiError(409, "SNAPSHOT_TAMPERED", "接受的确定稿哈希核验失败")
        problems = P.validate_doc(doc)
        if P.has_blocking_problem(problems):
            raise ApiError(422, "DRAFT_NOT_ACCEPTABLE", "拟接受的稿件完整性校验未通过",
                           details={"problems": problems})
        side = SIDE_BY_ROLE[actor["role"]]
        existing = conn.execute(
            "SELECT * FROM acceptances WHERE contract_id=? AND side=? AND content_hash=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (cid, side, snap["content_hash"])).fetchone()
        if existing:
            conn.commit()
            return {"acceptance": dict(existing), "idempotent": True,
                    "readiness": _readiness(conn, cid)}
        aid = new_id("acc")
        ts = now_iso()
        conn.execute(
            "INSERT INTO acceptances(id,contract_id,side,account_id,snapshot_id,package_id,content_hash,"
            "round_no,comment,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (aid, cid, side, actor["id"], snap["id"], snap["package_id"], snap["content_hash"],
             snap["round_no"], body.get("comment", ""), ts))
        # 旧哈希的接受标记为被取代，但事实行保留
        conn.execute("UPDATE acceptances SET superseded=1 WHERE contract_id=? AND content_hash!=?",
                     (cid, snap["content_hash"]))
        add_fact(conn, cid, "acceptance_recorded", account_id=actor["id"], side=side,
                 detail={"acceptance_id": aid, "snapshot_id": snap["id"],
                         "content_hash": snap["content_hash"][:12], "round": snap["round_no"],
                         "binding": "full_readable_snapshot", "comment": body.get("comment", "")[:100]},
                 created_at=ts)
        rd = _readiness(conn, cid)
        if rd["ready"] and c["status"] != "ready_to_finalize":
            conn.execute("UPDATE contracts SET status='ready_to_finalize', updated_at=? WHERE id=?", (ts, cid))
            add_fact(conn, cid, "both_accepted", account_id=actor["id"], side=side,
                     detail={"hash": rd["hash"][:12], "a_acceptance": rd["a"]["id"],
                             "b_acceptance": rd["b"]["id"],
                             "note": "双方接受均绑定同一哈希的完整可读稿，进入待定稿"}, created_at=ts)
        elif not rd["ready"] and c["status"] == "ready_to_finalize":
            conn.execute("UPDATE contracts SET status='negotiating', updated_at=? WHERE id=?", (ts, cid))
        conn.commit()
        return {"acceptance": {"id": aid, "side": side, "snapshot_id": snap["id"],
                               "content_hash": snap["content_hash"], "created_at": ts},
                "readiness": rd}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def finalize_contract(actor: dict[str, Any], cid: str) -> dict[str, Any]:
    require_roles(actor, ROLE_OFFICER, ROLE_APPROVER)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        existing = conn.execute("SELECT * FROM final_contracts WHERE contract_id=?", (cid,)).fetchone()
        if existing:
            conn.commit()
            return {"final": dict(existing), "idempotent": True}
        rd = _readiness(conn, cid)
        if not rd["ready"]:
            raise ApiError(409, "NOT_READY", "双方尚未就同一完整稿齐备接受，不能定稿", details=rd)
        snap = conn.execute("SELECT * FROM snapshots WHERE id=?", (rd["latest_snapshot_id"],)).fetchone()
        ts = now_iso()
        fid = new_id("final")
        conn.execute(
            "INSERT INTO final_contracts(id,contract_id,content_hash,doc_json,a_acceptance_id,"
            "b_acceptance_id,finalized_by,finalized_at) VALUES (?,?,?,?,?,?,?,?)",
            (fid, cid, rd["hash"], snap["doc_json"], rd["a"]["id"], rd["b"]["id"], actor["id"], ts))
        conn.execute("UPDATE contracts SET status='finalized', updated_at=? WHERE id=?", (ts, cid))
        add_fact(conn, cid, "contract_finalized", account_id=actor["id"], side="A",
                 detail={"final_id": fid, "hash": rd["hash"][:12],
                         "a_acceptance": rd["a"]["id"], "b_acceptance": rd["b"]["id"],
                         "note": "本地确认定稿，未调用任何电子签服务"}, created_at=ts)
        conn.commit()
        row = conn.execute("SELECT * FROM final_contracts WHERE id=?", (fid,)).fetchone()
        return {"final": dict(row)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def exit_contract(actor: dict[str, Any], cid: str, body: dict[str, Any]) -> dict[str, Any]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        c = get_contract_row(conn, cid)
        if c["status"] == "terminated":
            conn.commit()
            return {"contract_id": cid, "status": "terminated"}
        reason = (body.get("reason") or "一方退出本次协商").strip()
        ts = now_iso()
        conn.execute("UPDATE contracts SET status='terminated', exited_by=?, exit_reason=?, exited_at=?, "
                     "updated_at=? WHERE id=?", (actor["id"], reason, ts, ts, cid))
        add_fact(conn, cid, "contract_exited", account_id=actor["id"], side=SIDE_BY_ROLE[actor["role"]],
                 detail={"reason": reason}, created_at=ts)
        conn.commit()
        return {"contract_id": cid, "status": "terminated", "reason": reason, "exited_at": ts}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_acceptances(actor: dict[str, Any], cid: str) -> list[dict[str, Any]]:
    """全部接受记录（含被后续改稿取代的历史接受），每条都可凭 snapshot_id 还原完整稿。"""
    conn = connect()
    try:
        get_contract_row(conn, cid)
        names = account_name_map(conn)
        out = []
        for r in conn.execute(
                "SELECT * FROM acceptances WHERE contract_id=? ORDER BY created_at, rowid", (cid,)).fetchall():
            d = dict(r)
            d["account_name"] = names.get(d["account_id"], d["account_id"])
            out.append(d)
        return out
    finally:
        conn.close()


def download_package(actor: dict[str, Any], pid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """下载/查看原始包：记录事实，但绝不产生接受。"""
    conn = connect()
    try:
        p = conn.execute("SELECT * FROM packages WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", pid)
        pkg = json.loads(p["payload_json"])
        add_fact(conn, p["contract_id"], "package_downloaded", account_id=actor["id"],
                 side=SIDE_BY_ROLE[actor["role"]], detail={"package_id": pid, "format": pkg.get("format")})
        conn.commit()
        return dict(p), pkg
    finally:
        conn.close()
