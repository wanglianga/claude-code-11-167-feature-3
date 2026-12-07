"""SQLite 数据层：连接、schema、幂等种子。

所有协商事实（起草、内部备注、审核、批准、发包、收件、应用、回稿、接受、拒绝、
撤回、退出、定稿）均落库为只追加/可追溯记录；SQLite 文件即本题要求的事实存储。
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "platform.db"
DB_PATH = Path(os.environ.get("PLATFORM_DB", str(DEFAULT_DB_PATH)))

ROLE_OFFICER = "officer"        # 采购经办（我方起草）
ROLE_LEGAL = "legal"            # 法务（内部风险/意见私域）
ROLE_APPROVER = "approver"      # 业务批准人（批准后才能正式回稿）
ROLE_COUNTER = "counterparty"   # 对方模拟账号（本地收件模拟端）
ROLE_SIGNER = "signer"          # 授权签署人（只能按主体管理员核准的授权签署）
ROLE_ENTITY_ADMIN = "entity_admin"  # 主体管理员（核准主体、授权签署人、可签金额事项、起止日、必签人）

# 协商/工作区内部角色（可编辑工作稿、读取私域）；签署角色通过独立的签署办理接口访问。
INTERNAL_ROLES = {ROLE_OFFICER, ROLE_LEGAL, ROLE_APPROVER, ROLE_ENTITY_ADMIN}
SIDE_BY_ROLE = {
    ROLE_OFFICER: "A",
    ROLE_LEGAL: "A",
    ROLE_APPROVER: "A",
    ROLE_COUNTER: "B",
}

ACCOUNTS_SEED = [
    {
        "id": "acc_officer", "username": "officer", "password": "demo1234",
        "display_name": "王立业", "role": ROLE_OFFICER,
        "org": "华晟建设发展有限公司 · 采购部（采购经办）",
    },
    {
        "id": "acc_legal", "username": "legal", "password": "demo1234",
        "display_name": "李慎言", "role": ROLE_LEGAL,
        "org": "华晟建设发展有限公司 · 法务部（法务）",
    },
    {
        "id": "acc_approver", "username": "approver", "password": "demo1234",
        "display_name": "赵宏图", "role": ROLE_APPROVER,
        "org": "华晟建设发展有限公司 · 工程管理中心（业务批准人）",
    },
    {
        "id": "acc_counter", "username": "counterparty", "password": "demo1234",
        "display_name": "陈慕白", "role": ROLE_COUNTER,
        "org": "宏基建设集团有限公司（对方 · 本地模拟收件端）",
    },
    # ---- 合同签署办理：授权签署人 / 主体管理员（均为本地模拟账号） ----
    {
        "id": "acc_signer_a", "username": "signer_a", "password": "demo1234",
        "display_name": "林墨", "role": ROLE_SIGNER, "entity_side": "A",
        "org": "华晟建设发展有限公司（授权签署人 A · 模拟签署端）",
    },
    {
        "id": "acc_signer_b", "username": "signer_b", "password": "demo1234",
        "display_name": "周衡", "role": ROLE_SIGNER, "entity_side": "B",
        "org": "宏基建设集团有限公司（授权签署人 B · 模拟签署端）",
    },
    {
        "id": "acc_signer_c", "username": "signer_c", "password": "demo1234",
        "display_name": "沈律", "role": ROLE_SIGNER, "entity_side": "B",
        "org": "宏基建设集团有限公司（授权签署人 C · 模拟签署端）",
    },
    {
        "id": "acc_proxy", "username": "proxy", "password": "demo1234",
        "display_name": "许代", "role": ROLE_SIGNER, "entity_side": "A",
        "org": "华晟建设发展有限公司（签署代理 · 仅授权较低金额合同 · 模拟签署端）",
    },
    {
        "id": "acc_admin_a", "username": "admin_a", "password": "demo1234",
        "display_name": "郑衡", "role": ROLE_ENTITY_ADMIN, "entity_side": "A",
        "org": "华晟建设发展有限公司（主体管理员）",
    },
    {
        "id": "acc_admin_b", "username": "admin_b", "password": "demo1234",
        "display_name": "高远", "role": ROLE_ENTITY_ADMIN, "entity_side": "B",
        "org": "宏基建设集团有限公司（主体管理员）",
    },
]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL,
  org TEXT NOT NULL,
  entity_side TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contracts (
  id TEXT PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  party_a TEXT NOT NULL,
  party_b TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'drafting',
  owner_id TEXT NOT NULL,
  base_snapshot_id TEXT,
  work_revision INTEGER NOT NULL DEFAULT 1,
  demo_tag TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  exited_by TEXT,
  exit_reason TEXT,
  exited_at TEXT
);
CREATE TABLE IF NOT EXISTS clauses (
  id TEXT NOT NULL,
  contract_id TEXT NOT NULL,
  position INTEGER NOT NULL,
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (contract_id, id)
);
CREATE INDEX IF NOT EXISTS idx_clauses_contract ON clauses(contract_id, position);
CREATE TABLE IF NOT EXISTS variables (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  key TEXT NOT NULL,
  label TEXT NOT NULL,
  kind TEXT NOT NULL,
  value TEXT NOT NULL DEFAULT '',
  unit TEXT NOT NULL DEFAULT '',
  source_clause_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (contract_id, key)
);
CREATE TABLE IF NOT EXISTS legal_notes (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  clause_id TEXT,
  author_id TEXT NOT NULL,
  risk_level TEXT NOT NULL,
  category TEXT NOT NULL,
  content TEXT NOT NULL,
  suggestion TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_rounds (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  submitted_by TEXT NOT NULL,
  submitted_at TEXT NOT NULL,
  work_revision INTEGER NOT NULL,
  work_hash TEXT NOT NULL,
  legal_status TEXT NOT NULL DEFAULT 'pending',
  legal_by TEXT, legal_at TEXT, legal_comment TEXT DEFAULT '',
  decision TEXT NOT NULL DEFAULT 'pending',
  decision_by TEXT, decision_at TEXT, decision_comment TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS snapshots (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  side TEXT NOT NULL,
  author_id TEXT,
  kind TEXT NOT NULL,
  format TEXT,
  doc_json TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  package_id TEXT,
  parent_snapshot_id TEXT,
  round_no INTEGER NOT NULL DEFAULT 0,
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (contract_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_contract ON snapshots(contract_id, seq);
CREATE TABLE IF NOT EXISTS packages (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  direction TEXT NOT NULL,
  sender_side TEXT NOT NULL,
  recipient_side TEXT NOT NULL,
  format TEXT NOT NULL,
  round_no INTEGER NOT NULL,
  spec_version TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  baseline_hash TEXT,
  result_hash TEXT,
  status TEXT NOT NULL DEFAULT 'sent',
  summary TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  applied_snapshot_id TEXT,
  apply_problems_json TEXT,
  applied_at TEXT,
  withdrawn_at TEXT,
  withdrawn_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_packages_contract ON packages(contract_id, created_at);
CREATE TABLE IF NOT EXISTS acceptances (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  side TEXT NOT NULL,
  account_id TEXT NOT NULL,
  snapshot_id TEXT NOT NULL,
  package_id TEXT,
  content_hash TEXT NOT NULL,
  round_no INTEGER,
  comment TEXT NOT NULL DEFAULT '',
  superseded INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rejections (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  side TEXT NOT NULL,
  account_id TEXT NOT NULL,
  snapshot_id TEXT,
  package_id TEXT,
  reason TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  kind TEXT NOT NULL,
  account_id TEXT,
  side TEXT,
  detail_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox_state (
  contract_id TEXT PRIMARY KEY,
  recipient_side TEXT NOT NULL DEFAULT 'B',
  current_snapshot_id TEXT,
  baseline_hash TEXT,
  cleared INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS final_contracts (
  id TEXT PRIMARY KEY,
  contract_id TEXT UNIQUE NOT NULL,
  content_hash TEXT NOT NULL,
  doc_json TEXT NOT NULL,
  a_acceptance_id TEXT NOT NULL,
  b_acceptance_id TEXT NOT NULL,
  finalized_by TEXT NOT NULL,
  finalized_at TEXT NOT NULL
);

-- ======================================================================== #
-- 合同签署办理（本地模拟签署端；不接真实证书、不代用户操作真实签名）
-- ======================================================================== #
-- 主体管理员核准的授权：授权签署人、可签金额上限/事项、授权起止日（日历日 ISO）。
CREATE TABLE IF NOT EXISTS signing_authorizations (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL,             -- A / B（本合同抽象双方，绑定参与主体）
  party_name TEXT NOT NULL,
  signer_account_id TEXT NOT NULL,     -- 被核准可签名的人（必为本地模拟账号）
  scope_kinds_json TEXT NOT NULL,      -- 可签事项类型，如 ["contract","amendment"]
  amount_limit REAL,                   -- 可签金额上限（null=不限）；以合同变量金额从高对齐
  amount_currency TEXT NOT NULL DEFAULT '元',
  valid_from TEXT NOT NULL,            -- 授权起（含）日历日 YYYY-MM-DD
  valid_to TEXT NOT NULL,              -- 授权止（含）日历日 YYYY-MM-DD
  granted_by TEXT NOT NULL,            -- 作出核准的主体管理员账号
  status TEXT NOT NULL DEFAULT 'active',   -- active / revoked
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
-- 必签人序列：某一签署流程要求的全部签署人（按先后"签署顺序"排序；独立副本模式下按并行组）。
CREATE TABLE IF NOT EXISTS signing_required (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  entity_id TEXT NOT NULL,             -- A / B
  signer_account_id TEXT NOT NULL,
  display_name TEXT NOT NULL,
  sign_order INTEGER NOT NULL,         -- 同文签署：追加顺序 1..N；独立副本：并行序号（仍记录）
  authorization_id TEXT NOT NULL,      -- 本签署人依凭的授权快照
  available_day INTEGER NOT NULL DEFAULT 0,  -- 本签署人的"最早可签推进日"（由主体规则/演示场景核准）
  created_at TEXT NOT NULL
);
-- 签署流程（每次"正式发起"都新开一个流程；改一字/一附件即另建文本重开新流程）
CREATE TABLE IF NOT EXISTS signing_processes (
  id TEXT PRIMARY KEY,
  contract_id TEXT NOT NULL,
  code TEXT NOT NULL,                  -- 流程编号（同合同号不证明同文，流程独立编号）
  org_mode TEXT NOT NULL,              -- joint（同一追加签署本） / separate（独立同文副本）
  scope_kind TEXT NOT NULL DEFAULT 'contract',  -- 本次签署事项类型（用于授权范围校验）
  frozen_doc_json TEXT NOT NULL,       -- 冻结的完整正文（组成：条款/变量/标题/双方）
  frozen_hash TEXT NOT NULL,           -- 冻结内容摘要（规范化 JSON 的 sha256）
  frozen_text TEXT NOT NULL,           -- 冻结可读全文（逐人展示用）
  frozen_clause_text_chars INTEGER NOT NULL DEFAULT 0,
  attachment_manifest_json TEXT NOT NULL DEFAULT '[]',  -- 组成附件清单（名称+sha256）
  status TEXT NOT NULL DEFAULT 'draft',   -- draft / open / completed / cancelled / blocked / reopened
  current_day INTEGER NOT NULL DEFAULT 0, -- 推进日历（本流程内模拟日；由管理员推进，签署动作按此日发生）
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  opened_at TEXT,
  completed_at TEXT,
  cancelled_at TEXT,
  cancelled_by TEXT,
  cancel_reason TEXT NOT NULL DEFAULT '',
  block_reason TEXT NOT NULL DEFAULT '',   -- 签署后权限不足 -> 交主体核查、停归档
  completion_id TEXT,
  supersedes_process_id TEXT,          -- 本流程取代（替换）的旧流程（改字重签）
  source_snapshot_id TEXT              -- 冻结正文来源：双方接受的确定稿快照
);
-- 冻结时的逐人必签要求快照（流程内固定；事后被撤权/被换人不改历史）
CREATE TABLE IF NOT EXISTS signing_parties (
  id TEXT PRIMARY KEY,
  process_id TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  signer_account_id TEXT NOT NULL,
  display_name TEXT NOT NULL,
  sign_order INTEGER NOT NULL,
  available_day INTEGER NOT NULL DEFAULT 0,  -- 冻结时的最早可签推进日（逐人可签时间）
  available_windows TEXT,                    -- 可选：该签署人可签的推进日窗口（JSON 列表，如 [0,5]；null=从 available_day 起任意日）
  authorization_id TEXT NOT NULL,
  authorization_snapshot_json TEXT NOT NULL,  -- 发起时授权的完整快照（金额/事项/起止日）
  status TEXT NOT NULL DEFAULT 'required',    -- required / signed / waiting / withdrawn / invalid
  signature_id TEXT,
  note TEXT NOT NULL DEFAULT ''
);
-- 同文追加签署本：每个流程其正文固定，追加的只是签署动作（按 sign_order 顺序）
CREATE TABLE IF NOT EXISTS signing_actions (
  id TEXT PRIMARY KEY,                 -- 动作号（platform action id）
  process_id TEXT NOT NULL,
  contract_id TEXT NOT NULL,
  party_id TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  signer_account_id TEXT NOT NULL,
  action_no TEXT NOT NULL UNIQUE,      -- 签署端签发的可查询动作号
  doc_hash TEXT NOT NULL,              -- 签署时冻结内容摘要（必须等于流程冻结摘要）
  frozen_text_hash TEXT NOT NULL,
  sign_seen_doc_hash TEXT NOT NULL,    -- 该签署人逐人确认时看到的全文摘要
  sign_mode TEXT NOT NULL,             -- joint_append / separate_copy
  copy_id TEXT,                        -- 独立副本模式：本签署人签的是哪一份副本
  client_ref TEXT,                     -- 模拟签署端回执的客户端幂等引用
  signed_at TEXT NOT NULL,             -- 签署时刻（真实墙钟；推进日历结合账号动作）
  signed_day TEXT NOT NULL,            -- 签署发生的推进日历日
  appointment_day TEXT NOT NULL,       -- 该签署人的"实际可签时间"（推进日历日）
  signature_digest TEXT NOT NULL,      -- 模拟签名摘要（仅本地模拟；非真实证书签名）
  status TEXT NOT NULL DEFAULT 'signed',  -- signed / void（取消流程作废但事实保留）
  receipt_status TEXT NOT NULL DEFAULT 'returned',  -- returned（明确回执） / unknown（未知，按动作号查）
  created_at TEXT NOT NULL
);
-- 独立副本模式的每份同文副本（每副本持有者 + 内容摘要 + 合格状态）
CREATE TABLE IF NOT EXISTS signing_copies (
  id TEXT PRIMARY KEY,
  process_id TEXT NOT NULL,
  copy_no INTEGER NOT NULL,
  entity_id TEXT NOT NULL,
  signer_account_id TEXT NOT NULL,
  doc_hash TEXT NOT NULL,              -- 副本正文摘要（须等于流程冻结摘要才是同文）
  attachment_manifest_hash TEXT NOT NULL,
  content_ok INTEGER NOT NULL DEFAULT 1,   -- 0 = 内容不符（不合格，须通知重签）
  defect_note TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'issued',   -- issued / signed / defective / superseded
  signature_action_no TEXT,
  created_at TEXT NOT NULL
);
-- 完成组成记录：仅当流程真实端内记录、当前流程、确切文字三者同时证明齐备时才生成
CREATE TABLE IF NOT EXISTS signing_completions (
  id TEXT PRIMARY KEY,
  process_id TEXT NOT NULL,
  contract_id TEXT NOT NULL,
  org_mode TEXT NOT NULL,
  doc_hash TEXT NOT NULL,
  frozen_text_hash TEXT NOT NULL,
  required_count INTEGER NOT NULL,
  signed_count INTEGER NOT NULL,
  completion_digest TEXT NOT NULL,     -- 组成摘要（各签署动作号 + 副本清单 + 冻结摘要）
  copies_manifest_json TEXT NOT NULL DEFAULT '[]',  -- 独立副本模式：完整副本清单（随完成记录保存）
  earliest_complete_day TEXT NOT NULL, -- 实际齐备的推进日历日（由真实动作产生，非预估）
  earliest_possible_day TEXT NOT NULL, -- 该模式理论最早齐备日（对照说明用）
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


def init_db(seed_story: bool = True) -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # 兼容既有库：为 accounts 表补 entity_side 列（旧库无该列时 ALTER）。
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        if "entity_side" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN entity_side TEXT")
        ts = now_iso()
        for a in ACCOUNTS_SEED:
            conn.execute(
                "INSERT OR IGNORE INTO accounts(id,username,password,display_name,role,org,entity_side,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (a["id"], a["username"], a["password"], a["display_name"], a["role"], a["org"],
                 a.get("entity_side"), ts),
            )
            # 角色/组织/主体可能随版本调整，对种子账号保持最新（demo 账号为本地固定账号）。
            conn.execute(
                "UPDATE accounts SET display_name=?, role=?, org=?, entity_side=? WHERE id=?",
                (a["display_name"], a["role"], a["org"], a.get("entity_side"), a["id"]),
            )
        if seed_story and conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0] == 0:
            from . import services  # 延迟导入避免循环
            services.seed_story_contract(conn)
        conn.commit()
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def fetch_account(conn: sqlite3.Connection, account_id: str | None) -> dict[str, Any] | None:
    if not account_id:
        return None
    return row_to_dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())


def next_fact_seq(conn: sqlite3.Connection, contract_id: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(seq),0)+1 AS s FROM facts WHERE contract_id=?",
                       (contract_id,)).fetchone()
    return int(row["s"])


def add_fact(conn: sqlite3.Connection, contract_id: str, kind: str, *,
             account_id: str | None = None, side: str | None = None,
             detail: dict[str, Any] | None = None, created_at: str | None = None) -> dict[str, Any]:
    import json
    fid = new_id("fact")
    seq = next_fact_seq(conn, contract_id)
    ts = created_at or now_iso()
    conn.execute(
        "INSERT INTO facts(id,contract_id,seq,kind,account_id,side,detail_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (fid, contract_id, seq, kind, account_id, side,
         json.dumps(detail or {}, ensure_ascii=False), ts),
    )
    return {"id": fid, "seq": seq, "kind": kind, "created_at": ts, "detail": detail or {}}
