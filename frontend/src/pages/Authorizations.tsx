import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { useAuth } from '../auth'
import { toast } from '../components/Toast'
import { Badge, Button, ErrorBox, Field, Modal, Spinner } from '../components/ui'
import { fmtTime } from '../protocol'
import type { Account, SignAuthorization } from '../types'

/** 主体管理员：核准主体/授权签署人/可签金额事项/授权起止日/必签人。 */
export default function Authorizations() {
  const { account } = useAuth()
  const entity = account?.entity_side ?? 'A'
  const [list, setList] = useState<SignAuthorization[] | null>(null)
  const [accounts, setAccounts] = useState<Account[]>([])
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [form, setForm] = useState<any>({})
  const [revokeId, setRevokeId] = useState<string | null>(null)
  const [revokeReason, setRevokeReason] = useState('')

  const load = useCallback(async () => {
    try {
      const [r, a] = await Promise.all([api.listAuthorizations(entity), api.accounts()])
      setList(r.authorizations); setAccounts(a.accounts); setErr(null)
    } catch (e: any) { setErr(e.message) }
  }, [entity])
  useEffect(() => { void load() }, [load])

  const signerAccounts = accounts.filter((x) => x.role === 'signer' && (x.entity_side === entity || !x.entity_side))

  function start() {
    setForm({ signer_account_id: signerAccounts[0]?.id ?? '', scope_kinds: ['contract'],
      amount_limit: '', valid_from: '2026-12-07', valid_to: '2027-12-06', note: '' })
    setOpen(true)
  }
  async function save() {
    setBusy(true)
    try {
      await api.grantAuthorization({
        entity_id: entity, signer_account_id: form.signer_account_id,
        scope_kinds: form.scope_kinds, amount_limit: form.amount_limit === '' ? null : Number(form.amount_limit),
        valid_from: form.valid_from, valid_to: form.valid_to, note: form.note,
      })
      toast('授权已核准（含可签金额/事项/起止日）', 'success')
      setOpen(false); await load()
    } catch (e: any) { toast(e.message, 'error') } finally { setBusy(false) }
  }
  async function doRevoke() {
    if (!revokeId) return
    setBusy(true)
    try {
      await api.revokeAuthorization(revokeId, revokeReason || '主体管理员撤回授权')
      toast('授权已撤回；其签前不能新签，已签事实保留', 'success')
      setRevokeId(null); setRevokeReason(''); await load()
    } catch (e: any) { toast(e.message, 'error') } finally { setBusy(false) }
  }

  if (err) return <div className="main"><ErrorBox error={{ message: err }} onRetry={load} /></div>

  return (
    <div className="main" style={{ maxWidth: 1180 }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">主体授权管理 · {entity} 方</h1>
          <div className="page-subtitle">
            作为 {entity} 方主体管理员，你核准：主体、授权签署人、可签金额上限与事项、授权起止日；这些是发起签署与逐人签署的授权依据。
            普通经办不能在此核准，也不能自行把自己列为有权代表。
          </div>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={load}>刷新</Button>
          <Button onClick={start}>＋ 核准授权签署人</Button>
        </div>
      </div>

      {!list ? <Spinner label="加载授权…" /> : (
        <div className="card card-pad">
          <div className="card-title">已核准的授权（{list.length}）</div>
          {list.length === 0 && <div className="muted" style={{ fontSize: 13 }}>尚无授权。点击右上角「核准授权签署人」开始。</div>}
          <table className="ops-table">
            <thead><tr><th>签署人</th><th>可签事项</th><th>金额上限</th><th>授权起止日</th><th>状态</th><th>核准人/时间</th><th></th></tr></thead>
            <tbody>
              {list.map((a) => (
                <tr key={a.id}>
                  <td><b>{a.signer_name}</b><br /><code className="mono dim">{a.signer_account_id}</code></td>
                  <td>{(a.scope_kinds || []).join('、')}</td>
                  <td>{a.amount_limit == null ? '不限' : `${a.amount_limit.toLocaleString('en-US')} ${a.amount_currency}`}</td>
                  <td>{a.valid_from} ~ {a.valid_to}</td>
                  <td><Badge tone={a.status === 'active' ? 'green' : 'red'}>{a.status === 'active' ? '有效' : '已撤回'}</Badge></td>
                  <td className="muted">{a.granted_by_name}<br />{fmtTime(a.created_at)}</td>
                  <td>{a.status === 'active' && <Button size="sm" variant="danger" onClick={() => { setRevokeId(a.id); setRevokeReason('') }}>撤回</Button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="card card-pad mt-16">
        <div className="card-title">口径说明</div>
        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12.5, lineHeight: 1.9, color: 'var(--ink-2)' }}>
          <li>可签金额上限用于比对合同冻结正文中的金额变量：高额合同上，仅核准较低金额的代理不能作为必签人发起。</li>
          <li>授权起止日以「推进日历日」判定：签署当天不在授权期则不能签（演示以 2026-12-07 为基准日，D+0）。</li>
          <li>撤回授权：其<b>签前</b>不能再新签；<b>签后</b>才发现当时范围不足，交主体核查、平台停归档并保留事实，不自行认定真假合同。</li>
          <li>本平台不接真实证书、不代用户操作真实签名；授权仅用于本地模拟签署端的权限判定。</li>
        </ul>
      </div>

      <Modal open={open} onClose={() => setOpen(false)} title={`核准授权签署人（${entity} 方）`}
        footer={<><Button variant="ghost" onClick={() => setOpen(false)}>取消</Button>
          <Button onClick={save} disabled={busy}>{busy ? '核准中…' : '核准授权'}</Button></>}>
        <Field label="授权签署人（仅签署人角色，且归属本方）">
          <select value={form.signer_account_id || ''} onChange={(e) => setForm({ ...form, signer_account_id: e.target.value })}>
            {signerAccounts.map((s) => <option key={s.id} value={s.id}>{s.display_name}（{s.username}）</option>)}
          </select>
        </Field>
        <Field label="可签事项">
          <select value={form.scope_kinds?.[0] || 'contract'} onChange={(e) => setForm({ ...form, scope_kinds: [e.target.value] })}>
            <option value="contract">合同签署</option>
            <option value="amendment">合同变更</option>
            <option value="all">全部事项</option>
          </select>
        </Field>
        <div className="grid grid-2" style={{ gap: 10 }}>
          <Field label="可签金额上限（留空=不限）"><input value={form.amount_limit ?? ''} onChange={(e) => setForm({ ...form, amount_limit: e.target.value })} placeholder="如 1000000" /></Field>
          <Field label="币种"><input value="元" disabled /></Field>
        </div>
        <div className="grid grid-2" style={{ gap: 10 }}>
          <Field label="授权起（YYYY-MM-DD）"><input value={form.valid_from || ''} onChange={(e) => setForm({ ...form, valid_from: e.target.value })} /></Field>
          <Field label="授权止（YYYY-MM-DD）"><input value={form.valid_to || ''} onChange={(e) => setForm({ ...form, valid_to: e.target.value })} /></Field>
        </div>
        <Field label="备注"><input value={form.note || ''} onChange={(e) => setForm({ ...form, note: e.target.value })} placeholder="如：仅代表本公司签署本类工程合同" /></Field>
        <div className="field-hint">核准即写入授权表；普通经办不能自行核准或把自己列为有权代表。</div>
      </Modal>

      <Modal open={!!revokeId} onClose={() => setRevokeId(null)} title="撤回签署授权"
        footer={<><Button variant="ghost" onClick={() => setRevokeId(null)}>取消</Button>
          <Button variant="danger" onClick={doRevoke} disabled={busy}>确认撤回</Button></>}>
        <Field label="撤回理由（写入事实）"><textarea rows={3} value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} /></Field>
        <div className="field-hint">撤回后该签署人签前不能新签；已签动作事实保留；签后不足交主体核查。</div>
      </Modal>
    </div>
  )
}
