import { NavLink } from 'react-router-dom'
import { IconAdjustmentsHorizontal, IconFiles, IconLogout, IconMessageCircle, IconStack2, IconUser } from '@tabler/icons-react'
import { useStatus } from '../status.jsx'
import { plural } from '../format.js'

export default function Sidebar({ user, onSignOut }) {
  const { status, error } = useStatus()
  const running = status?.job?.state === 'running'
  let label = 'Index ready'
  if (error) label = 'Server not reachable'
  else if (!status) label = 'Connecting'
  else if (running) label = 'Indexing'
  else if (status.documents === 0) label = 'Index empty'

  return (
    <nav aria-label="Main" className="side">
      <div className="brand">
        <div className="brand-mark"><IconStack2 size={18} stroke={1.5} aria-hidden="true" /></div>
        <div className="brand-text">
          <span className="brand-name">{status?.kb_name ?? 'Knowledge base'}</span>
          <span className="brand-sub">Knowledge base</span>
        </div>
      </div>
      <div className="nav-list">
        <NavLink to="/" end className="nav-item">
          <IconMessageCircle size={18} stroke={1.5} aria-hidden="true" />Ask
        </NavLink>
        <NavLink to="/documents" className="nav-item">
          <IconFiles size={18} stroke={1.5} aria-hidden="true" />Documents
          <span className="nav-count">{status ? status.documents : ''}</span>
        </NavLink>
        <NavLink to="/settings" className="nav-item">
          <IconAdjustmentsHorizontal size={18} stroke={1.5} aria-hidden="true" />Settings
        </NavLink>
      </div>
      <div className="side-status" role="status">
        <div className="side-status-row">
          <span aria-hidden="true" className={'dot' + (running || !status ? ' pulse' : '') + (error ? ' dot-err' : '') + (status && !status.documents && !error ? ' dot-off' : '')} />
          {label}
        </div>
        {status && (
          <>
            <span className="side-meta">{plural(status.passages, 'passage')} from {plural(status.documents, 'document')}</span>
            <span className="side-meta mono">{status.embedding_model}</span>
          </>
        )}
      </div>
      <div className="side-user">
        <span className="side-user-name"><IconUser size={16} stroke={1.5} aria-hidden="true" />{user}</span>
        <button type="button" className="btn btn-ghost btn-xs" onClick={onSignOut}>
          <IconLogout size={14} stroke={1.5} aria-hidden="true" />Sign out
        </button>
      </div>
    </nav>
  )
}
