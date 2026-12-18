import { useEffect, useMemo, useState } from 'react'
import './App.css'

const API_URL = import.meta.env.VITE_API_URL || '/api'

function App() {
  const [token, setToken] = useState(() => localStorage.getItem('admin_token') || '')
  const [login, setLogin] = useState({ email: '', password: '' })
  const [events, setEvents] = useState([])
  const [selectedEventId, setSelectedEventId] = useState('')
  const [subEvents, setSubEvents] = useState([])
  const [candidates, setCandidates] = useState([])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [eventName, setEventName] = useState('')
  const [subEvent, setSubEvent] = useState({ title: '', job_description: '' })
  const [candidate, setCandidate] = useState({
    name: '',
    email: '',
    phone: '',
    password: '',
    sub_event_id: '',
  })

  const headers = useMemo(
    () => ({
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    }),
    [token],
  )

  async function api(path, options = {}) {
    const response = await fetch(`${API_URL}${path}`, options)
    if (!response.ok) {
      let message = `Request failed (${response.status})`
      try {
        const body = await response.json()
        message = body.detail || message
      } catch {
        // Keep the HTTP status fallback.
      }
      throw new Error(message)
    }
    if (response.status === 204) return null
    return response.json()
  }

  async function loginAdmin(event) {
    event.preventDefault()
    setError('')
    try {
      const body = await api('/auth/admin/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(login),
      })
      localStorage.setItem('admin_token', body.access_token)
      setToken(body.access_token)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function loadEvents() {
    setError('')
    try {
      const result = await api('/events', { headers })
      setEvents(result)
      if (!selectedEventId && result.length) setSelectedEventId(String(result[0].id))
    } catch (requestError) {
      if (requestError.message.toLowerCase().includes('token')) {
        logout()
      }
      setError(requestError.message)
    }
  }

  async function loadEventDetails(eventId) {
    if (!eventId) {
      setSubEvents([])
      setCandidates([])
      return
    }
    try {
      const [roles, people] = await Promise.all([
        api(`/events/${eventId}/sub-events`, { headers }),
        api(`/events/${eventId}/candidates`, { headers }),
      ])
      setSubEvents(roles)
      setCandidates(people)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  useEffect(() => {
    if (!token) return
    fetch(`${API_URL}/events`, { headers })
      .then((response) => response.ok ? response.json() : Promise.reject(new Error('Unable to load events')))
      .then((result) => {
        setEvents(result)
        if (!selectedEventId && result.length) setSelectedEventId(String(result[0].id))
      })
      .catch((requestError) => setError(requestError.message))
  }, [headers, selectedEventId, token])

  useEffect(() => {
    if (!token || !selectedEventId) {
      return
    }
    Promise.all([
      fetch(`${API_URL}/events/${selectedEventId}/sub-events`, { headers }),
      fetch(`${API_URL}/events/${selectedEventId}/candidates`, { headers }),
    ])
      .then(async ([rolesResponse, candidatesResponse]) => {
        if (!rolesResponse.ok || !candidatesResponse.ok) {
          throw new Error('Unable to load event details')
        }
        return [await rolesResponse.json(), await candidatesResponse.json()]
      })
      .then(([roles, people]) => {
        setSubEvents(roles)
        setCandidates(people)
      })
      .catch((requestError) => setError(requestError.message))
  }, [headers, selectedEventId, token])

  function logout() {
    localStorage.removeItem('admin_token')
    setToken('')
    setEvents([])
    setSelectedEventId('')
  }

  async function createEvent(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    try {
      const created = await api('/events', {
        method: 'POST',
        headers,
        body: JSON.stringify({ name: eventName }),
      })
      setEventName('')
      setNotice('Event created.')
      await loadEvents()
      setSelectedEventId(String(created.id))
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function createSubEvent(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    try {
      await api(`/events/${selectedEventId}/sub-events`, {
        method: 'POST',
        headers,
        body: JSON.stringify(subEvent),
      })
      setSubEvent({ title: '', job_description: '' })
      setNotice('Sub-event created.')
      await loadEventDetails(selectedEventId)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function createCandidate(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    try {
      const payload = {
        ...candidate,
        sub_event_id: candidate.sub_event_id ? Number(candidate.sub_event_id) : null,
      }
      const created = await api(`/events/${selectedEventId}/candidates`, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload),
      })
      setCandidate({ name: '', email: '', phone: '', password: '', sub_event_id: '' })
      setNotice(`Candidate created. Interview ID: ${created.interview_id}`)
      await loadEventDetails(selectedEventId)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function uploadResume(candidateId, file) {
    if (!file) return
    setError('')
    setNotice('')
    try {
      const form = new FormData()
      form.append('resume', file)
      const result = await api(`/candidates/${candidateId}/resume`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: form,
      })
      setNotice(`Resume processed. Skills: ${result.skills.join(', ') || 'None detected'}`)
      await loadEventDetails(selectedEventId)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  if (!token) {
    return (
      <main className="login-page">
        <section className="login-card">
          <div className="brand-mark">AI</div>
          <p className="eyebrow">Admin portal</p>
          <h1>AI Interview Portal</h1>
          <p className="muted">Sign in to manage events and candidates.</p>
          {error && <div className="alert error">{error}</div>}
          <form onSubmit={loginAdmin}>
            <label>
              Email
              <input
                type="email"
                value={login.email}
                onChange={(event) => setLogin({ ...login, email: event.target.value })}
                required
              />
            </label>
            <label>
              Password
              <input
                type="password"
                value={login.password}
                onChange={(event) => setLogin({ ...login, password: event.target.value })}
                required
              />
            </label>
            <button className="primary" type="submit">Sign in</button>
          </form>
        </section>
      </main>
    )
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div>
          <div className="brand"><span className="brand-mark">AI</span> Interview</div>
          <nav>
            <button className="nav-item active" type="button">Events</button>
          </nav>
        </div>
        <button className="logout" type="button" onClick={logout}>Sign out</button>
      </aside>

      <main className="workspace">
        <header className="topbar">
          <div>
            <p className="eyebrow">Admin workspace</p>
            <h1>Events</h1>
          </div>
        </header>

        {(error || notice) && (
          <div className={`alert ${error ? 'error' : 'success'}`}>
            {error || notice}
          </div>
        )}

        <section className="control-row">
          <label className="event-select">
            Active event
            <select
              value={selectedEventId}
              onChange={(event) => setSelectedEventId(event.target.value)}
            >
              <option value="">Select an event</option>
              {events.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </select>
          </label>
          <form className="inline-form" onSubmit={createEvent}>
            <input
              value={eventName}
              onChange={(event) => setEventName(event.target.value)}
              placeholder="New event name"
              required
            />
            <button className="primary" type="submit">Create event</button>
          </form>
        </section>

        {selectedEventId && (
          <div className="dashboard-grid">
            <section className="panel">
              <div className="panel-header">
                <div>
                  <p className="eyebrow">Roles</p>
                  <h2>Sub-events</h2>
                </div>
                <span className="count">{subEvents.length}</span>
              </div>
              <form className="stacked-form" onSubmit={createSubEvent}>
                <input
                  value={subEvent.title}
                  onChange={(event) => setSubEvent({ ...subEvent, title: event.target.value })}
                  placeholder="Role title"
                  required
                />
                <textarea
                  value={subEvent.job_description}
                  onChange={(event) => setSubEvent({ ...subEvent, job_description: event.target.value })}
                  placeholder="Job description"
                  rows="4"
                  required
                />
                <button className="secondary" type="submit">Add sub-event</button>
              </form>
              <div className="list">
                {subEvents.map((role) => (
                  <article className="list-item" key={role.id}>
                    <strong>{role.title}</strong>
                    <p>{role.job_description}</p>
                  </article>
                ))}
                {!subEvents.length && <p className="empty">No sub-events yet.</p>}
              </div>
            </section>

            <section className="panel">
              <div className="panel-header">
                <div>
                  <p className="eyebrow">Talent</p>
                  <h2>Candidates</h2>
                </div>
                <span className="count">{candidates.length}</span>
              </div>
              <form className="stacked-form candidate-form" onSubmit={createCandidate}>
                <input
                  value={candidate.name}
                  onChange={(event) => setCandidate({ ...candidate, name: event.target.value })}
                  placeholder="Candidate name"
                  required
                />
                <input
                  type="email"
                  value={candidate.email}
                  onChange={(event) => setCandidate({ ...candidate, email: event.target.value })}
                  placeholder="Email"
                  required
                />
                <input
                  value={candidate.phone}
                  onChange={(event) => setCandidate({ ...candidate, phone: event.target.value })}
                  placeholder="Phone"
                />
                <input
                  type="password"
                  value={candidate.password}
                  onChange={(event) => setCandidate({ ...candidate, password: event.target.value })}
                  placeholder="Candidate password"
                  required
                />
                <select
                  value={candidate.sub_event_id}
                  onChange={(event) => setCandidate({ ...candidate, sub_event_id: event.target.value })}
                >
                  <option value="">Assign sub-event later</option>
                  {subEvents.map((role) => (
                    <option key={role.id} value={role.id}>{role.title}</option>
                  ))}
                </select>
                <button className="secondary" type="submit">Add candidate</button>
              </form>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Status</th>
                      <th>Skills</th>
                      <th>Resume</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candidates.map((person) => (
                      <tr key={person.id}>
                        <td>
                          <strong>{person.name}</strong>
                          <small>{person.email}</small>
                        </td>
                        <td><span className="status">{person.status}</span></td>
                        <td>{person.skills?.length ? person.skills.join(', ') : '—'}</td>
                        <td>
                          <label className="upload-button">
                            {person.resume_path ? 'Replace resume' : 'Upload resume'}
                            <input
                              type="file"
                              accept=".pdf,.docx"
                              onChange={(event) => uploadResume(person.id, event.target.files[0])}
                            />
                          </label>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!candidates.length && <p className="empty table-empty">No candidates yet.</p>}
              </div>
            </section>
          </div>
        )}
      </main>
    </div>
  )
}

export default App
