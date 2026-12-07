import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { toast } from '../components/Toast'
import { Badge, Button, Spinner } from '../components/ui'
import type { ScenarioEntry, VerifyReport } from '../types'

const SCENARIO_META: { key: string; title: string; desc: string; contractPath?: string }[] = [
  { key: 'scale_paths', title: '百条规模 · 双路字数 · 真实包回读', desc: '100 条每条 100 字；整稿初稿 10000 + 五轮各 10000 = 60000；增量初稿 10000 + 五轮改文 1000 = 11000；清基线后补 10000 整稿。' },
  { key: 'story_definition_swap', title: '演示1 偷换交付日定义', desc: '对方只改违约期限 15→30，同包偷换 delivery_date 2027-06-30→2027-09-30 与定义条款；同屏显示内容差异、变量使用位置与 cl_breach/cl_accept→cl_def 受影响引用；多操作原子性反例。' },
  { key: 'delete_definition', title: '演示2 删除被引用定义', desc: '删除 cl_def 后立即报 ≥2 处 E_DANGLING_REF，发送被 INTEGRITY_BLOCKED；改写引用解决后重新审核批准才发送成功，回读无悬空。' },
  { key: 'insert_old_position', title: '演示3 插条后旧位置回稿', desc: '中间插入新条导致序号重排与引用标签变化；对方基于插条前旧整稿改“旧第4条”（稳定 id ip_c4，现第5条）；稳定身份三方合并保留插条且改动落对条款。' },
  { key: 'concurrent_issuance', title: '演示4 两人同时出正式版本', desc: '经办与批准人两个会话持同一代次并发发送；BEGIN IMMEDIATE + work_revision 乐观锁保证恰好一个成功、另一个 409 WORK_REVISION_CONFLICT，只产生一份发包事实。' },
  { key: 'leak_check', title: '演示5 内部备注泄露尝试', desc: '写入含 LEAK-MARKER 的法务私域备注；以对方账号扫描合同详情、列表、全部包载荷、原始包行、快照行与时间线，零命中；越权写法务/改条款/批准均 403。' },
  { key: 'accept_then_change', title: '演示6 同稿接受→一方再改→重置→还原→再定稿', desc: '双方接受同一 H1 进入待定稿；下载不产生接受；旧接受可还原 15 日旧稿；对方改变量后状态退回协商、旧接受被取代但事实保留；重新收敛后定稿并绑定新接受。' },
  { key: 'withdraw_exit', title: '补充 撤回与退出', desc: '未齐接受可撤回提案，已发送事实与对方回应保留，已撤回包不能被应用；任一方可退出，合同 terminated 后写操作被冻结。' },
  { key: 'signing_flow', title: '签署① 主体授权/冻结全文/双组织齐备/代理金额', desc: '主体管理员核准授权（经办不能自列）；冻结双方同哈希接受稿全文后，A第0/B第1/C可第0或第5（须等前序取第5）追加签署本于第5日齐，独立副本C第0/A第1/B第2日于第2日齐并保留全部副本；代理仅低额授权被拒、重复回执幂等、未知回执按动作号查。' },
  { key: 'signing_anomalies', title: '签署② 撤权/范围不足/副本混版/取消/改字另开', desc: '签前撤权不能新签、签后范围不足停归档交核查、独立副本混版单列不合格并重签且他人已签不删、取消后旧页不能签、改一字另建文本重开新流程原签不迁移。' },
  { key: 'signing_scale', title: '签署③ 100KB 冻结正文与 300KB 副本计量', desc: '1000条×100字=100000字冻结正文；独立副本三份各100000字共重复300000字，签署记录另计；追加最终一本文书100000字。' },
]

export default function DemoPage() {
  const nav = useNavigate()
  const [report, setReport] = useState<VerifyReport | null>(null)
  const [running, setRunning] = useState(false)
  const [single, setSingle] = useState<Record<string, any>>({})
  const [runningKey, setRunningKey] = useState<string | null>(null)
  const [openKeys, setOpenKeys] = useState<Record<string, boolean>>({})

  async function runAll() {
    setRunning(true); setReport(null)
    try {
      const r = await api.demoVerify() as VerifyReport
      setReport(r)
      toast(`自检完成：${r.passed_checks}/${r.total_checks} 项通过`, r.ok ? 'success' : 'error', 6000)
    } catch (e: any) { toast(e.message, 'error') } finally { setRunning(false) }
  }

  async function runOne(key: string) {
    setRunningKey(key)
    try {
      const r = await api.demoScenario(key)
      setSingle((m) => ({ ...m, [key]: r }))
      setOpenKeys((m) => ({ ...m, [key]: true }))
      toast(`${key}：${r.ok ? '全部检查通过' : '存在失败'}`, r.ok ? 'success' : 'error', 6000)
    } catch (e: any) { toast(e.message, 'error') } finally { setRunningKey(null) }
  }

  const scenarioByKey = new Map((report?.scenarios ?? []).map((s) => [s.key, s]))
  const metrics = report?.metrics

  return (
    <div className="main" style={{ maxWidth: 1280 }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">演示剧场与协议自检</h1>
          <div className="page-subtitle">
            所有场景都由后端真实执行（真实生成协议包、回读重建、落 SQLite 事实、并发线程与 HTTP 外部视角）。
            「运行全部自检」会重置并重建全部演示合同（不影响你手工创建的合同与种子示范合同）。
          </div>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={() => nav('/')}>返回工作台</Button>
          <Button onClick={runAll} disabled={running}>{running ? '正在执行 100 项检查…' : '🚀 运行全部自检（100 项）'}</Button>
        </div>
      </div>

      {running && <div className="card card-pad"><Spinner label="正在运行双路规模计量与全部场景（约数秒）…" /></div>}

      {report && (
        <>
          <div className={cnBanner(report.ok)} style={{ marginBottom: 16 }}>
            <div style={{ fontSize: 22 }}>{report.ok ? '✅' : '❌'}</div>
            <div>
              <b style={{ fontSize: 16 }}>总体结果：{report.ok ? 'ALL CHECKS PASSED' : '存在失败项'}</b>
              <div className="muted" style={{ fontSize: 12.5 }}>{report.passed_checks}/{report.total_checks} 项检查通过 · {report.started_at} → {report.finished_at}</div>
            </div>
          </div>

          {metrics && (
            <div className="stat-cards" style={{ gridTemplateColumns: 'repeat(4,1fr)' }}>
              <Metric value="60000" label="整稿路径累计正文字数（初稿10000+五轮×10000）" ok={metrics.full_path?.total_document_text_chars === 60000} />
              <Metric value="11000" label="增量路径内容字数（初稿10000+五轮改文1000）" ok={metrics.delta_path?.total_content_text_chars === 11000} />
              <Metric value="1000" label="五轮变更包实际携带改文字数（5×2×100）" ok={metrics.delta_path?.changed_text_total === 1000} />
              <Metric value="10000" label="基线清除后补送完整稿字数（回读通过）" ok={metrics.baseline_recovery?.supplement_full_chars === 10000 && metrics.baseline_recovery?.delta_after_supplement_ok} />
            </div>
          )}

          <div className="card card-pad" style={{ marginBottom: 16 }}>
            <div className="card-title">自检场景结果（点击展开每项检查与明细）</div>
            {report.scenarios.map((s) => (
              <ScenarioBlock key={s.key} s={s} open={!!openKeys[s.key]} onToggle={() => setOpenKeys((m) => ({ ...m, [s.key]: !m[s.key] }))}
                onOpenContract={(cid) => nav(`/contract/${cid}/inbox`)} />
            ))}
          </div>
        </>
      )}

      <div className="card card-pad">
        <div className="card-title">按场景逐个执行（会重建该场景合同）</div>
        <div className="grid gap-12">
          {SCENARIO_META.map((m) => {
            const s: ScenarioEntry | undefined = scenarioByKey.get(m.key) || single[m.key]
            const isRunning = runningKey === m.key
            return (
              <div key={m.key} className="scenario-card" style={{ marginBottom: 0 }}>
                <div className="scenario-head" style={{ cursor: 'default' }}>
                  <span style={{ fontSize: 18 }}>{m.key === 'scale_paths' ? '📏' : '🎬'}</span>
                  <div style={{ flex: 1 }}>
                    <div className="scenario-title">{m.title}</div>
                    <div className="muted" style={{ fontSize: 12, fontWeight: 400, marginTop: 2 }}>{m.desc}</div>
                  </div>
                  {s && <Badge tone={s.ok ? 'green' : 'red'}>{s.ok ? `${s.checks.filter((c) => c.ok).length}/${s.checks.length} 通过` : '失败'}</Badge>}
                  <Button size="sm" variant="secondary" onClick={() => runOne(m.key)} disabled={isRunning}>{isRunning ? '执行中…' : '执行此场景'}</Button>
                </div>
                {s && (openKeys[m.key] || !!single[m.key]) && (
                  <div>
                    {s.error && <div className="check-row"><span className="check-icon check-fail">!</span><div><b>场景异常：{s.error.type}: {s.error.message}</b><div className="check-detail">{s.error.trace?.slice(-800)}</div></div></div>}
                    {s.checks.map((c, i) => (
                      <div key={i} className="check-row">
                        <span className={cnCheck(c.ok)}>{c.ok ? '✓' : '×'}</span>
                        <div style={{ flex: 1 }}>
                          <div>{c.name}</div>
                          {!c.ok && c.detail !== '' && <div className="check-detail">{safeJson(c.detail)}</div>}
                          {c.ok && c.detail && typeof c.detail === 'object' && <details><summary className="check-detail" style={{ cursor: 'pointer' }}>查看明细</summary><div className="check-detail">{safeJson(c.detail)}</div></details>}
                        </div>
                      </div>
                    ))}
                    {s.result?.contract_id && (
                      <div className="check-row">
                        <span className="check-icon check-ok">→</span>
                        <div><Button size="sm" variant="primary" onClick={() => nav(`/contract/${s.result.contract_id}/inbox`)}>打开该演示合同（对方收件端）</Button>
                          {' '}<Button size="sm" variant="secondary" onClick={() => nav(`/contract/${s.result.contract_id}/edit`)}>编辑页</Button>
                          {' '}<Button size="sm" variant="secondary" onClick={() => nav(`/contract/${s.result.contract_id}/signing`)}>签署办理</Button>
                          {' '}<Button size="sm" variant="secondary" onClick={() => nav(`/contract/${s.result.contract_id}/final`)}>定稿/还原</Button>
                          {s.result?.joint_process && <>{' '}<Button size="sm" variant="primary" onClick={() => nav(`/signing/${s.result.joint_process}`)}>打开追加签署流程</Button></>}
                          {s.result?.separate_process && <>{' '}<Button size="sm" variant="secondary" onClick={() => nav(`/signing/${s.result.separate_process}`)}>打开独立副本流程</Button></>}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>

      <div className="card card-pad mt-16">
        <div className="card-title">命令行验证</div>
        <p style={{ fontSize: 13, lineHeight: 1.9, color: 'var(--ink-2)' }}>
          后端进程内电池：<code className="mono">cd backend &amp;&amp; .venv/bin/python -m app.verifier</code>（当前应为 100/100）<br />
          HTTP 端到端（含真实外部视角泄露扫描）：先启动 <code className="mono">.venv/bin/uvicorn app.main:app --port 8000</code>，再运行
          <code className="mono"> python scripts/verify_http.py</code>（当前 25/25）。<br />
          Docker 一键：<code className="mono">docker compose up --build</code>，访问 http://localhost:8000 。
        </p>
      </div>
    </div>
  )
}

function cnBanner(ok: boolean) {
  return `readiness-banner ${ok ? 'readiness-ready' : 'readiness-pending'}`
}
function cnCheck(ok: boolean) {
  return `check-icon ${ok ? 'check-ok' : 'check-fail'}`
}
function safeJson(x: any): string {
  try { return JSON.stringify(x, null, 1).slice(0, 2200) } catch { return String(x) }
}

function Metric({ value, label, ok }: { value: string; label: string; ok: boolean }) {
  return (
    <div className="stat-card metric-card" style={{ borderColor: ok ? '#bbf7d0' : '#f0c4c4' }}>
      <div className="metric-value" style={{ color: ok ? 'var(--green)' : 'var(--red)' }}>{value}</div>
      <div className="metric-label">{label}</div>
      <div style={{ marginTop: 6 }}><Badge tone={ok ? 'green' : 'red'}>{ok ? '核验一致' : '不一致'}</Badge></div>
    </div>
  )
}

function ScenarioBlock({ s, open, onToggle, onOpenContract }: { s: ScenarioEntry; open: boolean; onToggle: () => void; onOpenContract: (cid: string) => void }) {
  const meta = SCENARIO_META.find((m) => m.key === s.key)
  const cid = s.result?.contract_id as string | undefined
  return (
    <div className="scenario-card">
      <button className="scenario-head" onClick={onToggle}>
        <span className={cnCheck(s.ok)} style={{ position: 'static', width: 22, height: 22 }}>{s.ok ? '✓' : '×'}</span>
        <span className="scenario-title">{meta?.title || s.title}</span>
        <Badge tone={s.ok ? 'green' : 'red'}>{s.checks.filter((c) => c.ok).length}/{s.checks.length}</Badge>
        <span style={{ color: 'var(--ink-3)' }}>{open ? '▲' : '▼'}</span>
      </button>
      {open && (
        <div>
          {s.error && <div className="check-row"><span className="check-icon check-fail">!</span><div><b>场景异常：{s.error.type}: {s.error.message}</b><div className="check-detail">{s.error.trace?.slice(-1200)}</div></div></div>}
          {s.checks.map((c, i) => (
            <div key={i} className="check-row">
              <span className={cnCheck(c.ok)}>{c.ok ? '✓' : '×'}</span>
              <div style={{ flex: 1 }}>
                <div>{c.name}</div>
                {!c.ok && <div className="check-detail">{safeJson(c.detail)}</div>}
                {c.ok && c.detail && typeof c.detail === 'object' && (
                  <details><summary className="check-detail" style={{ cursor: 'pointer' }}>明细</summary><div className="check-detail">{safeJson(c.detail)}</div></details>
                )}
              </div>
            </div>
          ))}
          {cid && <div className="check-row"><span className="check-icon check-ok">→</span>
            <div><Button size="sm" variant="primary" onClick={() => onOpenContract(cid)}>打开演示合同收件端 →</Button></div>
          </div>}
        </div>
      )}
    </div>
  )
}
