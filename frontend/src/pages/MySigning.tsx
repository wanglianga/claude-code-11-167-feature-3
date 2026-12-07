import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Empty, ErrorBox, Spinner } from '../components/ui'
import { SIGN_STATUS_LABEL } from '../protocol'

/** 授权签署人的"我的待签"：列出本人被核准列入的全部签署流程，进入逐人确认后签署。 */
export default function MySigning() {
  const { account } = useAuth()
  const nav = useNavigate()
  const [rows, setRows] = useState<any[] | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.mySigningQueue()
      setRows(r.items)
      setErr(null)
    } catch (e: any) { setErr(e.message) }
  }, [])
  useEffect(() => { void load() }, [load])

  if (err) return <div className="main"><ErrorBox error={{ message: err }} onRetry={load} /></div>
  if (!rows) return <div className="main"><Spinner label="加载我的待签…" /></div>

  const pending = rows.filter((x) => x.me_status !== 'signed' && x.process_status === 'open')
  const others = rows.filter((x) => x.me_status === 'signed' || x.process_status !== 'open')

  return (
    <div className="main" style={{ maxWidth: 1100 }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">✍️ 我的待签 · {account?.display_name}</h1>
          <div className="page-subtitle">
            你是被主体管理员核准列入签署流程的授权签署人。签署只能在「本人逐人确认冻结全文」后由本地模拟签署端完成；
            只收到提醒、只输入姓名或只下载文书都不算签署。下方只列你本人被核准的流程。
          </div>
        </div>
        <div className="page-actions"><Button variant="secondary" onClick={load}>刷新</Button></div>
      </div>

      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div className="card-title">待我签署（{pending.length}）</div>
        {pending.length === 0 && <Empty text="当前没有待你签署的流程" hint="当经办按双方已接受稿发起签署并把你列入必签人时，这里会出现。" />}
        {pending.map((x) => (
          <div key={x.process_id} className="pkg-card">
            <div className="pkg-head">
              <Badge tone={x.org_mode === 'joint' ? 'purple' : 'cyan'}>{x.org_mode === 'joint' ? '追加签署本' : '独立同文副本'}</Badge>
              <b>{x.process_code}</b>
              <Badge tone={x.can_sign_now ? 'green' : 'amber'}>{x.can_sign_now ? '现在可签' : '尚不可签'}</Badge>
              <span className="muted" style={{ fontSize: 11.5, marginLeft: 'auto' }}>{x.contract_title}</span>
            </div>
            <div className="pkg-stats">
              <Badge tone="gray">第{x.sign_order}序 · {x.entity_id}方</Badge>
              <Badge tone="gray">最早可签日 D+{x.available_day}</Badge>
              <Badge tone="gray">已签 {x.signed_count}/{x.required_count}</Badge>
              <Badge tone="gray">冻结摘要 {x.frozen_hash.slice(0, 12)}…</Badge>
            </div>
            <div className="flex gap-8 wrap">
              <Button size="sm" variant="primary" onClick={() => nav(`/signing/${x.process_id}`)}>
                打开签署办理（逐人确认全文）
              </Button>
            </div>
          </div>
        ))}
      </div>

      {others.length > 0 && (
        <div className="card card-pad">
          <div className="card-title">我已签署 / 已结束的流程（{others.length}）</div>
          <table className="ops-table">
            <thead><tr><th>流程编号</th><th>合同</th><th>组织</th><th>我的状态</th><th>流程状态</th></tr></thead>
            <tbody>
              {others.map((x) => (
                <tr key={x.process_id}>
                  <td><button className="btn-link" onClick={() => nav(`/signing/${x.process_id}`)}>{x.process_code}</button></td>
                  <td>{x.contract_title}</td>
                  <td>{x.org_mode === 'joint' ? '追加' : '独立副本'}</td>
                  <td><Badge tone={x.me_status === 'signed' ? 'green' : 'gray'}>{x.me_status === 'signed' ? '已签' : x.me_status}</Badge></td>
                  <td><Badge tone={x.process_status === 'completed' ? 'green' : x.process_status === 'blocked' ? 'red' : 'gray'}>{SIGN_STATUS_LABEL[x.process_status] || x.process_status}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
