import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'

const API_URL = import.meta.env.VITE_API_URL || '/api'
const CANDIDATE_STATUS_LABELS = {
  pending: 'Pending',
  resume_processed: 'Resume processed',
  shortlisted: 'Shortlisted for interview',
  not_shortlisted: 'Not shortlisted',
}

/**
 * @typedef {object} EditDraft
 * @property {string} [name]
 * @property {string} [title]
 * @property {string} [job_description]
 * @property {string} [email]
 * @property {string} [phone]
 * @property {string} [sub_event_id]
 * @property {string} [password]
 */

function Toast({ toast, onDismiss }) {
  if (!toast) return null

  return (
    <div className={`toast ${toast.type}`} role={toast.type === 'error' ? 'alert' : 'status'}>
      <span>{toast.message}</span>
      <button type="button" aria-label="Dismiss notification" onClick={onDismiss}>
        ×
      </button>
    </div>
  )
}

function CandidateInterview({ token, interviewId, onSignOut }) {
  const [phase, setPhase] = useState('rules')
  const [question, setQuestion] = useState(null)
  const [answer, setAnswer] = useState('')
  const [history, setHistory] = useState([])
  const [remainingSeconds, setRemainingSeconds] = useState(60)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [finalStatus, setFinalStatus] = useState('')
  const expiredQuestionId = useRef(null)
  const speechSupported = typeof window !== 'undefined' && 'speechSynthesis' in window

  const request = useCallback(
    async (path, options = {}) => {
      const response = await fetch(`${API_URL}${path}`, {
        ...options,
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
          ...options.headers,
        },
      })
      if (!response.ok) {
        let message = `Request failed (${response.status})`
        try {
          const body = await response.json()
          if (typeof body.detail === 'string') message = body.detail
        } catch {
          message = 'Please try again.'
        }
        throw new Error(message)
      }
      if (response.status === 204) return null
      return response.json()
    },
    [token],
  )

  const showQuestion = useCallback((nextQuestion, completedStatus = 'completed') => {
    setAnswer('')
    setError('')
    if (!nextQuestion) {
      setQuestion(null)
      setFinalStatus(completedStatus || 'completed')
      setPhase('finished')
      return
    }
    setQuestion(nextQuestion)
    setRemainingSeconds(
      Math.max(0, Math.ceil((Date.parse(nextQuestion.deadline_at) - Date.now()) / 1000)),
    )
    setPhase('interview')
  }, [])

  const loadHistory = useCallback(async () => {
    const result = await request(`/interviews/${encodeURIComponent(interviewId)}/history`)
    setHistory(result)
  }, [interviewId, request])

  const fetchNextQuestion = useCallback(async () => {
    const nextQuestion = await request(
      `/interviews/${encodeURIComponent(interviewId)}/next-question`,
    )
    showQuestion(nextQuestion)
    await loadHistory()
  }, [interviewId, loadHistory, request, showQuestion])

  useEffect(() => {
    if (phase !== 'interview' || !question) return undefined

    const updateTimer = () => {
      const seconds = Math.max(0, Math.ceil((Date.parse(question.deadline_at) - Date.now()) / 1000))
      setRemainingSeconds(seconds)
      if (seconds === 0 && expiredQuestionId.current !== question.id) {
        expiredQuestionId.current = question.id
        setBusy(true)
        setError('Time expired. Moving to the next question.')
        void fetchNextQuestion()
          .catch((requestError) => setError(requestError.message))
          .finally(() => setBusy(false))
      }
    }

    const intervalId = window.setInterval(updateTimer, 250)
    return () => window.clearInterval(intervalId)
  }, [fetchNextQuestion, phase, question])

  async function startInterview() {
    setBusy(true)
    setError('')
    try {
      const result = await request(`/interviews/${encodeURIComponent(interviewId)}/start`, {
        method: 'POST',
      })
      showQuestion(result.question, result.final_status)
      await loadHistory()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  async function submitAnswer(event) {
    event.preventDefault()
    if (!question || !answer.trim() || busy) return

    setBusy(true)
    setError('')
    try {
      await request(`/interviews/${encodeURIComponent(interviewId)}/answer`, {
        method: 'POST',
        body: JSON.stringify({
          question_id: question.id,
          text: answer.trim(),
        }),
      })
      await fetchNextQuestion()
    } catch (requestError) {
      if (requestError.message.toLowerCase().includes('time expired')) {
        setError('Time expired. Moving to the next question.')
        try {
          await fetchNextQuestion()
        } catch (nextError) {
          setError(nextError.message)
        }
      } else {
        setError(requestError.message)
      }
    } finally {
      setBusy(false)
    }
  }

  async function finishInterview() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const result = await request(`/interviews/${encodeURIComponent(interviewId)}/finish`, {
        method: 'POST',
      })
      setFinalStatus(result.final_status)
      setQuestion(null)
      setPhase('finished')
      if (speechSupported) window.speechSynthesis.cancel()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  function readQuestionAloud() {
    if (!speechSupported || !question) return
    window.speechSynthesis.cancel()
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(question.text))
  }

  useEffect(
    () => () => {
      if (speechSupported) window.speechSynthesis.cancel()
    },
    [speechSupported],
  )

  const timeLabel = `${String(Math.floor(remainingSeconds / 60)).padStart(2, '0')}:${String(
    remainingSeconds % 60,
  ).padStart(2, '0')}`

  return (
    <main className="candidate-shell">
      <header className="candidate-header">
        <div className="brand">
          <span className="brand-mark">AI</span> Interview
        </div>
        <button className="logout" type="button" onClick={onSignOut}>
          Sign out
        </button>
      </header>
      <Toast
        toast={error ? { type: 'error', message: error } : null}
        onDismiss={() => setError('')}
      />

      {phase === 'rules' && (
        <section className="candidate-card">
          <p className="eyebrow">Interview {interviewId}</p>
          <h1>Before you begin</h1>
          <p className="muted">
            Your interview starts with a brief introduction, followed by questions about
            role-related skills.
          </p>
          <ul className="interview-rules">
            <li>You have 60 seconds to answer each question.</li>
            <li>
              When time expires, your answer is recorded as unanswered and the interview advances.
            </li>
            <li>Write a clear, specific answer, then choose Submit answer.</li>
            <li>You can listen to each question using text-to-speech.</li>
            <li>Choosing Finish interview ends the interview early.</li>
          </ul>
          <button className="primary" type="button" disabled={busy} onClick={startInterview}>
            {busy ? 'Starting…' : 'Start interview'}
          </button>
        </section>
      )}

      {phase === 'interview' && question && (
        <div className="candidate-interview-layout">
          <section className="candidate-card interview-card" aria-busy={busy}>
            <div className="interview-topline">
              <p className="eyebrow">
                {question.skill === 'Introduction'
                  ? 'Introduction'
                  : `${question.skill} · Level ${question.difficulty} of 4`}
              </p>
              <div
                className={`interview-timer${remainingSeconds <= 10 ? ' urgent' : ''}`}
                role="timer"
                aria-live="off"
              >
                {timeLabel}
              </div>
            </div>
            <h1 className="interview-question">{question.text}</h1>
            <div className="interview-controls">
              <span className="muted">Time remaining</span>
              {speechSupported && (
                <button
                  className="action-button"
                  type="button"
                  disabled={busy}
                  onClick={readQuestionAloud}
                >
                  Read question aloud
                </button>
              )}
            </div>
            <form className="candidate-answer-form" onSubmit={submitAnswer}>
              <label htmlFor="candidate-answer">Your answer</label>
              <textarea
                id="candidate-answer"
                rows={7}
                value={answer}
                onChange={(event) => setAnswer(event.target.value)}
                placeholder="Type your answer here…"
                disabled={busy || remainingSeconds === 0}
                required
              />
              <div className="candidate-answer-actions">
                <button
                  className="action-button danger"
                  type="button"
                  disabled={busy}
                  onClick={finishInterview}
                >
                  Finish interview
                </button>
                <button
                  className="primary"
                  type="submit"
                  disabled={busy || remainingSeconds === 0 || !answer.trim()}
                >
                  {busy ? 'Submitting…' : 'Submit answer'}
                </button>
              </div>
            </form>
          </section>
          <aside className="candidate-card history-panel" aria-label="Question and answer history">
            <div className="history-panel-header">
              <div>
                <p className="eyebrow">Session</p>
                <h2>Q&amp;A history</h2>
              </div>
              <span className="count">{history.length}</span>
            </div>
            <div className="history-list">
              {!history.length ? (
                <p className="empty">Your answered questions will appear here.</p>
              ) : (
                [...history].reverse().map((item) => (
                  <article className="history-item" key={item.question_id}>
                    <strong>
                      {item.skill === 'Introduction'
                        ? 'Introduction'
                        : `${item.skill} · Level ${item.difficulty}`}
                    </strong>
                    <p className="history-question">{item.question_text}</p>
                    <p className={item.answer_text ? 'history-answer' : 'history-unanswered'}>
                      {item.answer_text ||
                        (item.time_taken >= 60
                          ? 'No answer submitted (time expired).'
                          : 'Awaiting your answer.')}
                    </p>
                  </article>
                ))
              )}
            </div>
          </aside>
        </div>
      )}

      {phase === 'finished' && (
        <section className="candidate-card candidate-finished">
          <p className="eyebrow">Interview finished</p>
          <h1>{finalStatus === 'completed' ? 'Thank you' : 'Interview ended'}</h1>
          <p className="muted">
            {finalStatus === 'completed'
              ? 'Your interview is complete. You may now sign out.'
              : 'Your interview ended before all questions were completed.'}
          </p>
          <button className="secondary" type="button" onClick={onSignOut}>
            Sign out
          </button>
        </section>
      )}
    </main>
  )
}

function App() {
  const [token, setToken] = useState(() => localStorage.getItem('admin_token') || '')
  const [candidateToken, setCandidateToken] = useState(
    () => localStorage.getItem('candidate_token') || '',
  )
  const [candidateInterviewId, setCandidateInterviewId] = useState(
    () => localStorage.getItem('candidate_interview_id') || '',
  )
  const [authMode, setAuthMode] = useState('admin')
  const [login, setLogin] = useState({ email: '', password: '' })
  const [candidateJoin, setCandidateJoin] = useState({ interview_id: '', password: '' })
  const [events, setEvents] = useState([])
  const [selectedEventId, setSelectedEventId] = useState('')
  const [subEvents, setSubEvents] = useState([])
  const [candidates, setCandidates] = useState([])
  const [knownCandidates, setKnownCandidates] = useState([])
  const [candidateDirectoryLoaded, setCandidateDirectoryLoaded] = useState(false)
  const [candidateMode, setCandidateMode] = useState('new')
  const [toast, setToast] = useState(null)
  const [pendingRequests, setPendingRequests] = useState(0)
  const [loadingTask, setLoadingTask] = useState('')
  const [loadingTarget, setLoadingTarget] = useState('')
  const [eventName, setEventName] = useState('')
  const [subEvent, setSubEvent] = useState({ title: '', job_description: '' })
  const [candidate, setCandidate] = useState({
    candidate_id: '',
    name: '',
    email: '',
    phone: '',
    password: '',
    sub_event_id: '',
  })
  const [editing, setEditing] = useState(null)
  const [editDraft, setEditDraft] = useState(/** @type {EditDraft} */ ({}))
  const [scoreDetails, setScoreDetails] = useState(null)
  const [resumePreview, setResumePreview] = useState(null)

  useEffect(() => {
    if (!toast) return undefined
    const timeoutId = window.setTimeout(() => setToast(null), 5000)
    return () => window.clearTimeout(timeoutId)
  }, [toast])

  function showToast(type, message) {
    setToast({ type, message })
  }

  const headers = useMemo(
    () => ({
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    }),
    [token],
  )
  const availableCandidates = knownCandidates.filter(
    (profile) => !candidates.some((assignment) => assignment.candidate_id === profile.id),
  )

  const api = useCallback(async (path, options = {}) => {
    setPendingRequests((count) => count + 1)
    try {
      const response = await fetch(`${API_URL}${path}`, options)
      if (!response.ok) {
        if (response.status >= 500) {
          throw new Error('Something went wrong. Please try again.')
        }

        let message = `Request failed (${response.status})`
        try {
          const body = await response.json()
          message =
            typeof body.detail === 'string'
              ? body.detail
              : 'Please check the submitted information.'
        } catch {
          message = 'Please check the submitted information.'
        }
        throw new Error(message)
      }
      if (response.status === 204) return null
      return response.json()
    } finally {
      setPendingRequests((count) => Math.max(0, count - 1))
    }
  }, [])

  async function loginAdmin(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Signing in')
    setLoadingTarget('login')
    try {
      const body = await api('/auth/admin/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(login),
      })
      localStorage.setItem('admin_token', body.access_token)
      setToken(body.access_token)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function joinCandidate(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Joining interview')
    setLoadingTarget('candidate-join')
    try {
      const interviewId = candidateJoin.interview_id.trim()
      const body = await api('/auth/candidate/join', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...candidateJoin, interview_id: interviewId }),
      })
      localStorage.setItem('candidate_token', body.access_token)
      localStorage.setItem('candidate_interview_id', interviewId)
      setCandidateInterviewId(interviewId)
      setCandidateToken(body.access_token)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  function logoutCandidate() {
    localStorage.removeItem('candidate_token')
    localStorage.removeItem('candidate_interview_id')
    setCandidateToken('')
    setCandidateInterviewId('')
    setCandidateJoin({ interview_id: '', password: '' })
    setAuthMode('admin')
  }

  const logout = useCallback(() => {
    localStorage.removeItem('admin_token')
    setToken('')
    setEvents([])
    setSelectedEventId('')
    setKnownCandidates([])
    setCandidateDirectoryLoaded(false)
    setScoreDetails(null)
    setResumePreview(null)
  }, [])

  const loadEvents = useCallback(async () => {
    try {
      const result = await api('/events', { headers })
      setEvents(result)
      if (!selectedEventId && result.length) setSelectedEventId(String(result[0].id))
    } catch (requestError) {
      if (requestError.message.toLowerCase().includes('token')) {
        logout()
      }
      showToast('error', requestError.message)
    }
  }, [api, headers, logout, selectedEventId])

  const loadEventDetails = useCallback(
    async (eventId) => {
      try {
        const [roles, people] = await Promise.all([
          api(`/events/${eventId}/sub-events`, { headers }),
          api(`/events/${eventId}/candidates`, { headers }),
        ])
        setSubEvents(roles)
        setCandidates(people)
      } catch (requestError) {
        showToast('error', requestError.message)
      }
    },
    [api, headers],
  )

  const loadCandidateDirectory = useCallback(async () => {
    try {
      setKnownCandidates(await api('/candidates', { headers }))
      setCandidateDirectoryLoaded(true)
    } catch (requestError) {
      showToast('error', requestError.message)
    }
  }, [api, headers])

  useEffect(() => {
    if (token && !candidateToken) void loadEvents()
  }, [candidateToken, loadEvents, token])

  useEffect(() => {
    if (token && !candidateToken && selectedEventId) void loadEventDetails(selectedEventId)
  }, [candidateToken, loadEventDetails, selectedEventId, token])

  async function createEvent(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Creating event')
    setLoadingTarget('event:create')
    try {
      const created = await api('/events', {
        method: 'POST',
        headers,
        body: JSON.stringify({ name: eventName }),
      })
      setEventName('')
      showToast('success', 'Event created.')
      await loadEvents()
      setSelectedEventId(String(created.id))
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function createSubEvent(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Creating sub-event')
    setLoadingTarget('subEvent:create')
    try {
      await api(`/events/${selectedEventId}/sub-events`, {
        method: 'POST',
        headers,
        body: JSON.stringify(subEvent),
      })
      setSubEvent({ title: '', job_description: '' })
      showToast('success', 'Sub-event created.')
      await loadEventDetails(selectedEventId)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function createCandidate(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Adding candidate')
    setLoadingTarget('candidate:create')
    try {
      const payload = {
        sub_event_id:
          candidate.sub_event_id && candidate.sub_event_id !== 'auto'
            ? Number(candidate.sub_event_id)
            : null,
        auto_assign_sub_event: candidate.sub_event_id === 'auto',
      }
      if (candidateMode === 'existing') {
        payload.candidate_id = Number(candidate.candidate_id)
      } else {
        payload.name = candidate.name
        payload.email = candidate.email
        payload.phone = candidate.phone
        payload.password = candidate.password
      }
      const created = await api(`/events/${selectedEventId}/candidates`, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload),
      })
      setCandidate({
        candidate_id: '',
        name: '',
        email: '',
        phone: '',
        password: '',
        sub_event_id: '',
      })
      showToast('success', `Candidate assigned. Interview ID: ${created.interview_id}`)
      await loadEventDetails(selectedEventId)
      if (candidateMode === 'new') await loadCandidateDirectory()
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  function startEditing(type, item) {
    setEditing({ type, id: item.id })
    if (type === 'event') {
      setEditDraft({ name: item.name })
    } else if (type === 'subEvent') {
      setEditDraft({ title: item.title, job_description: item.job_description })
    } else {
      setEditDraft({
        name: item.name,
        email: item.email,
        phone: item.phone || '',
        sub_event_id: item.auto_assign_sub_event
          ? 'auto'
          : item.sub_event_id
            ? String(item.sub_event_id)
            : '',
        password: '',
      })
    }
    setToast(null)
  }

  async function saveEdit(event) {
    event.preventDefault()
    setToast(null)
    const loadingLabel =
      editing.type === 'subEvent'
        ? 'Updating sub-event'
        : editing.type === 'candidate'
          ? 'Updating candidate'
          : 'Updating event'
    setLoadingTask(loadingLabel)
    setLoadingTarget(`${editing.type}:${editing.id}`)
    try {
      let path
      /** @type {Record<string, unknown>} */
      let payload = editDraft
      let message
      if (editing.type === 'event') {
        path = `/events/${editing.id}`
        message = 'Event updated.'
      } else if (editing.type === 'subEvent') {
        path = `/sub-events/${editing.id}`
        message = 'Sub-event updated.'
      } else {
        path = `/candidates/${editing.id}`
        payload = {
          ...editDraft,
          sub_event_id:
            editDraft.sub_event_id && editDraft.sub_event_id !== 'auto'
              ? Number(editDraft.sub_event_id)
              : null,
          auto_assign_sub_event: editDraft.sub_event_id === 'auto',
        }
        if (!payload.password) delete payload.password
        message = 'Candidate updated.'
      }

      await api(path, { method: 'PUT', headers, body: JSON.stringify(payload) })
      showToast('success', message)
      if (editing.type === 'event') {
        await loadEvents()
      } else {
        await loadEventDetails(selectedEventId)
        if (editing.type === 'candidate') await loadCandidateDirectory()
      }
      setEditing(null)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function deleteItem(type, item) {
    const description =
      type === 'event'
        ? 'This will permanently delete the event, its sub-events, assignments, and interview data. Candidate profiles remain available.'
        : type === 'subEvent'
          ? 'Candidates assigned to it will become unassigned.'
          : 'This removes the candidate from this event and deletes this event assignment’s interview data. Their profile remains available.'
    if (!window.confirm(`Delete "${item.name || item.title}"? ${description}`)) return

    setToast(null)
    const loadingLabel =
      type === 'subEvent'
        ? 'Deleting sub-event'
        : type === 'candidate'
          ? 'Deleting candidate'
          : 'Deleting event'
    setLoadingTask(loadingLabel)
    setLoadingTarget(`${type}:${item.id}`)
    try {
      const path =
        type === 'event'
          ? `/events/${item.id}`
          : type === 'subEvent'
            ? `/sub-events/${item.id}`
            : `/candidates/${item.id}`
      await api(path, { method: 'DELETE', headers })

      if (type === 'event') {
        const remainingEvents = events.filter((event) => event.id !== item.id)
        setEvents(remainingEvents)
        setSelectedEventId(remainingEvents.length ? String(remainingEvents[0].id) : '')
        if (!remainingEvents.length) {
          setSubEvents([])
          setCandidates([])
        }
      } else {
        await loadEventDetails(selectedEventId)
      }
      showToast(
        'success',
        type === 'candidate'
          ? 'Candidate removed from event.'
          : `${type === 'subEvent' ? 'Sub-event' : 'Event'} deleted.`,
      )
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function uploadResume(candidateId, file) {
    if (!file) return
    setToast(null)
    setLoadingTask('Parsing resume')
    setLoadingTarget(`candidate:${candidateId}`)
    try {
      const form = new FormData()
      form.append('resume', file)
      const result = await api(`/candidates/${candidateId}/resume`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: form,
      })
      const assignedSubEvent = subEvents.find((role) => role.id === result.sub_event_id)
      if (
        result.auto_assign_sub_event &&
        assignedSubEvent &&
        typeof result.resume_score === 'number'
      ) {
        showToast(
          'success',
          `Resume processed and assigned to ${assignedSubEvent.title} (${result.resume_score.toFixed(1)}%).`,
        )
      } else {
        showToast('success', 'Resume uploaded and processed successfully.')
      }
      await loadEventDetails(selectedEventId)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function viewRoleScores(person) {
    setToast(null)
    setLoadingTask('Comparing resume with JDs')
    setLoadingTarget(`scores:${person.id}`)
    try {
      const scores = await api(`/events/${selectedEventId}/candidates/${person.id}/role-scores`, {
        headers,
      })
      setScoreDetails({
        candidateName: person.name,
        eventName: events.find((item) => String(item.id) === selectedEventId)?.name,
        scores,
      })
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function viewCandidateResume(person) {
    setToast(null)
    setLoadingTask('Loading resume')
    setLoadingTarget(`resume:${person.id}`)
    try {
      const result = await api(`/candidates/${person.id}/resume/download`, { headers })
      setResumePreview({
        candidateName: person.name,
        resumePath: person.resume_path,
        signedUrl: result.signed_url,
        expiresIn: result.expires_in,
      })
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  if (candidateToken && candidateInterviewId) {
    return (
      <CandidateInterview
        token={candidateToken}
        interviewId={candidateInterviewId}
        onSignOut={logoutCandidate}
      />
    )
  }

  if (!token) {
    return (
      <main className="login-page">
        <section className="login-card">
          <div className="brand-mark">AI</div>
          <p className="eyebrow">{authMode === 'admin' ? 'Admin portal' : 'Candidate portal'}</p>
          <h1>AI Interview Portal</h1>
          <p className="muted">
            {authMode === 'admin'
              ? 'Sign in to manage events and candidates.'
              : 'Join your interview using the interview ID and password provided to you.'}
          </p>
          <Toast toast={toast} onDismiss={() => setToast(null)} />
          <form onSubmit={authMode === 'admin' ? loginAdmin : joinCandidate}>
            {authMode === 'admin' ? (
              <>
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
              </>
            ) : (
              <>
                <label>
                  Interview ID
                  <input
                    value={candidateJoin.interview_id}
                    onChange={(event) =>
                      setCandidateJoin({ ...candidateJoin, interview_id: event.target.value })
                    }
                    autoComplete="username"
                    required
                  />
                </label>
                <label>
                  Interview password
                  <input
                    type="password"
                    value={candidateJoin.password}
                    onChange={(event) =>
                      setCandidateJoin({ ...candidateJoin, password: event.target.value })
                    }
                    autoComplete="current-password"
                    required
                  />
                </label>
              </>
            )}
            <button className="primary" type="submit" disabled={pendingRequests > 0}>
              {loadingTarget === 'login' || loadingTarget === 'candidate-join' ? (
                <span className="button-loader">
                  <span className="loading-spinner" />
                  {authMode === 'admin' ? 'Signing in…' : 'Joining…'}
                </span>
              ) : authMode === 'admin' ? (
                'Sign in'
              ) : (
                'Join interview'
              )}
            </button>
          </form>
          <button
            className="portal-switch"
            type="button"
            onClick={() => {
              setAuthMode(authMode === 'admin' ? 'candidate' : 'admin')
              setToast(null)
            }}
          >
            {authMode === 'admin' ? 'Candidate? Join an interview' : 'Admin? Sign in here'}
          </button>
        </section>
      </main>
    )
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div>
          <div className="brand">
            <span className="brand-mark">AI</span> Interview
          </div>
          <nav>
            <button className="nav-item active" type="button">
              Events
            </button>
          </nav>
        </div>
        <button className="logout" type="button" onClick={logout}>
          Sign out
        </button>
      </aside>

      <main className="workspace" aria-busy={pendingRequests > 0}>
        <header className="topbar">
          <div>
            <p className="eyebrow">Admin workspace</p>
            <h1>Events</h1>
          </div>
        </header>

        <Toast toast={toast} onDismiss={() => setToast(null)} />

        <section className="control-row">
          <label className="event-select">
            Active event
            <select
              value={selectedEventId}
              disabled={pendingRequests > 0}
              onChange={(event) => {
                setSelectedEventId(event.target.value)
                setSubEvents([])
                setCandidates([])
              }}
            >
              <option value="">
                {pendingRequests > 0 && !events.length ? 'Loading events…' : 'Select an event'}
              </option>
              {events.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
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
            <button className="primary" type="submit" disabled={pendingRequests > 0}>
              {loadingTarget === 'event:create' ? (
                <span className="button-loader">
                  <span className="loading-spinner" />
                  Creating event…
                </span>
              ) : (
                'Create event'
              )}
            </button>
          </form>
          {events.find((item) => String(item.id) === selectedEventId) && (
            <div className="item-actions">
              <button
                className="action-button"
                type="button"
                disabled={pendingRequests > 0}
                onClick={() =>
                  startEditing(
                    'event',
                    events.find((item) => String(item.id) === selectedEventId),
                  )
                }
              >
                {loadingTarget === `event:${selectedEventId}` &&
                loadingTask === 'Updating event' ? (
                  <span className="button-loader">
                    <span className="loading-spinner" />
                    Updating event…
                  </span>
                ) : (
                  'Edit event'
                )}
              </button>
              <button
                className="action-button danger"
                type="button"
                disabled={pendingRequests > 0}
                onClick={() =>
                  deleteItem(
                    'event',
                    events.find((item) => String(item.id) === selectedEventId),
                  )
                }
              >
                {loadingTarget === `event:${selectedEventId}` &&
                loadingTask === 'Deleting event' ? (
                  <span className="button-loader">
                    <span className="loading-spinner" />
                    Deleting event…
                  </span>
                ) : (
                  'Delete'
                )}
              </button>
            </div>
          )}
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
                  onChange={(event) =>
                    setSubEvent({ ...subEvent, job_description: event.target.value })
                  }
                  placeholder="Job description"
                  rows={4}
                  required
                />
                <button className="secondary" type="submit" disabled={pendingRequests > 0}>
                  {loadingTarget === 'subEvent:create' ? (
                    <span className="button-loader">
                      <span className="loading-spinner" />
                      Creating…
                    </span>
                  ) : (
                    'Add sub-event'
                  )}
                </button>
              </form>
              <div className="list">
                {subEvents.map((role) => (
                  <article className="list-item" key={role.id}>
                    <div className="list-item-heading">
                      <strong>{role.title}</strong>
                      <div className="item-actions">
                        <button
                          className="action-button"
                          type="button"
                          disabled={pendingRequests > 0}
                          onClick={() => startEditing('subEvent', role)}
                        >
                          {loadingTarget === `subEvent:${role.id}` &&
                          loadingTask === 'Updating sub-event' ? (
                            <span className="button-loader">
                              <span className="loading-spinner" />
                              Updating…
                            </span>
                          ) : (
                            'Edit'
                          )}
                        </button>
                        <button
                          className="action-button danger"
                          type="button"
                          disabled={pendingRequests > 0}
                          onClick={() => deleteItem('subEvent', role)}
                        >
                          {loadingTarget === `subEvent:${role.id}` &&
                          loadingTask === 'Deleting sub-event' ? (
                            <span className="button-loader">
                              <span className="loading-spinner" />
                              Deleting…
                            </span>
                          ) : (
                            'Delete'
                          )}
                        </button>
                      </div>
                    </div>
                    <p>{role.job_description}</p>
                  </article>
                ))}
                {!subEvents.length && (
                  <p className="empty">
                    {pendingRequests > 0 ? (
                      <span className="button-loader">
                        <span className="loading-spinner" />
                        Loading sub-events…
                      </span>
                    ) : (
                      'No sub-events yet.'
                    )}
                  </p>
                )}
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
                <select
                  aria-label="Candidate action"
                  value={candidateMode}
                  onChange={(event) => {
                    const mode = event.target.value
                    setCandidateMode(mode)
                    if (mode === 'existing' && !candidateDirectoryLoaded) {
                      void loadCandidateDirectory()
                    }
                  }}
                >
                  <option value="new">Create new candidate</option>
                  <option
                    value="existing"
                    disabled={candidateDirectoryLoaded && !availableCandidates.length}
                  >
                    Select existing candidate
                  </option>
                </select>
                {candidateMode === 'existing' ? (
                  <select
                    aria-label="Existing candidate"
                    value={candidate.candidate_id}
                    onChange={(event) =>
                      setCandidate({ ...candidate, candidate_id: event.target.value })
                    }
                    required
                  >
                    <option value="">
                      {pendingRequests > 0 && !candidateDirectoryLoaded
                        ? 'Loading candidates…'
                        : 'Choose a candidate'}
                    </option>
                    {availableCandidates.map((profile) => (
                      <option key={profile.id} value={profile.id}>
                        {profile.name} — {profile.email}
                      </option>
                    ))}
                  </select>
                ) : (
                  <>
                    <input
                      value={candidate.name}
                      onChange={(event) => setCandidate({ ...candidate, name: event.target.value })}
                      placeholder="Candidate name"
                      required
                    />
                    <input
                      type="email"
                      value={candidate.email}
                      onChange={(event) =>
                        setCandidate({ ...candidate, email: event.target.value })
                      }
                      placeholder="Email"
                      required
                    />
                    <input
                      value={candidate.phone}
                      onChange={(event) =>
                        setCandidate({ ...candidate, phone: event.target.value })
                      }
                      placeholder="Phone"
                    />
                    <input
                      type="password"
                      value={candidate.password}
                      onChange={(event) =>
                        setCandidate({ ...candidate, password: event.target.value })
                      }
                      placeholder="Candidate password"
                      required
                    />
                    <small className="form-hint">
                      This password is shared across the candidate’s event interview IDs.
                    </small>
                  </>
                )}
                <select
                  value={candidate.sub_event_id}
                  onChange={(event) =>
                    setCandidate({ ...candidate, sub_event_id: event.target.value })
                  }
                >
                  <option value="">Assign sub-event later</option>
                  <option value="auto">Auto-assign best match from resume</option>
                  {subEvents.map((role) => (
                    <option key={role.id} value={role.id}>
                      {role.title}
                    </option>
                  ))}
                </select>
                <button className="secondary" type="submit" disabled={pendingRequests > 0}>
                  {loadingTarget === 'candidate:create' ? (
                    <span className="button-loader">
                      <span className="loading-spinner" />
                      Adding…
                    </span>
                  ) : candidateMode === 'existing' ? (
                    'Assign candidate'
                  ) : (
                    'Create and assign'
                  )}
                </button>
              </form>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Sub-event</th>
                      <th>Status</th>
                      <th>Resume score</th>
                      <th>Skills</th>
                      <th>Resume</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candidates.map((person) => (
                      <tr key={person.id}>
                        <td>
                          <strong>{person.name}</strong>
                          <small>{person.email}</small>
                        </td>
                        <td>
                          {person.sub_event_id
                            ? subEvents.find((role) => role.id === person.sub_event_id)?.title ||
                              'Assigned'
                            : person.auto_assign_sub_event
                              ? person.resume_path
                                ? 'No matching role'
                                : 'Auto-assign on resume'
                              : 'Unassigned'}
                        </td>
                        <td>
                          <span className={`status ${person.status}`}>
                            {CANDIDATE_STATUS_LABELS[person.status] || person.status}
                          </span>
                        </td>
                        <td>
                          {typeof person.resume_score === 'number'
                            ? `${person.resume_score.toFixed(1)}%`
                            : 'Not scored'}
                        </td>
                        <td>{person.skills?.length ? person.skills.join(', ') : '—'}</td>
                        <td>
                          <label className="upload-button">
                            {loadingTarget === `candidate:${person.id}` &&
                            loadingTask === 'Parsing resume' ? (
                              <span className="button-loader">
                                <span className="loading-spinner" />
                                Parsing resume…
                              </span>
                            ) : person.resume_path ? (
                              'Replace resume'
                            ) : (
                              'Upload resume'
                            )}
                            <input
                              type="file"
                              accept=".pdf,.docx"
                              disabled={pendingRequests > 0}
                              onChange={(event) => uploadResume(person.id, event.target.files[0])}
                            />
                          </label>
                        </td>
                        <td>
                          <div className="item-actions">
                            <button
                              className="action-button"
                              type="button"
                              disabled={pendingRequests > 0 || !person.resume_path}
                              onClick={() => viewCandidateResume(person)}
                            >
                              {loadingTarget === `resume:${person.id}` ? (
                                <span className="button-loader">
                                  <span className="loading-spinner" />
                                  Loading…
                                </span>
                              ) : (
                                'View resume'
                              )}
                            </button>
                            <button
                              className="action-button"
                              type="button"
                              disabled={pendingRequests > 0}
                              onClick={() => viewRoleScores(person)}
                            >
                              {loadingTarget === `scores:${person.id}` ? (
                                <span className="button-loader">
                                  <span className="loading-spinner" />
                                  Scoring…
                                </span>
                              ) : (
                                'View JD scores'
                              )}
                            </button>
                            <button
                              className="action-button"
                              type="button"
                              disabled={pendingRequests > 0}
                              onClick={() => startEditing('candidate', person)}
                            >
                              {loadingTarget === `candidate:${person.id}` &&
                              loadingTask === 'Updating candidate' ? (
                                <span className="button-loader">
                                  <span className="loading-spinner" />
                                  Updating…
                                </span>
                              ) : (
                                'Edit'
                              )}
                            </button>
                            <button
                              className="action-button danger"
                              type="button"
                              disabled={pendingRequests > 0}
                              onClick={() => deleteItem('candidate', person)}
                            >
                              {loadingTarget === `candidate:${person.id}` &&
                              loadingTask === 'Deleting candidate' ? (
                                <span className="button-loader">
                                  <span className="loading-spinner" />
                                  Deleting…
                                </span>
                              ) : (
                                'Delete'
                              )}
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!candidates.length && (
                  <p className="empty table-empty">
                    {pendingRequests > 0 ? (
                      <span className="button-loader">
                        <span className="loading-spinner" />
                        Loading candidates…
                      </span>
                    ) : (
                      'No candidates yet.'
                    )}
                  </p>
                )}
              </div>
            </section>
          </div>
        )}
        {scoreDetails && (
          <div
            className="modal-backdrop"
            onMouseDown={() => !pendingRequests && setScoreDetails(null)}
          >
            <section
              className="edit-modal score-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="score-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <h2 id="score-title">Resume match scores</h2>
              <p className="score-subtitle">
                {scoreDetails.candidateName}
                {scoreDetails.eventName ? ` · ${scoreDetails.eventName}` : ''}
              </p>
              <div className="score-list">
                {scoreDetails.scores.map((score) => (
                  <article className="score-role" key={score.sub_event_id}>
                    <div>
                      <strong>{score.sub_event_title}</strong>
                      {score.is_assigned && <span className="assigned-role">Assigned role</span>}
                      <p>{score.job_description}</p>
                    </div>
                    <strong className="score-value">{score.resume_score.toFixed(1)}%</strong>
                  </article>
                ))}
                {!scoreDetails.scores.length && (
                  <p className="empty">There are no sub-events to score for this event.</p>
                )}
              </div>
              <div className="modal-actions score-modal-actions">
                <button
                  className="action-button"
                  type="button"
                  onClick={() => setScoreDetails(null)}
                >
                  Close
                </button>
              </div>
            </section>
          </div>
        )}
        {resumePreview && (
          <div className="modal-backdrop" onMouseDown={() => setResumePreview(null)}>
            <section
              className="edit-modal resume-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="resume-preview-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="resume-modal-header">
                <div>
                  <h2 id="resume-preview-title">Candidate resume</h2>
                  <p>{resumePreview.candidateName}</p>
                </div>
                <button
                  className="action-button"
                  type="button"
                  aria-label="Close resume preview"
                  onClick={() => setResumePreview(null)}
                >
                  Close
                </button>
              </header>
              {resumePreview.resumePath.toLowerCase().endsWith('.pdf') ? (
                <iframe
                  className="resume-preview-frame"
                  src={resumePreview.signedUrl}
                  title={`${resumePreview.candidateName} resume preview`}
                />
              ) : (
                <div className="resume-preview-fallback">
                  <p>Inline preview is available for PDF resumes.</p>
                  <a
                    className="secondary resume-download-link"
                    href={resumePreview.signedUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Open or download resume
                  </a>
                </div>
              )}
              <footer className="resume-modal-footer">
                <span>
                  Secure preview link expires in {Math.ceil(resumePreview.expiresIn / 60)} minutes.
                </span>
                <a href={resumePreview.signedUrl} target="_blank" rel="noreferrer">
                  Open in new tab
                </a>
              </footer>
            </section>
          </div>
        )}
        {editing && (
          <div className="modal-backdrop" onMouseDown={() => !pendingRequests && setEditing(null)}>
            <section
              className="edit-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="edit-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <h2 id="edit-title">
                Edit {editing.type === 'subEvent' ? 'sub-event' : editing.type}
              </h2>
              <form className="stacked-form" onSubmit={saveEdit}>
                {editing.type === 'event' && (
                  <label>
                    Event name
                    <input
                      value={editDraft.name}
                      onChange={(event) => setEditDraft({ ...editDraft, name: event.target.value })}
                      required
                    />
                  </label>
                )}
                {editing.type === 'subEvent' && (
                  <>
                    <label>
                      Role title
                      <input
                        value={editDraft.title}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, title: event.target.value })
                        }
                        required
                      />
                    </label>
                    <label>
                      Job description
                      <textarea
                        value={editDraft.job_description}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, job_description: event.target.value })
                        }
                        rows={5}
                        required
                      />
                    </label>
                  </>
                )}
                {editing.type === 'candidate' && (
                  <>
                    <label>
                      Name
                      <input
                        value={editDraft.name}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, name: event.target.value })
                        }
                        required
                      />
                    </label>
                    <label>
                      Email
                      <input
                        type="email"
                        value={editDraft.email}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, email: event.target.value })
                        }
                        required
                      />
                    </label>
                    <label>
                      Phone
                      <input
                        value={editDraft.phone}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, phone: event.target.value })
                        }
                      />
                    </label>
                    <label>
                      Sub-event
                      <select
                        value={editDraft.sub_event_id}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, sub_event_id: event.target.value })
                        }
                      >
                        <option value="">Unassigned</option>
                        <option value="auto">Auto-assign best match from resume</option>
                        {subEvents.map((role) => (
                          <option key={role.id} value={role.id}>
                            {role.title}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Reset password (optional)
                      <input
                        type="password"
                        value={editDraft.password}
                        onChange={(event) =>
                          setEditDraft({ ...editDraft, password: event.target.value })
                        }
                        minLength={12}
                        autoComplete="new-password"
                      />
                    </label>
                  </>
                )}
                <div className="modal-actions">
                  <button
                    className="action-button"
                    type="button"
                    disabled={pendingRequests > 0}
                    onClick={() => setEditing(null)}
                  >
                    Cancel
                  </button>
                  <button className="primary" type="submit" disabled={pendingRequests > 0}>
                    {loadingTarget === `${editing.type}:${editing.id}` ? (
                      <span className="button-loader">
                        <span className="loading-spinner" />
                        {loadingTask}…
                      </span>
                    ) : (
                      'Save changes'
                    )}
                  </button>
                </div>
              </form>
            </section>
          </div>
        )}
      </main>
    </div>
  )
}

export default App
