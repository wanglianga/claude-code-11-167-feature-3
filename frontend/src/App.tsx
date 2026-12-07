import { NavLink, Navigate, Route, Routes, useNavigate, useParams } from 'react-router-dom'
import { useAuth } from './auth'
import { ROLE_LABEL } from './protocol'
import { Button } from './components/ui'
import Login from './pages/Login'
import Contracts from './pages/Contracts'
import Editor from './pages/Editor'
import ReviewPage from './pages/Review'
import Inbox from './pages/Inbox'
import ComparePage from './pages/Compare'
import FinalPage from './pages/Final'
import DemoPage from './pages/Demo'
import SigningProcess from './pages/SigningProcess'
import Authorizations from './pages/Authorizations'
import MySigning from './pages/MySigning'
import { Spinner } from './components/ui'

function TopBar() {
  const { account, logout } = useAuth()
  const nav = useNavigate()
  if (!account) return null
  const initial = account.display_name.slice(0, 1)
  const isSigner = account.role === 'signer'
  return (
    <header className="topbar">
      <div className="brand" onClick={() => nav('/')} style={{ cursor: 'pointer' }}>
        <span className="brand-logo">🏗️</span>
        <span>
          建设企业合同条款协商平台
          <small>稳定条款 · 显式引用 · 双规范文书交换 · 合同签署办理 · 本地模拟</small>
        </span>
      </div>
      <nav className="topnav">
        {isSigner ? (
          <NavLink to="/my-signing" className={({ isActive }) => (isActive ? 'active' : '')}>我的待签</NavLink>
        ) : (
          <>
            <NavLink to="/" end className={({ isActive }) => (isActive ? 'active' : '')}>合同工作台</NavLink>
            {account.role === 'entity_admin' && (
              <NavLink to="/authorizations" className={({ isActive }) => (isActive ? 'active' : '')}>主体授权</NavLink>
            )}
            <NavLink to="/demo" className={({ isActive }) => (isActive ? 'active' : '')}>演示与自检</NavLink>
          </>
        )}
      </nav>
      <div className="account-chip">
        <span className="avatar">{initial}</span>
        <span className="acct-meta">
          <span className="acct-name">{account.display_name}</span>
          <span className="acct-role">{ROLE_LABEL[account.role]}{account.entity_side ? ` · ${account.entity_side}方` : ''} · {account.username}</span>
        </span>
        <button className="icon-btn" title="切换测试账号 / 退出登录" onClick={() => { logout(); nav('/') }}>切换</button>
      </div>
    </header>
  )
}

function InternalOnly({ children }: { children: React.ReactNode }) {
  const { account } = useAuth()
  const { cid } = useParams()
  const navigate = useNavigate()
  if (account?.role === 'counterparty') {
    return (
      <div className="main">
        <div className="role-notice">
          <h2>对方模拟账号请使用「对方收件模拟端」</h2>
          <p className="muted">起草、法务私域与内部审核是我方（建设企业）工作区；对方账号只能在收件端核验文书、回稿、接受或拒绝。</p>
          <div style={{ marginTop: 16 }}>
            <Button onClick={() => navigate(`/contract/${cid}/inbox`)}>前往对方收件模拟端</Button>
          </div>
        </div>
      </div>
    )
  }
  if (account?.role === 'signer') {
    return (
      <div className="main">
        <div className="role-notice">
          <h2>授权签署人请使用「我的待签」</h2>
          <p className="muted">签署人不能进入内部起草与审核工作区；请到「我的待签」按主体管理员核准的授权逐人确认冻结全文后签署。</p>
          <div style={{ marginTop: 16 }}>
            <Button onClick={() => navigate('/my-signing')}>前往我的待签</Button>
          </div>
        </div>
      </div>
    )
  }
  return <>{children}</>
}

export default function App() {
  const { account, loading } = useAuth()
  if (loading) return <div className="login-wrap"><Spinner label="正在加载平台…" /></div>
  if (!account) return <Login />
  return (
    <div className="app-shell">
      <TopBar />
      <Routes>
        <Route path="/" element={<Contracts />} />
        <Route path="/my-signing" element={<MySigning />} />
        <Route path="/authorizations" element={<Authorizations />} />
        <Route path="/signing/:pid" element={<SigningProcess />} />
        <Route path="/demo" element={<DemoPage />} />
        <Route path="/contract/:cid/edit" element={<InternalOnly><Editor /></InternalOnly>} />
        <Route path="/contract/:cid/review" element={<InternalOnly><ReviewPage /></InternalOnly>} />
        <Route path="/contract/:cid/signing" element={<SigningProcess />} />
        <Route path="/contract/:cid/inbox" element={<Inbox />} />
        <Route path="/contract/:cid/compare" element={<ComparePage />} />
        <Route path="/contract/:cid/final" element={<FinalPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <div className="footer-note">
        本平台为课程/评测用本地模拟系统：合同条款与商业约定均为虚构，不推断真实法律效力；合同签署由本地模拟签署端完成，
        不接真实证书、不代用户操作真实签名。数据保存在本机 SQLite。
      </div>
    </div>
  )
}
