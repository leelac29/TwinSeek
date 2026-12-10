import { useEffect, useState } from 'react'
import { Link, Route, Routes } from 'react-router-dom'
import { StatusProvider } from './status.jsx'
import { api, SIGNED_OUT_EVENT } from './api.js'
import Sidebar from './components/Sidebar.jsx'
import { PageHeader, useTitle } from './components/Page.jsx'
import Ask from './pages/Ask.jsx'
import Documents from './pages/Documents.jsx'
import DocumentDetail from './pages/DocumentDetail.jsx'
import Settings from './pages/Settings.jsx'
import Login from './pages/Login.jsx'

function NotFound() {
  useTitle('Not found')
  return (
    <main className="sheet">
      <PageHeader title="Page not found" sub="This address doesn't match a screen in the knowledge base." />
      <div className="pad-block">
        <Link className="btn btn-sec" to="/">Go to Ask</Link>
      </div>
    </main>
  )
}

export default function App() {
  // undefined: still checking the session; null: signed out; string: the signed-in user.
  const [user, setUser] = useState(undefined)

  useEffect(() => {
    api.me().then((r) => setUser(r.user || null), () => setUser(null))
    const onSignedOut = () => setUser(null)
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut)
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut)
  }, [])

  const signOut = async () => {
    try { await api.logout() } catch { /* signed out either way */ }
    // A full reload clears the conversation and documents held in memory.
    window.location.assign('/')
  }

  if (user === undefined) return null
  if (user === null) return <Login onSignedIn={setUser} />

  return (
    <StatusProvider>
      <div className="app">
        <Sidebar user={user} onSignOut={signOut} />
        <Routes>
          <Route path="/" element={<Ask />} />
          <Route path="/documents" element={<Documents />} />
          <Route path="/documents/:name" element={<DocumentDetail />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </div>
    </StatusProvider>
  )
}
