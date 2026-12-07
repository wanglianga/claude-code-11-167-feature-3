// 前端与后端共享的松散类型（后端返回以 JSON 为准，这里只约束常用字段）

export type Role = 'officer' | 'legal' | 'approver' | 'counterparty' | 'signer' | 'entity_admin'

export interface Account {
  id: string
  username: string
  password?: string
  display_name: string
  role: Role
  org: string
  entity_side?: 'A' | 'B' | null
}

export interface ContractSummary {
  id: string
  code: string
  title: string
  party_a: string
  party_b: string
  status: 'drafting' | 'negotiating' | 'ready_to_finalize' | 'finalized' | 'terminated' | string
  demo_tag: string | null
  work_revision: number
  created_at: string
  updated_at: string
  package_count: number
  unread_count: number
  readiness_ready: boolean
  current_hash: string
}

export interface ClauseRow {
  id: string
  contract_id: string
  position: number
  title: string
  text: string
  created_at: string
  updated_at: string
}

export interface VariableRow {
  id: string
  contract_id: string
  key: string
  label: string
  kind: 'amount' | 'term' | 'date' | 'ratio' | 'text' | string
  value: string
  unit: string
  source_clause_id: string | null
}

export interface LegalNote {
  id: string
  contract_id: string
  clause_id: string | null
  author_id: string
  author_name?: string
  risk_level: 'high' | 'medium' | 'low' | string
  category: string
  content: string
  suggestion: string
  status: 'open' | 'addressed' | 'rejected' | string
  created_at: string
  updated_at: string
}

export interface ReviewRound {
  id: string
  contract_id: string
  seq: number
  submitted_by: string
  submitted_by_name?: string
  submitted_at: string
  work_revision: number
  work_hash: string
  legal_status: 'pending' | 'cleared' | 'flagged' | string
  legal_by?: string | null
  legal_by_name?: string
  legal_at?: string | null
  legal_comment?: string
  decision: 'pending' | 'approved' | 'changes_requested' | string
  decision_by?: string | null
  decision_by_name?: string
  decision_at?: string | null
  decision_comment?: string
}

export interface AcceptanceInfo {
  id: string
  contract_id: string
  side: 'A' | 'B'
  account_id: string
  account_name?: string
  snapshot_id: string
  package_id: string | null
  content_hash: string
  round_no: number | null
  comment: string
  superseded: number
  created_at: string
}

export interface Readiness {
  ready: boolean
  hash: string | null
  latest_snapshot_id: string | null
  latest_seq?: number
  a: AcceptanceInfo | null
  b: AcceptanceInfo | null
}

export interface PackageBrief {
  id: string
  contract_id: string
  direction: 'outbound' | 'inbound'
  sender_side: 'A' | 'B'
  recipient_side: 'A' | 'B'
  format: 'full' | 'delta' | string
  round_no: number
  status: string
  summary: string
  created_at: string
  payload_hash?: string | null
  baseline_hash?: string | null
  result_hash?: string | null
  applied_snapshot_id?: string | null
  applied_at?: string | null
  withdrawn_at?: string | null
  payload_stats: {
    clause_count?: number
    clause_text_chars?: number
    op_count?: number
    ops_text_chars?: number
    payload_chars?: number
  }
  note?: string
}

export interface VersionSide {
  snapshot_id: string
  seq: number
  side: string
  kind: string
  hash: string
  created_at: string
  package_id: string | null
  rendered: RenderedClause[]
}

export interface Fact {
  id: string
  seq: number
  kind: string
  account_id: string | null
  account_name?: string
  side?: string | null
  detail: Record<string, any>
  created_at: string
}

export interface ContractDetailInternal {
  view: 'internal'
  contract: ContractSummary & {
    owner_id: string
    base_snapshot_id: string | null
    exited_by?: string | null
    exit_reason?: string | null
    exited_at?: string | null
  }
  clauses: ClauseRow[]
  variables: VariableRow[]
  notes: LegalNote[]
  review_rounds: ReviewRound[]
  readiness: Readiness
  timeline: Fact[]
  inbox: {
    contract_id: string
    recipient_side: string
    current_snapshot_id: string | null
    baseline_hash: string | null
    cleared: number
    updated_at: string
  } | null
  supplement_requested: boolean
  final: { id: string; content_hash: string; finalized_at: string; a_acceptance_id: string; b_acceptance_id: string } | null
  inbound_packages: PackageBrief[]
  outbound_packages?: PackageBrief[]
}

export interface ContractDetailExternal {
  view: 'counterparty'
  contract: Pick<ContractSummary, 'id' | 'code' | 'title' | 'party_a' | 'party_b' | 'status' | 'created_at' | 'updated_at'>
  readiness: Readiness
  inbox: {
    contract_id: string
    recipient_side: string
    current_snapshot_id: string | null
    baseline_hash: string | null
    cleared: number
    updated_at: string
  }
  packages: PackageBrief[]
  timeline: Fact[]
  external_notice: string
}

export type ContractDetail = ContractDetailInternal | ContractDetailExternal

export interface Problem {
  code: string
  severity: 'error' | 'warning'
  message: string
  clause_id?: string | null
  target_id?: string
  variable_key?: string
  [k: string]: any
}

export interface DiffSegment {
  op: 'equal' | 'add' | 'del'
  text: string
}

export interface ClauseDiff {
  id: string
  old_no: number
  new_no: number
  old_title: string
  new_title: string
  field_changes: string[]
  text_diff: DiffSegment[] | null
  title_diff: DiffSegment[] | null
}

export interface AffectedRef {
  source_id: string
  source_title: string
  target_id: string
  target_title: string
  reasons: string[]
  old_label: string | null
  new_label: string | null
  label_changed: boolean
}

export interface VariableChange {
  key: string
  change: 'added' | 'deleted' | 'modified'
  changes?: Record<string, { old: string; new: string }>
  old?: any
  new?: any
  usage_locations?: { clause_id: string; clause_title: string }[]
}

export interface DiffReport {
  added: { id: string; no: number; title: string; text: string }[]
  deleted: { id: string; no: number; title: string; text: string }[]
  modified: ClauseDiff[]
  order_changes: { id: string; title: string; old_no: number; new_no: number }[]
  variable_changes: VariableChange[]
  affected_refs: AffectedRef[]
  edges: { source_id: string; target_id: string }[]
  problems: Problem[]
  summary: {
    added: number
    deleted: number
    modified: number
    reordered: number
    variables_changed: number
    affected_refs: number
    errors: number
  }
  base_snapshot_id?: string | null
  base_hash?: string
  current_hash?: string
  left?: VersionSide
  right?: VersionSide
}

export interface RenderedClause {
  id: string
  no: number
  title: string
  raw_text: string
  text: string
  refs: string[]
  vars: string[]
}

export interface SnapshotDetail {
  snapshot: {
    id: string
    contract_id: string
    seq: number
    side: 'A' | 'B'
    author_id: string | null
    author_name?: string
    kind: string
    format: string | null
    content_hash: string
    package_id: string | null
    parent_snapshot_id: string | null
    round_no: number
    note: string
    created_at: string
  }
  doc: ContractDoc
  rendered: RenderedClause[]
  verification: { hash_match: boolean; problems: Problem[] }
}

export interface ContractDoc {
  spec?: string
  title: string
  party_a: string
  party_b: string
  variables: DocVariable[]
  clauses: { id: string; title: string; text: string }[]
}

export interface DocVariable {
  key: string
  label: string
  kind: string
  value: string
  unit: string
  source_clause_id?: string | null
}

// ---------- 签署办理 ----------
export interface SignAuthorization {
  id: string
  entity_id: 'A' | 'B'
  party_name: string
  signer_account_id: string
  signer_name?: string
  scope_kinds: string[]
  amount_limit: number | null
  amount_currency: string
  valid_from: string
  valid_to: string
  granted_by: string
  granted_by_name?: string
  status: 'active' | 'revoked' | string
  note: string
  created_at: string
}

export interface SignParty {
  id: string
  entity_id: 'A' | 'B'
  signer_account_id: string
  display_name: string
  sign_order: number
  available_day: number
  available_windows?: number[] | null
  authorization_id: string
  authorization_snapshot: any
  status: 'required' | 'signed' | 'invalid' | string
  signature_id: string | null
  note: string
}

export interface SignAction {
  id: string
  process_id: string
  contract_id: string
  party_id: string
  entity_id: string
  signer_account_id: string
  signer_name?: string
  action_no: string
  doc_hash: string
  frozen_text_hash: string
  sign_seen_doc_hash: string
  sign_mode: string
  copy_id: string | null
  client_ref: string | null
  signed_at: string
  signed_day: string
  appointment_day: string
  signature_digest: string
  status: 'signed' | 'void' | string
  receipt_status: string
  frozen_hash_matches?: boolean
}

export interface SignCopy {
  id: string
  process_id: string
  copy_no: number
  entity_id: string
  signer_account_id: string
  doc_hash: string
  content_ok: number
  status: string
  signature_action_no: string | null
  defect_note: string
}

export interface SignCompletion {
  id: string
  process_id: string
  contract_id: string
  org_mode: string
  doc_hash: string
  required_count: number
  signed_count: number
  completion_digest: string
  copies_manifest_json: string
  earliest_complete_day: string
  earliest_possible_day: string
  created_at: string
}

export interface SignProcessDetail {
  process: {
    id: string
    contract_id: string
    code: string
    org_mode: 'joint' | 'separate'
    frozen_hash: string
    frozen_clause_text_chars: number
    status: string
    current_day: number
    created_at: string
    opened_at: string | null
    completed_at: string | null
    cancelled_at: string | null
    cancelled_by: string | null
    cancel_reason: string
    block_reason: string
    completion_id: string | null
    supersedes_process_id: string | null
    source_snapshot_id: string | null
  }
  process_doc: any
  frozen_text: string
  attachments: { name: string; sha256: string }[]
  parties: SignParty[]
  actions: SignAction[]
  copies: SignCopy[]
  completion_status: {
    complete: boolean
    reasons: string[]
    required_count: number
    signed_count: number
  }
  calendar: { current_day: number; current_date: string; base_date: string }
  me: {
    account_id: string
    is_party: boolean
    party: SignParty | null
    can_sign_now: boolean
    block_reason: string
  }
  protocol: string
  completion: SignCompletion | null
}

export interface SignProcessBrief {
  id: string
  code: string
  org_mode: string
  status: string
  frozen_hash: string
  current_day: number
  created_at: string
  completed_at: string | null
  cancelled_at: string | null
  required_count: number
  signed_count: number
  created_by_name: string
  supersedes_process_id: string | null
  source_snapshot_id: string | null
  block_reason: string
}

export interface PackageDetail {
  package: PackageBrief
  payload: any
  verification: { ok: boolean; format: string; problems: Problem[]; reconstructed_hash?: string; expected_hash?: string }
}

export interface VerifyReport {
  ok: boolean
  started_at: string
  finished_at: string
  total_checks: number
  passed_checks: number
  metrics: any
  scenarios: ScenarioEntry[]
}

export interface ScenarioCheck {
  name: string
  ok: boolean
  detail: any
}

export interface ScenarioEntry {
  key: string
  title: string
  ok: boolean
  checks: ScenarioCheck[]
  error?: { type: string; message: string; trace?: string } | null
  result?: any
}
