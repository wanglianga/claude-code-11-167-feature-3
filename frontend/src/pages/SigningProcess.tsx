import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import { toast } from '../components/Toast'
import { Badge, Button, Empty, ErrorBox, Field, Modal, Spinner, Tabs } from '../components/ui'
import { fmtTime, ORG_MODE_LABEL, SIGN_STATUS_LABEL } from '../protocol'
import type { SignProcessDetail, SignProcessBrief } from '../types'

/**
 * 路由双用：
 *  - /signing/:pid          -> 单个签署流程的办理页（签署人逐人确认、发起方推进/核验/取消）
 *  - /contract/:cid/signing -> 该合同全部签署流程列表 + 发起新流程（经办/管理员）
 */
export default function SigningProcess() {
  const { pid, cid } = useParams()
  if (pid) return <ProcessView pid={pid} />
  return <ContractSigning cid={cid ?? ''} />
}

/* ======================================================================== #
 * 合同内签署总览：流程列表 + 发起
 * ======================================================================== */
function ContractSigning({ cid }: { cid: string }) {
  const { account } = useAuth()
  const nav = useNavigate()
  const [processes, setProcesses] = useState<SignProcessBrief[] | null>(null)
  const [contract, setContract] = useState<any>(null)
  const [err, setErr] = useState<string | null>(null)
  const [initOpen, setInitOpen] = useState(false)
  const isInternal = account?.role !== 'counterparty' && account?.role !== 'signer'
  const canInitiate = account?.role === 'officer' || account?.role === 'entity_admin'

  const load = useCallback(async () => {
    try {
      const [r, d] = await Promise.all([api.listSigningProcesses(cid), api.getContract(cid)])
      setProcesses(r.processes)
      setContract((d as any).contract)
      setErr(null)
    } catch (e: any) { setErr(e.message) }
  }, [cid])
  useEffect(() => { void load() }, [load])

  if (err) return <div className="main"><ErrorBox error={{ message: err }} onRetry={load} /></div>
  if (!processes) return <div className="main"><Spinner label="加载签署流程…" /></div>

  return (
    <div className="main" style={{ maxWidth: 1200 }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">合同签署办理 · {contract?.title ?? cid}</h1>
          <div className="page-subtitle">
            正式发起签署会冻结主任务中双方已接受的完整文字及组成；签署由本地模拟签署端完成（保存签署人/时刻/冻结摘要/动作号）。
            经办"接受了条款"不等于"授权签署人签过"，签署页上多一个名字也不证明他签的是这份正文。
          </div>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={() => nav(`/contract/${cid}/final`)}>定稿预览</Button>
          {canInitiate && <Button onClick={() => setInitOpen(true)}>＋ 正式发起签署</Button>}
        </div>
      </div>

      {!isInternal && <div className="private-banner">当前身份「{account?.display_name}」只读查看；发起与推进由采购经办/主体管理员办理。</div>}

      <div className="card card-pad">
        <div className="card-title">签署流程（{processes.length}）</div>
        {processes.length === 0 && <Empty text="尚无签署流程" hint={canInitiate ? '双方同哈希接受齐备后，点击右上角「正式发起签署」冻结全文并开新流程。' : '等待经办发起签署。'} />}
        {processes.map((p) => (
          <div key={p.id} className="pkg-card">
            <div className="pkg-head">
              <Badge tone={p.org_mode === 'joint' ? 'purple' : 'cyan'}>{p.org_mode === 'joint' ? '追加签署本' : '独立同文副本'}</Badge>
              <b>{p.code}</b>
              <Badge tone={p.status === 'completed' ? 'green' : p.status === 'blocked' ? 'red' : p.status === 'cancelled' ? 'gray' : 'blue'}>
                {SIGN_STATUS_LABEL[p.status] || p.status}
              </Badge>
              <span className="muted" style={{ fontSize: 11.5, marginLeft: 'auto' }}>{fmtTime(p.created_at)} · {p.created_by_name}</span>
            </div>
            <div className="pkg-stats">
              <Badge tone="gray">已签 {p.signed_count}/{p.required_count}</Badge>
              <Badge tone="gray">冻结摘要 {p.frozen_hash.slice(0, 12)}…</Badge>
              <Badge tone="gray">推进日 D+{p.current_day}</Badge>
              {p.supersedes_process_id && <Badge tone="amber">取代旧流程（改字重签）</Badge>}
              {p.completed_at && <Badge tone="green">归档 {fmtTime(p.completed_at)}</Badge>}
              {p.block_reason && <Badge tone="red">停归档：{p.block_reason}</Badge>}
            </div>
            <div className="flex gap-8 wrap">
              <Button size="sm" variant="primary" onClick={() => nav(`/signing/${p.id}`)}>打开签署办理</Button>
            </div>
          </div>
        ))}
      </div>

      <InitiateModal open={initOpen} onClose={() => setInitOpen(false)} cid={cid}
        onDone={(pid) => { setInitOpen(false); void load(); nav(`/signing/${pid}`) }} />
    </div>
  )
}

/* --------- 发起签署弹窗：选组织模式、必签人（带最早可签日）、冻结 --------- */
function InitiateModal({ open, onClose, cid, onDone }: { open: boolean; onClose: () => void; cid: string; onDone: (pid: string) => void }) {
  const [orgMode, setOrgMode] = useState<'joint' | 'separate'>('joint')
  const [auths, setAuths] = useState<any[]>([])
  const [required, setRequired] = useState<any[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<any>(null)

  useEffect(() => {
    if (open) { setError(null); setRequired([]); setBusy(false)
      void Promise.all([api.listAuthorizations('A'), api.listAuthorizations('B')])
        .then(([a, b]) => setAuths([...(a.authorizations || []), ...(b.authorizations || [])].filter((x) => x.status === 'active')))
        .catch((e) => setError(e))
    }
  }, [open])

  function toggle(auth: any) {
    const id = auth.id
    if (required.some((r) => r.authorization_id === id)) {
      setRequired(required.filter((r) => r.authorization_id !== id))
    } else {
      setRequired([...required, {
        entity_id: auth.entity_id, signer_account_id: auth.signer_account_id,
        signer_name: auth.signer_name, sign_order: required.length + 1,
        available_day: 0, windows_text: '', authorization_id: id,
      }])
    }
  }
  function setOrder(signerId: string, order: number) {
    setRequired(required.map((r) => r.signer_account_id === signerId ? { ...r, sign_order: order } : r))
  }
  function setAvail(signerId: string, day: number) {
    setRequired(required.map((r) => r.signer_account_id === signerId ? { ...r, available_day: day } : r))
  }
  function setWindowsText(signerId: string, text: string) {
    setRequired(required.map((r) => r.signer_account_id === signerId ? { ...r, windows_text: text } : r))
  }

  async function submit() {
    setBusy(true); setError(null)
    try {
      const body = {
        org_mode: orgMode,
        required: required.map((r) => {
          const wins = String(r.windows_text || '').split(',').map((s: string) => s.trim()).filter(Boolean).map((s: string) => Number(s)).filter((n: number) => Number.isFinite(n))
          return {
            entity_id: r.entity_id, signer_account_id: r.signer_account_id,
            sign_order: r.sign_order, available_day: r.available_day,
            ...(wins.length ? { available_windows: wins } : {}),
            authorization_id: r.authorization_id,
          }
        }),
      }
      const r = await api.initiateSigning(cid, body)
      toast(`签署流程 ${r.process.code} 已发起：冻结 ${r.process.frozen_clause_text_chars} 字，${r.parties.length} 名必签人`, 'success')
      onDone(r.process.id)
    } catch (e: any) { setError(e) } finally { setBusy(false) }
  }

  return (
    <Modal open={open} wide onClose={onClose} title="正式发起签署：冻结双方已接受稿全文"
      footer={<><Button variant="ghost" onClick={onClose}>取消</Button>
        <Button onClick={submit} disabled={busy || required.length === 0}>{busy ? '冻结并开新流程…' : `发起签署（${required.length} 名必签人）`}</Button></>}>
      <div className="readiness-banner readiness-pending" style={{ marginBottom: 14 }}>
        <div className="readiness-icon">🔒</div>
        <div style={{ flex: 1 }}><b>冻结前提</b><div className="muted" style={{ fontSize: 12.5 }}>
          必须已双方同哈希接受齐备；发起即冻结完整正文及附件组成摘要。之后改一字/一附件都须另建文本、重新确认、开新流程，原签不迁移。</div></div>
      </div>

      <div className="role-grid" style={{ gridTemplateColumns: '1fr 1fr' }}>
        {(['joint', 'separate'] as const).map((m) => (
          <button key={m} type="button" className="role-card" style={{ borderColor: orgMode === m ? 'var(--brand)' : undefined }}
            onClick={() => setOrgMode(m)}>
            <div className="rc-name">{m === 'joint' ? '📚 追加签署本' : '📄 独立同文副本'}</div>
            <div className="rc-org">{m === 'joint'
              ? '固定顺序在同一文件追加，最终一本文书，各人看到先前签署；后签者须等前一份文件。'
              : '各必签者分别对同一冻结正文签自己的副本，可并行、少看他人笔迹；完成时核每副本同文与签署权限并保全部副本清单。'}</div>
          </button>
        ))}
      </div>

      <div className="card-title" style={{ fontSize: 14, marginTop: 16 }}>选择必签人（按主体管理员核准的授权；经办不能自列有权代表）</div>
      {auths.length === 0 && <div className="muted" style={{ fontSize: 12.5 }}>暂无有效授权。请先由双方主体管理员核准授权签署人。</div>}
      <div className="grid gap-8">
        {auths.map((a) => {
          const picked = required.find((r) => r.authorization_id === a.id)
          return (
            <div key={a.id} className={`variable-row ${picked ? 'clause-item active' : ''}`} style={{ gap: 6 }}>
              <div className="var-head">
                <Badge tone={a.entity_id === 'A' ? 'blue' : 'amber'}>{a.entity_id}方</Badge>
                <b>{a.signer_name}</b>
                <span className="muted" style={{ fontSize: 12 }}>{a.scope_kinds.join('、')} · 金额上限 {a.amount_limit == null ? '不限' : a.amount_limit.toLocaleString('en-US')}</span>
                <Button size="sm" variant={picked ? 'danger' : 'secondary'} style={{ marginLeft: 'auto' }}
                  onClick={() => toggle(a)}>{picked ? '移除' : '加入必签'}</Button>
              </div>
              {picked && (
                <div className="flex gap-8 wrap center">
                  <span className="muted" style={{ fontSize: 12 }}>追加顺序</span>
                  <input type="number" min={1} style={{ width: 70 }} value={picked.sign_order}
                    onChange={(e) => setOrder(a.signer_account_id, Number(e.target.value))} />
                  <span className="muted" style={{ fontSize: 12 }}>最早可签日 D+</span>
                  <input type="number" min={0} style={{ width: 70 }} value={picked.available_day}
                    onChange={(e) => setAvail(a.signer_account_id, Number(e.target.value))} />
                  <span className="muted" style={{ fontSize: 12 }}>可签窗口(逗号分隔，如 0,5 留空=从最早日起任意)</span>
                  <input style={{ width: 110 }} value={(picked.windows_text ?? '')}
                    onChange={(e) => setWindowsText(a.signer_account_id, e.target.value)} placeholder="0,5" />
                  <span className="field-hint">（实际可签时间由推进日历与账号动作产生，不以模式写死完成日期）</span>
                </div>
              )}
            </div>
          )
        })}
      </div>
      {error && <div className="mt-12"><ErrorBox error={error} /></div>}
    </Modal>
  )
}

/* ======================================================================== #
 * 单个签署流程办理页
 * ======================================================================== */
function ProcessView({ pid }: { pid: string }) {
  const { account } = useAuth()
  const nav = useNavigate()
  const [d, setD] = useState<SignProcessDetail | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [tab, setTab] = useState<'text' | 'parties' | 'actions' | 'copies' | 'completion'>('text')
  const [frozenDoc, setFrozenDoc] = useState<any>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [seeModal, setSeeModal] = useState(false)
  const [seeConfirmed, setSeeConfirmed] = useState(false)
  const [lookupNo, setLookupNo] = useState('')
  const [lookupResult, setLookupResult] = useState<any>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.signingProcess(pid)
      setD(r)
      setErr(null)
    } catch (e: any) { setErr(e.message) }
  }, [pid])
  useEffect(() => { void load() }, [load])
  // 冻结全文单独拉取一次（用于可读渲染）；失败不影响主流程展示。
  useEffect(() => {
    setFrozenDoc(null)
    api.signingFrozenText(pid).then((ft) => setFrozenDoc(ft.doc)).catch(() => {})
  }, [pid])

  if (err) return <div className="main"><ErrorBox error={{ message: err }} onRetry={load} /></div>
  if (!d) return <div className="main"><Spinner label="加载签署流程…" /></div>

  const p = d.process
  const isSigner = account?.role === 'signer'
  const canManage = account?.role === 'officer' || account?.role === 'entity_admin'
  const me = d.me

  async function act(key: string, fn: () => Promise<any>, ok: string) {
    setBusy(key)
    try { await fn(); toast(ok, 'success'); await load() } catch (e: any) { toast(e.message, 'error', 8000) } finally { setBusy(null) }
  }

  async function doSign() {
    setBusy('sign')
    try {
      const body: any = { seen_doc_hash: p.frozen_hash, client_ref: `ui-${Date.now()}`, scope_kind: 'contract' }
      const r = await api.sign(pid, body)
      toast(`已签署，模拟端动作号 ${r.action.action_no}（签署人/时刻/冻结摘要已保存）`, 'success', 8000)
      setSeeModal(false); setSeeConfirmed(false); await load()
    } catch (e: any) { toast(e.message, 'error', 9000) } finally { setBusy(null) }
  }

  return (
    <div className="main" style={{ maxWidth: 1300 }}>
      <div className="page-header">
        <div>
          <div className="flex gap-8 center wrap">
            <h1 className="page-title" style={{ margin: 0 }}>签署办理 · {p.code}</h1>
            <Badge tone={p.org_mode === 'joint' ? 'purple' : 'cyan'}>{p.org_mode === 'joint' ? '追加签署本' : '独立同文副本'}</Badge>
            <Badge tone={p.status === 'completed' ? 'green' : p.status === 'blocked' ? 'red' : p.status === 'cancelled' ? 'gray' : 'blue'}>
              {SIGN_STATUS_LABEL[p.status] || p.status}
            </Badge>
          </div>
          <div className="page-subtitle">
            冻结摘要 <code className="mono">{p.frozen_hash.slice(0, 24)}…</code> · 正文 {p.frozen_clause_text_chars} 字 ·
            推进日历 D+{d.calendar.current_day}（{d.calendar.current_date}） · 协议 {d.protocol}
          </div>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={() => nav(`/contract/${p.contract_id}/signing`)}>返回该合同签署总览</Button>
          {canManage && p.status === 'open' && (
            <Button variant="secondary" onClick={() => act('advance', () => api.advanceCalendar(pid, 1), '推进演示日历 1 天')} disabled={busy === 'advance'}>
              推进日历 +1 天
            </Button>
          )}
        </div>
      </div>

      {p.status === 'blocked' && <div className="readiness-banner readiness-pending"><div className="readiness-icon">⏸</div>
        <div style={{ flex: 1 }}><b>停归档 · 交主体核查</b><div className="muted" style={{ fontSize: 12.5 }}>{p.block_reason}（已签事实保留；平台不自行认定合同真假）</div></div></div>}
      {p.status === 'cancelled' && <div className="readiness-banner readiness-pending"><div className="readiness-icon">✖</div>
        <div style={{ flex: 1 }}><b>流程已取消</b><div className="muted" style={{ fontSize: 12.5 }}>{p.cancel_reason}；旧页/旧动作不能再签，已签动作作废但事实保留。</div></div></div>}

      {/* 签署人本人的签署区 */}
      {me.is_party && (
        <div className={me.party?.status === 'signed' ? 'readiness-banner readiness-ready' : 'readiness-banner readiness-pending'}>
          <div className="readiness-icon">{me.party?.status === 'signed' ? '✓' : '✍️'}</div>
          <div style={{ flex: 1 }}>
            <b>{me.party?.status === 'signed' ? '你已签署本流程'
              : me.can_sign_now ? '轮到你了：请先逐人阅读并确认冻结全文，再签署' : `暂不可签：${me.block_reason}`}</b>
            <div className="muted" style={{ fontSize: 12.5 }}>
              你是本流程第 {me.party?.sign_order} 序必签人（{me.party?.entity_id} 方）。签署只在本地模拟端完成，不接真实证书、不代你操作真实签名。
            </div>
          </div>
          {me.party?.status !== 'signed' && (
            <Button variant="success" disabled={!me.can_sign_now || busy === 'sign'} onClick={() => { setSeeConfirmed(false); setSeeModal(true) }}>
              {me.can_sign_now ? '阅读全文并签署' : '尚未到可签条件'}
            </Button>
          )}
        </div>
      )}

      <div className="flex gap-8 wrap" style={{ marginBottom: 12 }}>
        <Badge tone="gray">必签 {d.completion_status.signed_count}/{d.completion_status.required_count}</Badge>
        {d.completion_status.complete ? <Badge tone="green">齐备：真实端内记录 + 当前流程 + 确切文字共同证明</Badge>
          : <Badge tone="amber">未齐（{d.completion_status.reasons.length} 项原因）</Badge>}
        {p.supersedes_process_id && <Badge tone="amber">取代旧流程（改字即重签，原签不迁移）</Badge>}
      </div>

      <div className="card card-pad">
        <Tabs active={tab} onChange={(k) => setTab(k as any)} tabs={[
          { key: 'text', label: '冻结全文（逐人可读）' },
          { key: 'parties', label: `必签人 ${d.parties.length}` },
          { key: 'actions', label: `签署动作 ${d.actions.length}` },
          { key: 'copies', label: `副本 ${d.copies.length}` },
          { key: 'completion', label: '完成组成与核验' },
        ]} />

        {tab === 'text' && (
          <div>
            <div className="private-banner">这是签署将指向的冻结全文（可读渲染，标记已解析为当前序号与变量值）。确认后签署动作绑定该摘要；改一字即须另开新流程。</div>
            <div className="flex gap-8 wrap" style={{ marginBottom: 10 }}>
              <Badge tone="gray">附件组成 {d.attachments.length}</Badge>
              {d.attachments.map((a, i) => <Badge key={i} tone="cyan">{a.name} · {a.sha256.slice(0, 10)}</Badge>)}
            </div>
            <div className="document-view">
              <div className="doc-title">{d.process_doc?.title}</div>
              <div className="doc-parties"><span>甲方：{d.process_doc?.party_a}</span><span>乙方：{d.process_doc?.party_b}</span></div>
              {(d.process_doc?.clauses || []).map((c: any, i: number) => (
                <section key={c.id} className="doc-clause">
                  <h3>第{i + 1}条　{c.title} <code className="mono dim clause-stable-id">{c.id}</code></h3>
                  <p>{frozenDoc ? renderClause(c, frozenDoc) : c.text}</p>
                </section>
              ))}
            </div>
          </div>
        )}

        {tab === 'parties' && (
          <table className="ops-table">
            <thead><tr><th>序</th><th>签署人</th><th>主体</th><th>最早可签日</th><th>授权依据</th><th>状态</th><th>动作号</th></tr></thead>
            <tbody>
              {d.parties.map((pt) => (
                <tr key={pt.id}>
                  <td>{pt.sign_order}</td>
                  <td><b>{pt.display_name}</b><br /><code className="mono dim">{pt.signer_account_id}</code></td>
                  <td><Badge tone={pt.entity_id === 'A' ? 'blue' : 'amber'}>{pt.entity_id}</Badge></td>
                  <td>{pt.available_windows && pt.available_windows.length ? `D+${pt.available_windows.join('/D+')}` : `D+${pt.available_day} 起`}</td>
                  <td className="muted">{pt.authorization_id}<br />
                    上限 {pt.authorization_snapshot?.amount_limit == null ? '不限' : pt.authorization_snapshot.amount_limit} ·
                    {pt.authorization_snapshot?.valid_from}~{pt.authorization_snapshot?.valid_to}</td>
                  <td><Badge tone={pt.status === 'signed' ? 'green' : pt.status === 'invalid' ? 'red' : 'gray'}>
                    {pt.status === 'signed' ? '已签' : pt.status === 'invalid' ? '副本不合格' : '待签'}</Badge></td>
                  <td>{pt.signature_id ? <code className="mono dim">{actNoById(d, pt.signature_id)}</code> : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {tab === 'actions' && (
          <div>
            <div className="field">
              <span className="field-label">回执未知？按原动作号查询（不创建第二次签）</span>
              <div className="flex gap-8">
                <input value={lookupNo} onChange={(e) => setLookupNo(e.target.value)} placeholder="输入签署端动作号 SA-…" />
                <Button size="sm" variant="secondary" onClick={() => act('lookup', async () => setLookupResult(await api.lookupAction(lookupNo.trim())), '按动作号查询完成')}>查询</Button>
              </div>
            </div>
            {lookupResult && (
              <div className="readiness-banner readiness-ready" style={{ margin: '8px 0' }}><div className="readiness-icon">✓</div>
                <div><b>{lookupResult.action_no}</b><div className="muted" style={{ fontSize: 12 }}>
                  {lookupResult.signer_name} · {fmtTime(lookupResult.signed_at)} · 摘要匹配 {lookupResult.frozen_hash_matches ? '是' : '否'}</div></div>
              </div>
            )}
            <table className="ops-table">
              <thead><tr><th>动作号</th><th>签署人</th><th>签署时刻</th><th>签署日</th><th>摘要</th><th>模式</th><th>状态</th></tr></thead>
              <tbody>
                {d.actions.map((a) => (
                  <tr key={a.id}>
                    <td><code className="mono">{a.action_no}</code></td>
                    <td>{a.signer_name}</td>
                    <td className="muted">{fmtTime(a.signed_at)}</td>
                    <td>{a.signed_day}</td>
                    <td><code className="mono dim">{a.doc_hash.slice(0, 12)}…</code> {a.doc_hash === p.frozen_hash ? <Badge tone="green">同文</Badge> : <Badge tone="red">不一致</Badge>}</td>
                    <td>{a.sign_mode === 'joint_append' ? '追加' : '副本'}</td>
                    <td><Badge tone={a.status === 'signed' ? 'green' : 'gray'}>{a.status === 'signed' ? '有效' : '作废'}</Badge></td>
                  </tr>
                ))}
                {d.actions.length === 0 && <tr><td colSpan={7} className="muted">尚无签署动作。只输入姓名/收到提醒/下载文书不会产生动作。</td></tr>}
              </tbody>
            </table>
          </div>
        )}

        {tab === 'copies' && (
          <div>
            {p.org_mode !== 'separate' && <div className="muted">追加签署本模式没有独立副本清单，最终一本文书即签署本。</div>}
            {p.org_mode === 'separate' && (
              <table className="ops-table">
                <thead><tr><th>副本</th><th>签署人</th><th>主体</th><th>副本摘要</th><th>同文</th><th>状态</th><th></th></tr></thead>
                <tbody>
                  {d.copies.map((c) => (
                    <tr key={c.id}>
                      <td>第{c.copy_no}号</td>
                      <td>{c.signer_account_id}</td>
                      <td><Badge tone={c.entity_id === 'A' ? 'blue' : 'amber'}>{c.entity_id}</Badge></td>
                      <td><code className="mono dim">{c.doc_hash.slice(0, 12)}…</code></td>
                      <td>{c.doc_hash === p.frozen_hash ? <Badge tone="green">同文</Badge> : <Badge tone="red">不同文</Badge>}</td>
                      <td><Badge tone={c.status === 'signed' ? 'green' : c.status === 'defective' ? 'red' : c.status === 'superseded' ? 'gray' : 'amber'}>
                        {({ signed: '已签', defective: '内容不符', superseded: '已替换', issued: '待签' } as any)[c.status] || c.status}</Badge>
                        {c.defect_note && <div className="muted" style={{ fontSize: 11 }}>{c.defect_note}</div>}
                      </td>
                      <td>
                        {canManage && c.status === 'issued' && p.status === 'open' && (
                          <button className="btn-link danger" onClick={() => act('defect' + c.copy_no, () => api.flagCopyDefective(pid, { copy_no: c.copy_no, note: '混入另一版本正文' }), '已单列不合格，通知重签')}>标记内容不符</button>
                        )}
                        {canManage && c.status === 'defective' && p.status === 'open' && (
                          <button className="btn-link" onClick={() => act('reissue' + c.copy_no, () => api.reissueCopy(pid, { signer_account_id: c.signer_account_id }), '已重签同文副本')}>重签副本</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {p.org_mode === 'separate' && <div className="field-hint">完成时逐副本核同文与签署权限；完整完成保全部副本清单。某副本混入他版本 → 单列不合格并通知重签，其他人已签事实不删。</div>}
          </div>
        )}

        {tab === 'completion' && (
          <div>
            <div className="kv-grid" style={{ marginBottom: 12 }}>
              <dt>齐备判定</dt><dd>{d.completion_status.complete ? <Badge tone="green">齐备</Badge> : <Badge tone="amber">未齐</Badge>}</dd>
              <dt>已签/必签</dt><dd>{d.completion_status.signed_count} / {d.completion_status.required_count}</dd>
              <dt>组织模式</dt><dd>{ORG_MODE_LABEL[p.org_mode]}</dd>
            </div>
            {d.completion_status.reasons.length > 0 && (
              <div className="problem-panel"><div className="problem-panel-title">未齐原因</div>
                <ul className="problem-list">{d.completion_status.reasons.map((r, i) => <li key={i} className="problem-error"><span>•</span><span>{r}</span></li>)}</ul>
              </div>
            )}
            {d.completion && (
              <div className="readiness-banner readiness-ready mt-12"><div className="readiness-icon">✓</div>
                <div style={{ flex: 1 }}>
                  <b>完成组成记录已生成</b>
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    实际齐备日 {d.completion.earliest_complete_day}（由真实签署动作产生）· 理论最早 {d.completion.earliest_possible_day} ·
                    组合摘要 {d.completion.completion_digest.slice(0, 20)}…
                  </div>
                  {p.org_mode === 'separate' && <div className="muted" style={{ fontSize: 12 }}>副本清单：{copiesManifestLabel(d.completion.copies_manifest_json)}</div>}
                </div>
              </div>
            )}
            {canManage && p.status === 'open' && (
              <div className="flex gap-8 wrap mt-12">
                <Button variant="success" disabled={!d.completion_status.complete || busy === 'finalize'}
                  onClick={() => act('finalize', () => api.finalizeSigning(pid), '签齐核验通过，已生成完成组成记录并归档')}>
                  {d.completion_status.complete ? '签齐核验并归档' : '签齐核验（未齐不可归档）'}
                </Button>
              </div>
            )}
            {canManage && (p.status === 'open' || p.status === 'blocked') && (
              <div className="flex gap-8 wrap mt-12">
                {(account?.role === 'entity_admin') && (
                  <Button variant="warning" disabled={busy === 'scope'}
                    onClick={() => act('scope', () => api.scopeFlag(pid, '签后核查：签署时授权范围不足'), '已停归档并交主体核查，事实保留')}>
                    签后范围不足·停归档交核查
                  </Button>
                )}
                <Button variant="danger" disabled={busy === 'cancel'}
                  onClick={() => { if (confirm('取消本签署流程？取消后旧页/旧动作不能再签，已签动作作废但事实保留。')) void act('cancel', () => api.cancelSigning(pid, '发起方取消本次签署'), '流程已取消，事实保留') }}>
                  取消流程
                </Button>
              </div>
            )}
            {canManage && p.status === 'completed' && d.completion && (
              <div className="field-hint mt-12">已归档：组合摘要与全部副本清单已随完成记录保存，可供签齐核验与查询。</div>
            )}
          </div>
        )}
      </div>

      {/* 逐人确认全文弹窗 -> 明确确认 -> 签署 */}
      <Modal open={seeModal} wide onClose={() => { setSeeModal(false); setSeeConfirmed(false) }}
        title="逐人确认冻结全文后签署（只输入姓名不算签署）"
        footer={<><Button variant="ghost" onClick={() => { setSeeModal(false); setSeeConfirmed(false) }}>取消</Button>
          <Button variant="success" disabled={!seeConfirmed || busy === 'sign'} onClick={doSign}>
            {busy === 'sign' ? '签署中…' : '我已逐人确认上述全文，确认签署'}
          </Button></>}>
        <div className="private-banner">下面是你将签署的冻结全文。请完整阅读；底部勾选确认后方可签署，签署动作会绑定以下摘要。</div>
        <div className="preview-box" style={{ maxHeight: 360, overflow: 'auto' }}>
          <div className="preview-text" style={{ whiteSpace: 'pre-wrap' }}>{d.frozen_text}</div>
        </div>
        <div className="kv-grid mt-12">
          <dt>冻结正文摘要</dt><dd><code className="mono" style={{ fontSize: 11.5 }}>{p.frozen_hash}</code></dd>
          <dt>你的主体/顺序</dt><dd>{me.party?.entity_id} 方 · 第 {me.party?.sign_order} 序</dd>
        </div>
        <label className="checkbox-row mt-12">
          <input type="checkbox" checked={seeConfirmed} onChange={(e) => setSeeConfirmed(e.target.checked)} />
          我已逐人阅读上述冻结全文，确认签署的是这份正文（不是别人的签署页、不是仅有姓名）
        </label>
      </Modal>
    </div>
  )
}

/* ---------- 小工具 ---------- */
function actNoById(d: SignProcessDetail, sid: string | null): string {
  const a = d.actions.find((x) => x.id === sid)
  return a ? a.action_no : (sid ?? '')
}
function copiesManifestLabel(json: string): string {
  try {
    const arr = JSON.parse(json)
    return arr.map((c: any) => `第${c.copy_no}号(${c.signer})`).join('、')
  } catch { return json }
}
function renderClause(c: any, doc: any): string {
  const varMap = new Map(doc.variables.map((v: any) => [v.key, v]))
  const noMap: Record<string, number> = {}; doc.clauses.forEach((x: any, i: number) => { noMap[x.id] = i + 1 })
  const titleMap = new Map(doc.clauses.map((x: any) => [x.id, x.title]))
  let t = c.text || ''
  t = t.replace(/⟦v:([A-Za-z0-9_.\-]+)⟧/g, (m: string, k: string) => {
    const v: any = varMap.get(k); return v ? `${v.value}${v.unit || ''}` : m
  })
  t = t.replace(/⟦r:([A-Za-z0-9_.\-]+)⟧/g, (m: string, id: string) =>
    id in noMap ? `第${noMap[id]}条《${titleMap.get(id) ?? ''}》` : m)
  return t
}
