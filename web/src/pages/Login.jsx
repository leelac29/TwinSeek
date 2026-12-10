import { useState } from 'react'
import { IconAlertCircle, IconStack2 } from '@tabler/icons-react'
import { api } from '../api.js'
import { useTitle } from '../components/Page.jsx'

export default function Login({ onSignedIn }) {
  useTitle('Sign in')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    if (!username || !password) {
      setError('Enter your username and password.')
      return
    }
    setBusy(true)
    setError('')
    try {
      const r = await api.login(username, password)
      onSignedIn(r.user)
    } catch (err) {
      setError(err.message)
      setPassword('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-wrap">
      <form className="login-card" onSubmit={submit} noValidate>
        <div className="brand">
          <div className="brand-mark"><IconStack2 size={18} stroke={1.5} aria-hidden="true" /></div>
          <div className="brand-text">
            <span className="brand-name">Knowledge base</span>
            <span className="brand-sub">Sign in to continue</span>
          </div>
        </div>
        <div className="login-fields">
          <label htmlFor="login-user" className="label">Username</label>
          <input
            id="login-user" className="field login-input" autoComplete="username" autoFocus
            value={username} onChange={(e) => setUsername(e.target.value)} aria-invalid={!!error}
          />
          <label htmlFor="login-pass" className="label">Password</label>
          <input
            id="login-pass" type="password" className="field login-input" autoComplete="current-password"
            value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={!!error}
          />
        </div>
        {error && <p className="field-err" role="alert"><IconAlertCircle size={14} stroke={1.5} aria-hidden="true" />{error}</p>}
        <button type="submit" className="btn btn-pri login-btn" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </main>
  )
}
