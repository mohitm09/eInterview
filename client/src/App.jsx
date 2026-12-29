import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import SpeechRecognition, { useSpeechRecognition } from 'react-speech-recognition'
import './App.css'

const API_URL = import.meta.env.VITE_API_URL || '/api'
const MAX_RECORDING_BYTES = 10 * 1024 * 1024
const MAX_RECORDING_DURATION_MS = 60 * 60 * 1000
const CANDIDATE_STATUS_LABELS = {
  pending: 'Pending',
  resume_processed: 'Resume processed',
  shortlisted: 'Shortlisted for interview',
  not_shortlisted: 'Not shortlisted',
}
const INTERVIEW_STATUS_LABELS = {
  not_started: 'Not started',
  interview_started: 'Interview started',
  interview_completed: 'Interview completed',
}
const DIFFICULTY_LABELS = {
  0: 'Introduction',
  1: 'Easy',
  2: 'Medium',
  3: 'Hard',
  4: 'Difficult',
}
const QUESTION_DURATION_SECONDS = {
  0: 60,
  1: 60,
  2: 60,
  3: 90,
  4: 120,
}

function questionDurationSeconds(question) {
  if (typeof question?.duration_seconds === 'number' && question.duration_seconds > 0) {
    return question.duration_seconds
  }
  return QUESTION_DURATION_SECONDS[question?.difficulty] ?? 60
}
const ORG_APPROVAL_LABELS = {
  pending: 'Pending approval',
  approved: 'Approved',
  rejected: 'Rejected',
}

function formatDifficultyLabel(difficulty) {
  return DIFFICULTY_LABELS[difficulty] || `Level ${difficulty}`
}

function formatQuestionScore(item) {
  if (item.difficulty === 0 || item.max_score === null) return 'Not scored'
  if (typeof item.score === 'number') {
    const maxScore =
      typeof item.max_score === 'number' ? item.max_score : item.difficulty <= 2 ? 20 : 30
    return `${item.score.toFixed(1)} / ${maxScore}`
  }
  return 'Pending'
}

function formatQuestionJustification(item) {
  if (item.justification) return item.justification
  if (item.difficulty === 0 || item.max_score === null) {
    return 'Introduction question is not scored.'
  }
  return 'No justification available.'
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

function InterviewCallStage({
  stream,
  candidateName,
  recordingStatus,
  aiSpeaking,
  isIntroduction,
}) {
  const previewRef = useRef(null)

  useEffect(() => {
    const video = previewRef.current
    if (!video) return undefined
    video.srcObject = stream
    return () => {
      video.srcObject = null
    }
  }, [stream])

  return (
    <section className="interview-call-stage" aria-label="Interview video call">
      <article className="call-participant candidate-video-tile">
        {stream ? (
          <video
            className="candidate-camera-preview"
            ref={previewRef}
            autoPlay
            playsInline
            muted
            aria-label="Your camera preview"
          />
        ) : (
          <div className="camera-placeholder">
            <span className="camera-placeholder-icon" aria-hidden="true">
              ◉
            </span>
            <span>Camera preview appears here when the interview begins</span>
          </div>
        )}
        <div className="call-participant-label">
          <strong>{candidateName || 'You'}</strong>
          {recordingStatus === 'recording' && (
            <span className="recording-live-label">
              <span /> REC
            </span>
          )}
        </div>
      </article>
      <article className={`call-participant ai-video-tile${aiSpeaking ? ' speaking' : ''}`}>
        <img
          className="ai-interviewer-avatar"
          src="/nova-interviewer.svg"
          alt="Nova, your AI interviewer"
        />
        <div className="ai-interviewer-name">
          <strong>Nova</strong>
          <span>AI Interviewer</span>
        </div>
        <span className="ai-interviewer-state">{aiSpeaking ? 'Speaking' : 'Ready to listen'}</span>
        {isIntroduction && (
          <p className="ai-greeting">
            Hi {candidateName || 'there'}, I&apos;m Nova, your AI-assisted interview bot. Let&apos;s
            start the interview with your brief introduction.
          </p>
        )}
      </article>
    </section>
  )
}

function CandidateInterview({ token, interviewId, candidateName, onSignOut }) {
  const {
    finalTranscript,
    interimTranscript,
    listening: recognizing,
    isMicrophoneAvailable,
    browserSupportsSpeechRecognition,
    resetTranscript,
  } = useSpeechRecognition()
  const [phase, setPhase] = useState('rules')
  const [question, setQuestion] = useState(null)
  const [history, setHistory] = useState([])
  const [remainingSeconds, setRemainingSeconds] = useState(60)
  const [busy, setBusy] = useState(false)
  const [recordingConsent, setRecordingConsent] = useState(false)
  const [recordingStatus, setRecordingStatus] = useState('idle')
  const [recordingBytes, setRecordingBytes] = useState(0)
  const [cameraPreviewStream, setCameraPreviewStream] = useState(null)
  const [aiSpeaking, setAiSpeaking] = useState(false)
  const [timerStarting, setTimerStarting] = useState(false)
  const [speechMessage, setSpeechMessage] = useState('')
  const [error, setError] = useState('')
  const [finalStatus, setFinalStatus] = useState('')
  const [report, setReport] = useState(null)
  const expiredQuestionId = useRef(null)
  const timerStartingId = useRef(null)
  const timerStartedQuestionId = useRef(null)
  const dictationQuestionIdRef = useRef(null)
  const activeQuestionIdRef = useRef(null)
  const mediaRecorderRef = useRef(null)
  const recordingStreamsRef = useRef([])
  const recordingDrawIntervalRef = useRef(null)
  const recordingTimerRef = useRef(null)
  const recordingChunksRef = useRef([])
  const recordingBytesRef = useRef(0)
  const recordingBlobRef = useRef(null)
  const recordingUploadedRef = useRef(false)
  const recordingUploadRequestedRef = useRef(false)
  const recordingStopReasonRef = useRef('')
  const recordingStopPromiseRef = useRef(null)
  const recordingResolveRef = useRef(null)
  const recordingRejectRef = useRef(null)
  const interviewStartedRef = useRef(false)
  const recordingWasStartedRef = useRef(false)
  const recordingLimitFinishRef = useRef(false)
  const speechSupported = typeof window !== 'undefined' && 'speechSynthesis' in window

  const request = useCallback(
    async (path, options = {}) => {
      const isMultipart = options.body instanceof FormData
      const response = await fetch(`${API_URL}${path}`, {
        ...options,
        headers: {
          Authorization: `Bearer ${token}`,
          ...(isMultipart ? {} : { 'Content-Type': 'application/json' }),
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

  const uploadRecordingBlob = useCallback(
    async (blob) => {
      const body = new FormData()
      body.append('recording_file', blob, 'interview-recording.webm')
      await request(`/interviews/${encodeURIComponent(interviewId)}/recording`, {
        method: 'POST',
        body,
      })
      recordingUploadedRef.current = true
      setRecordingStatus('uploaded')
    },
    [interviewId, request],
  )

  const stopRecordingAndUpload = useCallback(
    (shouldUpload = true, reason = 'manual') => {
      const recorder = mediaRecorderRef.current
      if (!recorder || recorder.state === 'inactive') {
        if (recordingStopPromiseRef.current) return recordingStopPromiseRef.current
        if (!shouldUpload || recordingUploadedRef.current) return Promise.resolve()
        if (!recordingBlobRef.current) {
          return Promise.reject(new Error('No interview recording is available to upload.'))
        }
        setRecordingStatus('uploading')
        return uploadRecordingBlob(recordingBlobRef.current)
      }

      recordingUploadRequestedRef.current = shouldUpload
      recordingStopReasonRef.current = reason
      setRecordingStatus(shouldUpload ? 'uploading' : 'idle')
      recordingStopPromiseRef.current = new Promise((resolve, reject) => {
        recordingResolveRef.current = resolve
        recordingRejectRef.current = reject
      })
      recorder.stop()
      return recordingStopPromiseRef.current
    },
    [uploadRecordingBlob],
  )

  async function startInterviewRecording() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      throw new Error('This browser cannot record video. Please use a supported browser.')
    }
    if (typeof HTMLCanvasElement.prototype.captureStream !== 'function') {
      throw new Error('This browser cannot create a low-bandwidth interview recording.')
    }

    const cameraStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: {
        width: { ideal: 640 },
        height: { ideal: 360 },
        frameRate: { ideal: 24, max: 30 },
      },
    })
    setCameraPreviewStream(cameraStream)

    let recordingStream
    try {
      const video = document.createElement('video')
      video.muted = true
      video.playsInline = true
      video.srcObject = cameraStream
      await video.play()

      const canvas = document.createElement('canvas')
      canvas.width = 320
      canvas.height = 180
      const context = canvas.getContext('2d')
      if (!context) throw new Error('Could not initialize the low-bandwidth video recorder.')
      context.imageSmoothingEnabled = true
      context.imageSmoothingQuality = 'high'
      context.drawImage(video, 0, 0, canvas.width, canvas.height)
      recordingStream = canvas.captureStream(1)
      const audioTrack = cameraStream.getAudioTracks()[0]
      if (!audioTrack) throw new Error('Microphone access is required to record the interview.')
      recordingStream.addTrack(audioTrack)

      const mimeType = [
        'video/webm;codecs=vp9,opus',
        'video/webm;codecs=vp8,opus',
        'video/webm',
      ].find((type) => MediaRecorder.isTypeSupported(type))
      if (!mimeType) throw new Error('This browser does not support WebM video recording.')

      const recorder = new MediaRecorder(recordingStream, {
        mimeType,
        videoBitsPerSecond: 28000,
        audioBitsPerSecond: 12000,
      })
      recordingChunksRef.current = []
      recordingBytesRef.current = 0
      recordingBlobRef.current = null
      recordingUploadedRef.current = false
      recordingUploadRequestedRef.current = false
      recordingStopPromiseRef.current = null
      recordingStreamsRef.current = [cameraStream, recordingStream]
      recordingDrawIntervalRef.current = window.setInterval(() => {
        if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
          context.drawImage(video, 0, 0, canvas.width, canvas.height)
        }
      }, 1000)
      mediaRecorderRef.current = recorder
      recorder.ondataavailable = (event) => {
        if (!event.data.size) return
        if (recordingBytesRef.current + event.data.size > MAX_RECORDING_BYTES) {
          void stopRecordingAndUpload(true, 'size-limit').catch((recordingError) => {
            setError(`Recording could not be uploaded: ${recordingError.message}`)
          })
          return
        }
        recordingChunksRef.current.push(event.data)
        recordingBytesRef.current += event.data.size
        setRecordingBytes(recordingBytesRef.current)
      }
      recorder.onstop = async () => {
        if (recordingDrawIntervalRef.current !== null) {
          window.clearInterval(recordingDrawIntervalRef.current)
          recordingDrawIntervalRef.current = null
        }
        if (recordingTimerRef.current !== null) {
          window.clearTimeout(recordingTimerRef.current)
          recordingTimerRef.current = null
        }
        for (const stream of recordingStreamsRef.current) {
          for (const track of stream.getTracks()) track.stop()
        }
        recordingStreamsRef.current = []
        mediaRecorderRef.current = null
        setCameraPreviewStream(null)

        const recording = new Blob(recordingChunksRef.current, { type: 'video/webm' })
        recordingBlobRef.current = recording
        try {
          if (recordingUploadRequestedRef.current) {
            if (!recording.size) throw new Error('The interview recording is empty.')
            if (recording.size > MAX_RECORDING_BYTES) {
              throw new Error('The interview recording exceeded the 10 MiB limit.')
            }
            await uploadRecordingBlob(recording)
          } else {
            setRecordingStatus('idle')
          }
          const resolve = recordingResolveRef.current
          recordingResolveRef.current = null
          recordingRejectRef.current = null
          recordingStopPromiseRef.current = null
          resolve?.()
        } catch (recordingError) {
          setRecordingStatus('error')
          const reject = recordingRejectRef.current
          recordingResolveRef.current = null
          recordingRejectRef.current = null
          recordingStopPromiseRef.current = null
          reject?.(recordingError)
          setError(`Interview recording upload failed: ${recordingError.message}`)
        }
        if (recordingStopReasonRef.current === 'size-limit' && interviewStartedRef.current) {
          setError('The recording reached 10 MiB. The interview is ending to preserve the limit.')
          void finishAfterRecordingLimit()
        }
      }
      recorder.start(5000)
      setRecordingStatus('recording')
    } catch (recordingError) {
      if (recordingDrawIntervalRef.current !== null) {
        window.clearInterval(recordingDrawIntervalRef.current)
        recordingDrawIntervalRef.current = null
      }
      for (const track of recordingStream?.getTracks() || []) track.stop()
      for (const track of cameraStream.getTracks()) track.stop()
      setCameraPreviewStream(null)
      mediaRecorderRef.current = null
      recordingStreamsRef.current = []
      throw recordingError
    }
  }

  const showQuestion = useCallback(
    (nextQuestion, completedStatus = 'completed') => {
      activeQuestionIdRef.current = nextQuestion?.id ?? null
      dictationQuestionIdRef.current = null
      resetTranscript()
      setAiSpeaking(false)
      setSpeechMessage('')
      setError('')
      timerStartedQuestionId.current = nextQuestion?.deadline_at ? nextQuestion.id : null
      if (!nextQuestion) {
        setQuestion(null)
        setFinalStatus(completedStatus || 'completed')
        setPhase('finished')
        return
      }
      setQuestion(nextQuestion)
      setRemainingSeconds(
        nextQuestion.deadline_at
          ? Math.max(0, Math.ceil((Date.parse(nextQuestion.deadline_at) - Date.now()) / 1000))
          : questionDurationSeconds(nextQuestion),
      )
      setPhase('interview')
    },
    [resetTranscript],
  )

  const loadHistory = useCallback(async () => {
    const result = await request(`/interviews/${encodeURIComponent(interviewId)}/history`)
    setHistory(result)
  }, [interviewId, request])

  const loadReport = useCallback(async () => {
    const result = await request(`/interviews/${encodeURIComponent(interviewId)}/report`)
    setReport(result)
  }, [interviewId, request])

  useEffect(() => {
    if (phase === 'finished') void loadReport()
  }, [loadReport, phase])

  async function downloadReportPdf() {
    try {
      const response = await fetch(
        `${API_URL}/interviews/${encodeURIComponent(interviewId)}/report.pdf`,
        { headers: { Authorization: `Bearer ${token}` } },
      )
      if (!response.ok) throw new Error('Could not download the report PDF.')
      const blob = await response.blob()
      const url = window.URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `interview-report-${interviewId}.pdf`
      link.click()
      window.URL.revokeObjectURL(url)
    } catch (downloadError) {
      setError(downloadError.message)
    }
  }

  async function finishAfterRecordingLimit() {
    if (!interviewStartedRef.current || recordingLimitFinishRef.current) return
    recordingLimitFinishRef.current = true
    setBusy(true)
    if (speechSupported) window.speechSynthesis.cancel()
    try {
      await stopRecognition()
      const result = await request(`/interviews/${encodeURIComponent(interviewId)}/finish`, {
        method: 'POST',
      })
      interviewStartedRef.current = false
      setFinalStatus(result.final_status)
      setQuestion(null)
      setPhase('finished')
    } catch (finishError) {
      setError(`Interview could not be ended after recording stopped: ${finishError.message}`)
    } finally {
      setBusy(false)
    }
  }

  const fetchNextQuestion = useCallback(async () => {
    const nextQuestion = await request(
      `/interviews/${encodeURIComponent(interviewId)}/next-question`,
    )
    let recordingErrorMessage = ''
    if (!nextQuestion) {
      try {
        await stopRecordingAndUpload()
      } catch (recordingError) {
        recordingErrorMessage = `Interview recording upload failed: ${recordingError.message}`
      }
    }
    showQuestion(nextQuestion)
    if (recordingErrorMessage) setError(recordingErrorMessage)
    await loadHistory()
  }, [interviewId, loadHistory, request, showQuestion, stopRecordingAndUpload])

  const stopRecognition = useCallback(async () => {
    const wasListening = recognizing
    dictationQuestionIdRef.current = null
    if (wasListening) await SpeechRecognition.abortListening()
    resetTranscript()
  }, [recognizing, resetTranscript])

  const startDictationForQuestion = useCallback(
    (questionId) => {
      if (
        !browserSupportsSpeechRecognition ||
        activeQuestionIdRef.current !== questionId ||
        dictationQuestionIdRef.current === questionId
      ) {
        return
      }

      resetTranscript()
      dictationQuestionIdRef.current = questionId
      setError('')
      void SpeechRecognition.startListening({ continuous: true, language: 'en-US' }).then(() => {
        if (activeQuestionIdRef.current !== questionId) {
          dictationQuestionIdRef.current = null
          void SpeechRecognition.abortListening()
        }
      })
    },
    [browserSupportsSpeechRecognition, resetTranscript],
  )

  useEffect(() => {
    if (isMicrophoneAvailable || !dictationQuestionIdRef.current) return
    dictationQuestionIdRef.current = null
  }, [isMicrophoneAvailable])

  const startQuestionTimer = useCallback(
    async (questionId) => {
      if (timerStartingId.current === questionId) return
      timerStartingId.current = questionId
      setTimerStarting(true)
      setSpeechMessage('')
      try {
        const timer = await request(
          `/interviews/${encodeURIComponent(interviewId)}/questions/${questionId}/start-timer`,
          { method: 'POST' },
        )
        timerStartedQuestionId.current = questionId
        if (activeQuestionIdRef.current === questionId) {
          startDictationForQuestion(questionId)
        }
        setQuestion((current) =>
          current?.id === questionId ? { ...current, deadline_at: timer.deadline_at } : current,
        )
        setRemainingSeconds(
          Math.max(0, Math.ceil((Date.parse(timer.deadline_at) - Date.now()) / 1000)),
        )
      } catch (requestError) {
        setError(requestError.message)
      } finally {
        timerStartingId.current = null
        setTimerStarting(false)
      }
    },
    [interviewId, request, startDictationForQuestion],
  )

  const questionId = question?.id
  const questionText = question?.text
  const questionSkill = question?.skill

  useEffect(() => {
    if (phase !== 'interview' || !questionId || !questionText) return undefined

    if (!speechSupported) return undefined

    window.speechSynthesis.cancel()
    const spokenQuestion =
      questionSkill === 'Introduction'
        ? `Hi ${candidateName || 'there'}, I am Nova, your AI-assisted interview bot. Let's start the interview with your brief introduction. ${questionText}`
        : questionText
    const utterance = new SpeechSynthesisUtterance(spokenQuestion)
    utterance.onstart = () => setAiSpeaking(true)
    utterance.onend = () => {
      setAiSpeaking(false)
      void startQuestionTimer(questionId)
    }
    utterance.onerror = () => {
      setAiSpeaking(false)
      if (timerStartedQuestionId.current !== questionId) {
        setSpeechMessage('Question audio could not play. Start the timer when ready.')
      }
    }
    window.speechSynthesis.speak(utterance)

    return () => {
      utterance.onstart = null
      utterance.onend = null
      utterance.onerror = null
      window.speechSynthesis.cancel()
    }
  }, [
    candidateName,
    phase,
    questionId,
    questionSkill,
    questionText,
    speechSupported,
    startQuestionTimer,
  ])

  useEffect(() => {
    if (phase !== 'interview' || !question?.deadline_at) return undefined

    const updateTimer = () => {
      const seconds = Math.max(0, Math.ceil((Date.parse(question.deadline_at) - Date.now()) / 1000))
      setRemainingSeconds(seconds)
      if (seconds === 0 && expiredQuestionId.current !== question.id) {
        expiredQuestionId.current = question.id
        setBusy(true)
        setError('Time expired. Moving to the next question.')
        void stopRecognition()
          .then(() => fetchNextQuestion())
          .catch((requestError) => setError(requestError.message))
          .finally(() => setBusy(false))
      }
    }

    const intervalId = window.setInterval(updateTimer, 250)
    return () => window.clearInterval(intervalId)
  }, [fetchNextQuestion, phase, question, stopRecognition])

  async function startInterview() {
    if (!recordingConsent) {
      setError('Consent to the required interview recording before starting.')
      return
    }
    setBusy(true)
    setError('')
    try {
      await startInterviewRecording()
      const result = await request(`/interviews/${encodeURIComponent(interviewId)}/start`, {
        method: 'POST',
      })
      if (!result.question) {
        await stopRecordingAndUpload(false)
        showQuestion(null, result.final_status)
        await loadHistory()
        return
      }
      interviewStartedRef.current = true
      recordingWasStartedRef.current = true
      recordingTimerRef.current = window.setTimeout(() => {
        void stopRecordingAndUpload(true, 'hour-limit')
          .catch((recordingError) =>
            setError(`Interview recording upload failed: ${recordingError.message}`),
          )
          .finally(() => finishAfterRecordingLimit())
      }, MAX_RECORDING_DURATION_MS)
      showQuestion(result.question, result.final_status)
      await loadHistory()
    } catch (requestError) {
      interviewStartedRef.current = false
      try {
        await stopRecordingAndUpload(false)
      } catch {
        // Keep the original interview start error.
      }
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  async function submitAnswer(event) {
    event.preventDefault()
    const transcript = finalTranscript.trim()
    if (!question || !transcript || busy || !question.deadline_at) return

    setBusy(true)
    setError('')
    try {
      await stopRecognition()
      await request(`/interviews/${encodeURIComponent(interviewId)}/answer`, {
        method: 'POST',
        body: JSON.stringify({
          question_id: question.id,
          text: transcript,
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
      await stopRecognition()
      await stopRecordingAndUpload()
      const result = await request(`/interviews/${encodeURIComponent(interviewId)}/finish`, {
        method: 'POST',
      })
      interviewStartedRef.current = false
      setFinalStatus(result.final_status)
      setQuestion(null)
      setPhase('finished')
      setAiSpeaking(false)
      if (speechSupported) window.speechSynthesis.cancel()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  useEffect(
    () => () => {
      dictationQuestionIdRef.current = null
      void SpeechRecognition.abortListening()
      if (speechSupported) window.speechSynthesis.cancel()
    },
    [speechSupported],
  )

  const timeLabel = `${String(Math.floor(remainingSeconds / 60)).padStart(2, '0')}:${String(
    remainingSeconds % 60,
  ).padStart(2, '0')}`

  function signOutCandidate() {
    if (interviewStartedRef.current) {
      void finishInterview()
      return
    }
    onSignOut()
  }

  return (
    <main className="candidate-shell">
      <header className="candidate-header">
        <div className="brand">
          <span className="brand-mark">AI</span> Interview
        </div>
        <button className="logout" type="button" onClick={signOutCandidate}>
          Sign out
        </button>
      </header>
      <Toast
        toast={error ? { type: 'error', message: error } : null}
        onDismiss={() => setError('')}
      />
      {phase !== 'finished' && (
        <InterviewCallStage
          stream={cameraPreviewStream}
          candidateName={candidateName}
          recordingStatus={recordingStatus}
          aiSpeaking={aiSpeaking}
          isIntroduction={question?.skill === 'Introduction'}
        />
      )}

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
            <li>
              After each question is read aloud, the timer starts and speech recognition begins
              automatically.
            </li>
            <li>Speech recognition requires a supported browser and microphone permission.</li>
            <li>
              Video and audio are recorded at low quality and stored securely; recordings are capped
              at 10 MiB and one hour.
            </li>
            <li>Choosing Finish interview ends the interview early.</li>
          </ul>
          <label className="recording-consent">
            <input
              type="checkbox"
              checked={recordingConsent}
              onChange={(event) => setRecordingConsent(event.target.checked)}
            />
            <span>
              I consent to the video and audio recording of this interview. Recording is required to
              continue.
            </span>
          </label>
          <button
            className="primary"
            type="button"
            disabled={busy || !recordingConsent}
            onClick={startInterview}
          >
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
                className={`interview-timer${question.deadline_at && remainingSeconds <= 10 ? ' urgent' : ''}`}
                role="timer"
                aria-live="off"
              >
                {timeLabel}
              </div>
            </div>
            <h1 className="interview-question">{question.text}</h1>
            <p className="recording-indicator" role="status">
              {recordingStatus === 'recording'
                ? `Recording video and audio · ${(recordingBytes / (1024 * 1024)).toFixed(2)} MiB`
                : recordingStatus === 'uploading'
                  ? 'Uploading secure interview recording…'
                  : recordingStatus === 'uploaded'
                    ? 'Interview recording securely saved.'
                    : recordingStatus === 'error'
                      ? 'Recording upload needs attention before you can finish.'
                      : ''}
            </p>
            <div className="interview-controls">
              <span className="muted">
                {question.deadline_at
                  ? 'Time remaining'
                  : 'Timer starts after the question is spoken'}
              </span>
            </div>
            {!question.deadline_at && (
              <div className="speech-start-control">
                <p className="muted" role="status">
                  {speechMessage ||
                    (!speechSupported
                      ? 'Automatic question audio is unavailable. Start the timer when ready.'
                      : 'The one-minute timer starts when the question finishes playing.')}
                </p>
                {(!speechSupported || speechMessage) && (
                  <button
                    className="secondary"
                    type="button"
                    disabled={busy || timerStarting}
                    onClick={() => {
                      if (speechSupported) window.speechSynthesis.cancel()
                      void startQuestionTimer(question.id)
                    }}
                  >
                    {timerStarting ? 'Starting timer…' : 'Start timer now'}
                  </button>
                )}
              </div>
            )}
            <form className="candidate-answer-form" onSubmit={submitAnswer}>
              <label htmlFor="candidate-answer">Your dictated answer</label>
              <textarea
                id="candidate-answer"
                rows={7}
                value={finalTranscript}
                readOnly
                placeholder="Your spoken answer will appear here…"
                aria-describedby="dictation-status"
              />
              {interimTranscript && (
                <p className="muted" aria-live="polite">
                  Hearing: {interimTranscript}
                </p>
              )}
              <p id="dictation-status" className="muted" role="status">
                {!browserSupportsSpeechRecognition
                  ? 'Speech-to-text is not supported in this browser.'
                  : !isMicrophoneAvailable
                    ? 'Microphone access is unavailable. Allow microphone access in your browser settings.'
                    : !question.deadline_at
                      ? 'Start the timer to enable dictation.'
                      : recognizing
                        ? 'Listening… speak clearly into your microphone.'
                        : 'Your microphone starts automatically when the timer begins.'}
              </p>
              <div className="candidate-answer-actions">
                <button
                  className="action-button danger"
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    const confirmed = window.confirm(
                      'Ending the interview will end your session, and you will not be able to take the interview again. Are you sure you want to end it?',
                    )
                    if (confirmed) void finishInterview()
                  }}
                >
                  End interview
                </button>
                <button
                  className="primary"
                  type="submit"
                  disabled={
                    busy ||
                    !question.deadline_at ||
                    remainingSeconds === 0 ||
                    !finalTranscript.trim()
                  }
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
                        (item.time_taken >= questionDurationSeconds(item)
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
          {report && (
            <>
              <div className="candidate-report-summary" aria-label="Interview report summary">
                <div>
                  <span>Interview score</span>
                  <strong>
                    {typeof report.total_score === 'number'
                      ? `${report.total_score.toFixed(1)} / 100`
                      : 'Pending'}
                  </strong>
                </div>
                <div>
                  <span>Resume score</span>
                  <strong>
                    {typeof report.resume_score === 'number'
                      ? `${report.resume_score.toFixed(1)}%`
                      : 'Pending'}
                  </strong>
                </div>
                <div>
                  <span>Questions</span>
                  <strong>{report.questions.length}</strong>
                </div>
                <button
                  className="secondary"
                  type="button"
                  onClick={() => void downloadReportPdf()}
                >
                  Download PDF report
                </button>
              </div>
              {report.questions.length > 0 && (
                <div className="report-question-list candidate-report-questions">
                  {report.questions.map((item, index) => (
                    <article className="report-question" key={item.question_id}>
                      <header>
                        <strong>
                          {index + 1}. {item.skill} · {formatDifficultyLabel(item.difficulty)}
                        </strong>
                        <span>{formatQuestionScore(item)}</span>
                      </header>
                      <p>
                        <b>Question:</b> {item.question_text}
                      </p>
                      <p>
                        <b>Answer:</b> {item.answer_text || 'No answer submitted'}
                      </p>
                      <p>
                        <b>Justification:</b> {formatQuestionJustification(item)}
                      </p>
                    </article>
                  ))}
                </div>
              )}
            </>
          )}
          {recordingStatus === 'error' && (
            <button
              className="primary"
              type="button"
              disabled={busy}
              onClick={() =>
                void stopRecordingAndUpload().catch((recordingError) =>
                  setError(`Interview recording upload failed: ${recordingError.message}`),
                )
              }
            >
              Retry recording upload
            </button>
          )}
          <button
            className="secondary"
            type="button"
            disabled={recordingWasStartedRef.current && recordingStatus !== 'uploaded'}
            onClick={onSignOut}
          >
            Sign out
          </button>
        </section>
      )}
    </main>
  )
}

function SuperAdminDashboard({ token, onSignOut }) {
  const [admins, setAdmins] = useState([])
  const [form, setForm] = useState({ email: '', organization_name: '', password: '' })
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)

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
        let detail = `Request failed (${response.status})`
        try {
          detail = (await response.json()).detail || detail
        } catch {
          // Keep the HTTP status message when the response is not JSON.
        }
        throw new Error(detail)
      }
      return response.status === 204 ? null : response.json()
    },
    [token],
  )

  const loadAdmins = useCallback(async () => {
    try {
      setAdmins(await request('/admin/admins'))
      setError('')
    } catch (requestError) {
      setError(requestError.message)
    }
  }, [request])

  useEffect(() => {
    void loadAdmins()
  }, [loadAdmins])

  async function createAdmin(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await request('/admin/admins', {
        method: 'POST',
        body: JSON.stringify(form),
      })
      setForm({ email: '', organization_name: '', password: '' })
      setMessage('Admin created. Share the initial password securely.')
      await loadAdmins()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  async function updateOrganizationApproval(admin, action) {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await request(`/admin/organizations/${admin.organization_id}/${action}`, {
        method: 'POST',
      })
      setMessage(
        action === 'approve'
          ? `${admin.organization_name} approved.`
          : `${admin.organization_name} rejected.`,
      )
      await loadAdmins()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setBusy(false)
    }
  }

  const orderedAdmins = useMemo(() => {
    const order = { pending: 0, approved: 1, rejected: 2 }
    return [...admins].sort((left, right) => {
      const leftRank = order[left.organization_approval_status || 'approved'] ?? 1
      const rightRank = order[right.organization_approval_status || 'approved'] ?? 1
      return leftRank - rightRank
    })
  }, [admins])

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div>
          <div className="brand">
            <span className="brand-mark">AI</span> Interview
          </div>
          <nav>
            <button className="nav-item active" type="button">
              Admin accounts
            </button>
          </nav>
        </div>
        <button className="logout" type="button" onClick={onSignOut}>
          Sign out
        </button>
      </aside>
      <main className="workspace">
        <header className="topbar">
          <div>
            <p className="eyebrow">Super admin</p>
            <h1>Admin accounts</h1>
          </div>
        </header>
        {error && (
          <div className="toast error" role="alert">
            {error}
          </div>
        )}
        {message && (
          <div className="toast success" role="status">
            {message}
          </div>
        )}
        <div className="dashboard-grid super-admin-grid">
          <section className="panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Tenant setup</p>
                <h2>Create admin</h2>
              </div>
            </div>
            <form className="stacked-form" onSubmit={createAdmin}>
              <label>
                Admin email
                <input
                  type="email"
                  value={form.email}
                  onChange={(event) => setForm({ ...form, email: event.target.value })}
                  required
                />
              </label>
              <label>
                Organization name
                <input
                  value={form.organization_name}
                  onChange={(event) => setForm({ ...form, organization_name: event.target.value })}
                  required
                />
              </label>
              <label>
                Initial password
                <input
                  type="password"
                  value={form.password}
                  onChange={(event) => setForm({ ...form, password: event.target.value })}
                  minLength={12}
                  autoComplete="new-password"
                  required
                />
              </label>
              <small className="form-hint">
                Each admin receives a separate organization. They must add their own LLM model and
                API key after signing in.
              </small>
              <button className="primary" type="submit" disabled={busy}>
                {busy ? 'Creating…' : 'Create admin'}
              </button>
            </form>
          </section>
          <section className="panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Tenants</p>
                <h2>Organizations</h2>
              </div>
              <span className="count">{admins.length}</span>
            </div>
            <div className="list">
              {orderedAdmins.map((admin) => {
                const approvalStatus = admin.organization_approval_status || 'approved'
                return (
                  <article className="list-item" key={admin.id}>
                    <div className="list-item-heading">
                      <strong>{admin.organization_name}</strong>
                      <div className="status-group">
                        <span className={`status approval-${approvalStatus}`}>
                          {ORG_APPROVAL_LABELS[approvalStatus] || approvalStatus}
                        </span>
                        {approvalStatus === 'approved' && (
                          <span className="status">
                            {admin.llm_api_key_configured ? 'LLM ready' : 'LLM setup needed'}
                          </span>
                        )}
                      </div>
                    </div>
                    <p>{admin.email}</p>
                    <small>{admin.llm_model || 'No model configured'}</small>
                    {approvalStatus !== 'approved' && (
                      <div className="approval-actions">
                        <button
                          className="primary"
                          type="button"
                          disabled={busy}
                          onClick={() => void updateOrganizationApproval(admin, 'approve')}
                        >
                          Approve
                        </button>
                        {approvalStatus === 'pending' && (
                          <button
                            className="action-button danger"
                            type="button"
                            disabled={busy}
                            onClick={() => void updateOrganizationApproval(admin, 'reject')}
                          >
                            Reject
                          </button>
                        )}
                      </div>
                    )}
                  </article>
                )
              })}
              {!orderedAdmins.length && (
                <p className="empty">No tenant admins have been created.</p>
              )}
            </div>
          </section>
        </div>
      </main>
    </div>
  )
}

function App() {
  const inviteInterviewId = new URLSearchParams(window.location.search).get('interview_id') || ''
  const [token, setToken] = useState(() =>
    inviteInterviewId ? '' : localStorage.getItem('admin_token') || '',
  )
  const [candidateToken, setCandidateToken] = useState(
    () => (inviteInterviewId ? '' : localStorage.getItem('candidate_token')) || '',
  )
  const [candidateInterviewId, setCandidateInterviewId] = useState(
    () => (inviteInterviewId ? '' : localStorage.getItem('candidate_interview_id')) || '',
  )
  const [candidateName, setCandidateName] = useState(
    () => (inviteInterviewId ? '' : localStorage.getItem('candidate_name')) || '',
  )
  const [authMode, setAuthMode] = useState(() => (inviteInterviewId ? 'candidate' : 'admin'))
  const [login, setLogin] = useState({ email: '', password: '' })
  const [organizationRegister, setOrganizationRegister] = useState({
    organization_name: '',
    email: '',
    password: '',
  })
  const [candidateJoin, setCandidateJoin] = useState({
    interview_id: inviteInterviewId,
    password: '',
  })
  const [events, setEvents] = useState([])
  const [selectedEventId, setSelectedEventId] = useState('')
  const [subEvents, setSubEvents] = useState([])
  const [candidates, setCandidates] = useState([])
  const [pastInterviews, setPastInterviews] = useState([])
  const [pastInterviewSubEventId, setPastInterviewSubEventId] = useState('')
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
  const [recordingPreview, setRecordingPreview] = useState(null)
  const [reportPreview, setReportPreview] = useState(null)
  const [adminProfile, setAdminProfile] = useState(null)
  const [organizationModel, setOrganizationModel] = useState('')
  const [organizationApiKey, setOrganizationApiKey] = useState('')
  const [supportedLLMModels, setSupportedLLMModels] = useState([])
  const [savingOrganizationSettings, setSavingOrganizationSettings] = useState(false)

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
  const completedPastInterviews = pastInterviews.filter(
    (interview) => interview.final_status === 'completed',
  )
  const scoredPastInterviews = pastInterviews.filter(
    (interview) => typeof interview.total_score === 'number',
  )
  const averageInterviewScore = scoredPastInterviews.length
    ? scoredPastInterviews.reduce((total, interview) => total + (interview.total_score || 0), 0) /
      scoredPastInterviews.length
    : null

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
      setAdminProfile(null)
      setToken(body.access_token)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function registerOrganization(event) {
    event.preventDefault()
    setToast(null)
    setLoadingTask('Registering organization')
    setLoadingTarget('register')
    try {
      const body = await api('/auth/admin/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          organization_name: organizationRegister.organization_name.trim(),
          email: organizationRegister.email.trim(),
          password: organizationRegister.password,
        }),
      })
      localStorage.setItem('admin_token', body.access_token)
      setOrganizationRegister({ organization_name: '', email: '', password: '' })
      setAdminProfile(null)
      setAuthMode('admin')
      setToken(body.access_token)
      showToast('success', 'Organization submitted. Pending super admin approval.')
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
      localStorage.setItem('candidate_name', body.candidate_name)
      setCandidateInterviewId(interviewId)
      setCandidateName(body.candidate_name)
      setCandidateToken(body.access_token)
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function copyInterviewLink(person) {
    const link = `${window.location.origin}/?interview_id=${encodeURIComponent(person.interview_id)}`
    try {
      await navigator.clipboard.writeText(link)
      showToast('success', 'Interview link copied.')
    } catch {
      showToast('error', 'Could not copy the interview link. Use the visible link instead.')
    }
  }

  function logoutCandidate() {
    localStorage.removeItem('candidate_token')
    localStorage.removeItem('candidate_interview_id')
    localStorage.removeItem('candidate_name')
    setCandidateToken('')
    setCandidateInterviewId('')
    setCandidateName('')
    setCandidateJoin({ interview_id: '', password: '' })
    setAuthMode('admin')
  }

  const logout = useCallback(() => {
    localStorage.removeItem('admin_token')
    setToken('')
    setAdminProfile(null)
    setSupportedLLMModels([])
    setEvents([])
    setSelectedEventId('')
    setKnownCandidates([])
    setCandidateDirectoryLoaded(false)
    setPastInterviews([])
    setPastInterviewSubEventId('')
    setScoreDetails(null)
    setResumePreview(null)
  }, [])

  useEffect(() => {
    if (!token || candidateToken) return undefined
    let active = true
    api('/auth/admin/me', { headers })
      .then((profile) => {
        if (!active) return
        setAdminProfile(profile)
        setOrganizationModel(profile.llm_model || '')
      })
      .catch((requestError) => {
        if (!active) return
        logout()
        showToast('error', requestError.message)
      })
    return () => {
      active = false
    }
  }, [api, candidateToken, headers, logout, token])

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

  const loadPastInterviews = useCallback(
    async (eventId, subEventId = '') => {
      try {
        const params = new URLSearchParams({ event_id: eventId })
        if (subEventId) params.set('sub_event_id', subEventId)
        setPastInterviews(
          await api(`/admin/interviews?${params.toString()}`, {
            headers,
          }),
        )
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

  async function saveOrganizationLLMSettings(event) {
    event.preventDefault()
    setSavingOrganizationSettings(true)
    try {
      const settings = await api('/admin/llm-settings', {
        method: 'PUT',
        headers,
        body: JSON.stringify({
          model: organizationModel,
          api_key: organizationApiKey.trim() || null,
        }),
      })
      setAdminProfile((profile) => ({
        ...profile,
        llm_model: settings.model,
        llm_api_key_configured: settings.api_key_configured,
      }))
      setOrganizationApiKey('')
      showToast('success', 'LLM settings saved.')
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setSavingOrganizationSettings(false)
    }
  }

  const loadSupportedLLMModels = useCallback(async () => {
    try {
      const models = await api('/admin/llm-settings/models', { headers })
      setSupportedLLMModels(Array.isArray(models) ? models : [])
    } catch (requestError) {
      showToast('error', requestError.message)
    }
  }, [api, headers])

  const refreshAdminProfile = useCallback(async () => {
    if (!token || candidateToken) return
    try {
      const profile = await api('/auth/admin/me', { headers })
      setAdminProfile(profile)
      setOrganizationModel(profile.llm_model || '')
    } catch (requestError) {
      showToast('error', requestError.message)
    }
  }, [api, candidateToken, headers, token])

  const isOrganizationApproved =
    !adminProfile?.organization_approval_status ||
    adminProfile.organization_approval_status === 'approved'

  useEffect(() => {
    if (
      token &&
      adminProfile &&
      !candidateToken &&
      !adminProfile.is_super_admin &&
      isOrganizationApproved
    ) {
      void loadEvents()
      void loadSupportedLLMModels()
    }
  }, [
    adminProfile,
    candidateToken,
    isOrganizationApproved,
    loadEvents,
    loadSupportedLLMModels,
    token,
  ])

  useEffect(() => {
    if (
      token &&
      adminProfile &&
      !adminProfile.is_super_admin &&
      isOrganizationApproved &&
      !candidateToken &&
      selectedEventId
    ) {
      void loadEventDetails(selectedEventId)
    }
  }, [
    adminProfile,
    candidateToken,
    isOrganizationApproved,
    loadEventDetails,
    selectedEventId,
    token,
  ])

  useEffect(() => {
    if (
      token &&
      adminProfile &&
      !adminProfile.is_super_admin &&
      isOrganizationApproved &&
      !candidateToken &&
      selectedEventId
    ) {
      void loadPastInterviews(selectedEventId, pastInterviewSubEventId)
    }
  }, [
    adminProfile,
    candidateToken,
    isOrganizationApproved,
    loadPastInterviews,
    pastInterviewSubEventId,
    selectedEventId,
    token,
  ])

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

  async function viewInterviewReport(person) {
    setToast(null)
    setLoadingTask('Loading report')
    setLoadingTarget(`report:${person.id}`)
    try {
      const report = await api(`/candidates/${person.id}/report`, { headers })
      setReportPreview({ candidateName: person.name, assignmentId: person.id, report })
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function downloadAdminReportPdf(person) {
    try {
      const response = await fetch(`${API_URL}/candidates/${person.id}/report.pdf`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!response.ok) throw new Error('Could not download the report PDF.')
      const blob = await response.blob()
      const url = window.URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `interview-report-${person.interview_id}.pdf`
      link.click()
      window.URL.revokeObjectURL(url)
    } catch (requestError) {
      showToast('error', requestError.message)
    }
  }

  async function viewInterviewRecording(person) {
    setToast(null)
    setLoadingTask('Loading interview recording')
    setLoadingTarget(`recording:${person.id}`)
    try {
      const result = await api(`/candidates/${person.id}/recording`, { headers })
      setRecordingPreview({
        candidateName: person.name,
        signedUrl: result.signed_url,
        expiresIn: result.expires_in,
        fileSize: result.file_size,
      })
    } catch (requestError) {
      showToast('error', requestError.message)
    } finally {
      setLoadingTask('')
      setLoadingTarget('')
    }
  }

  async function refreshCandidateInterview(person) {
    const confirmed = window.confirm(
      `Refresh ${person.name}'s interview? This permanently deletes all interview questions, answers, and the recording.`,
    )
    if (!confirmed) return

    setToast(null)
    setLoadingTask('Refreshing interview')
    setLoadingTarget(`interview:${person.id}`)
    try {
      await api(`/candidates/${person.id}/interview/refresh`, {
        method: 'POST',
        headers,
      })
      showToast('success', 'Interview refreshed. The candidate can use the same link again.')
      if (selectedEventId) await loadEventDetails(selectedEventId)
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
        candidateName={candidateName}
        onSignOut={logoutCandidate}
      />
    )
  }

  if (!token) {
    return (
      <main className="login-page">
        <section className="login-card">
          <div className="brand-mark">AI</div>
          <p className="eyebrow">
            {authMode === 'admin'
              ? 'Admin portal'
              : authMode === 'register'
                ? 'Add organization'
                : 'Candidate portal'}
          </p>
          <h1>AI Interview Portal</h1>
          <p className="muted">
            {authMode === 'admin'
              ? 'Sign in to manage events and candidates.'
              : authMode === 'register'
                ? 'Register your organization. Access begins once the super admin approves it.'
                : 'Join your interview using the interview ID and password provided to you.'}
          </p>
          <Toast toast={toast} onDismiss={() => setToast(null)} />
          <form
            onSubmit={
              authMode === 'admin'
                ? loginAdmin
                : authMode === 'register'
                  ? registerOrganization
                  : joinCandidate
            }
          >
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
            ) : authMode === 'register' ? (
              <>
                <label>
                  Organization name
                  <input
                    value={organizationRegister.organization_name}
                    onChange={(event) =>
                      setOrganizationRegister({
                        ...organizationRegister,
                        organization_name: event.target.value,
                      })
                    }
                    required
                  />
                </label>
                <label>
                  Admin email
                  <input
                    type="email"
                    value={organizationRegister.email}
                    onChange={(event) =>
                      setOrganizationRegister({
                        ...organizationRegister,
                        email: event.target.value,
                      })
                    }
                    required
                  />
                </label>
                <label>
                  Password
                  <input
                    type="password"
                    value={organizationRegister.password}
                    onChange={(event) =>
                      setOrganizationRegister({
                        ...organizationRegister,
                        password: event.target.value,
                      })
                    }
                    minLength={12}
                    autoComplete="new-password"
                    required
                  />
                </label>
              </>
            ) : (
              <>
                {inviteInterviewId ? (
                  <p className="muted">
                    Interview ID: <strong>{inviteInterviewId}</strong>
                  </p>
                ) : (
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
                )}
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
              {loadingTarget === 'login' ||
              loadingTarget === 'register' ||
              loadingTarget === 'candidate-join' ? (
                <span className="button-loader">
                  <span className="loading-spinner" />
                  {authMode === 'admin'
                    ? 'Signing in…'
                    : authMode === 'register'
                      ? 'Submitting…'
                      : 'Joining…'}
                </span>
              ) : authMode === 'admin' ? (
                'Sign in'
              ) : authMode === 'register' ? (
                'Add organization'
              ) : (
                'Join interview'
              )}
            </button>
          </form>
          <div className="portal-switch-group">
            {authMode === 'admin' ? (
              <>
                <button
                  className="portal-switch"
                  type="button"
                  onClick={() => {
                    setAuthMode('register')
                    setToast(null)
                  }}
                >
                  New organization? Add your organization
                </button>
                <button
                  className="portal-switch"
                  type="button"
                  onClick={() => {
                    setAuthMode('candidate')
                    setToast(null)
                  }}
                >
                  Candidate? Join an interview
                </button>
              </>
            ) : (
              <>
                <button
                  className="portal-switch"
                  type="button"
                  onClick={() => {
                    setAuthMode('admin')
                    setToast(null)
                  }}
                >
                  Admin? Sign in here
                </button>
                {authMode === 'register' && (
                  <button
                    className="portal-switch"
                    type="button"
                    onClick={() => {
                      setAuthMode('candidate')
                      setToast(null)
                    }}
                  >
                    Candidate? Join an interview
                  </button>
                )}
              </>
            )}
          </div>
        </section>
      </main>
    )
  }

  if (!adminProfile) {
    return (
      <main className="login-page">
        <p className="muted" role="status">
          Loading your admin account…
        </p>
      </main>
    )
  }

  if (adminProfile.is_super_admin) {
    return <SuperAdminDashboard token={token} onSignOut={logout} />
  }

  if (!isOrganizationApproved) {
    const isRejected = adminProfile.organization_approval_status === 'rejected'
    return (
      <main className="login-page">
        <section className="login-card">
          <div className="brand-mark">AI</div>
          <p className="eyebrow">Organization status</p>
          <h1>
            {isRejected ? 'Organization registration rejected' : 'Organization pending approval'}
          </h1>
          <span className={`status approval-${adminProfile.organization_approval_status}`}>
            {ORG_APPROVAL_LABELS[adminProfile.organization_approval_status] ||
              adminProfile.organization_approval_status}
          </span>
          <p className="muted" style={{ marginTop: 16 }}>
            <strong>{adminProfile.organization_name}</strong> ({adminProfile.email}){' '}
            {isRejected
              ? 'was not approved by the super admin. Please contact the administrator for help.'
              : 'is pending for super admin approval. Once approved, you will be able to sign in and configure your workspace.'}
          </p>
          <Toast toast={toast} onDismiss={() => setToast(null)} />
          <div className="approval-actions" style={{ marginTop: 24 }}>
            <button
              className="primary"
              type="button"
              disabled={pendingRequests > 0}
              onClick={() => void refreshAdminProfile()}
            >
              Check status
            </button>
            <button className="secondary" type="button" onClick={logout}>
              Sign out
            </button>
          </div>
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

        <section className="panel organization-llm-panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Organization settings</p>
              <h2>AI model configuration</h2>
            </div>
            <span
              className={`status ${adminProfile.llm_api_key_configured ? 'shortlisted' : 'pending'}`}
            >
              {adminProfile.llm_api_key_configured ? 'API key saved' : 'Setup required'}
            </span>
          </div>
          <p className="muted">
            Bring your own Groq API key and select a supported model for{' '}
            {adminProfile.organization_name}. The key and model availability are verified before
            saving, encrypted at rest, and never displayed after saving.
          </p>
          <form
            className="inline-form organization-llm-form"
            onSubmit={saveOrganizationLLMSettings}
          >
            <label>
              Model
              <select
                value={organizationModel}
                onChange={(event) => setOrganizationModel(event.target.value)}
                required
              >
                <option value="">Select a model</option>
                {supportedLLMModels.map((modelOption) => (
                  <option key={modelOption.id} value={modelOption.id}>
                    {modelOption.label}
                  </option>
                ))}
                {organizationModel &&
                  !supportedLLMModels.some(
                    (modelOption) => modelOption.id === organizationModel,
                  ) && <option value={organizationModel}>{organizationModel}</option>}
              </select>
            </label>
            <label>
              Groq API key
              <input
                type="password"
                value={organizationApiKey}
                onChange={(event) => setOrganizationApiKey(event.target.value)}
                placeholder={
                  adminProfile.llm_api_key_configured
                    ? 'Leave blank to keep the saved Groq API key'
                    : 'Enter your Groq API key (gsk_...)'
                }
                autoComplete="new-password"
                required={!adminProfile.llm_api_key_configured}
              />
            </label>
            <button
              className="primary"
              type="submit"
              disabled={savingOrganizationSettings || pendingRequests > 0}
            >
              {savingOrganizationSettings ? 'Verifying & saving…' : 'Save LLM settings'}
            </button>
          </form>
        </section>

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
                setPastInterviews([])
                setPastInterviewSubEventId('')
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
          <>
            <section className="panel past-interviews-panel">
              <div className="panel-header past-interviews-header">
                <div>
                  <p className="eyebrow">Analytics</p>
                  <h2>Past interviews</h2>
                </div>
                <label className="past-interview-filter">
                  <span>Sub-event</span>
                  <select
                    value={pastInterviewSubEventId}
                    onChange={(event) => setPastInterviewSubEventId(event.target.value)}
                  >
                    <option value="">All sub-events</option>
                    {subEvents.map((role) => (
                      <option key={role.id} value={String(role.id)}>
                        {role.title}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="interview-insights" aria-label="Interview insights">
                <article>
                  <span>Total interviews</span>
                  <strong>{pastInterviews.length}</strong>
                </article>
                <article>
                  <span>Completed</span>
                  <strong>{completedPastInterviews.length}</strong>
                </article>
                <article>
                  <span>Average score</span>
                  <strong>
                    {averageInterviewScore === null ? '—' : averageInterviewScore.toFixed(1)}
                  </strong>
                </article>
                <article>
                  <span>Completion rate</span>
                  <strong>
                    {pastInterviews.length
                      ? `${Math.round((completedPastInterviews.length / pastInterviews.length) * 100)}%`
                      : '—'}
                  </strong>
                </article>
              </div>

              <div className="score-chart" aria-label="Interview score chart">
                {scoredPastInterviews.map((interview) => (
                  <div className="score-chart-row" key={interview.interview_id}>
                    <span title={interview.candidate_name}>{interview.candidate_name}</span>
                    <div className="score-chart-track">
                      <div
                        className="score-chart-bar"
                        style={{ width: `${Math.max(0, Math.min(100, interview.total_score))}%` }}
                      />
                    </div>
                    <strong>{interview.total_score.toFixed(1)}</strong>
                  </div>
                ))}
                {!scoredPastInterviews.length && (
                  <p className="empty chart-empty">No scored interviews for this filter.</p>
                )}
              </div>

              <div className="table-wrap past-interviews-table">
                <table>
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Sub-event</th>
                      <th>Status</th>
                      <th>Resume score</th>
                      <th>Interview score</th>
                      <th>Started</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pastInterviews.map((interview) => (
                      <tr key={interview.interview_id}>
                        <td>
                          <strong>{interview.candidate_name}</strong>
                          <small>{interview.candidate_email}</small>
                        </td>
                        <td>{interview.sub_event_title || 'Unassigned'}</td>
                        <td>
                          <span
                            className={`status interview-status interview_${interview.final_status}`}
                          >
                            {INTERVIEW_STATUS_LABELS[
                              interview.ended_at
                                ? 'interview_completed'
                                : interview.started_at
                                  ? 'interview_started'
                                  : 'not_started'
                            ] || interview.final_status}
                          </span>
                        </td>
                        <td>
                          {typeof interview.resume_score === 'number'
                            ? `${interview.resume_score.toFixed(1)}%`
                            : 'Not scored'}
                        </td>
                        <td>
                          {typeof interview.total_score === 'number'
                            ? interview.total_score.toFixed(1)
                            : 'Pending'}
                        </td>
                        <td>
                          {interview.started_at
                            ? new Date(interview.started_at).toLocaleString()
                            : '—'}
                        </td>
                        <td>
                          <button
                            className="action-button"
                            type="button"
                            onClick={() =>
                              void viewInterviewReport({
                                id: interview.assignment_id,
                                name: interview.candidate_name,
                              })
                            }
                          >
                            View report
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!pastInterviews.length && (
                  <p className="empty table-empty">No past interviews for this filter.</p>
                )}
              </div>
            </section>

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
                        onChange={(event) =>
                          setCandidate({ ...candidate, name: event.target.value })
                        }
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
                        <th>Candidate status</th>
                        <th>Interview status</th>
                        <th>Resume score</th>
                        <th>Skills</th>
                        <th>Resume</th>
                        <th>Interview link</th>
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
                            <span className={`status interview-status ${person.interview_status}`}>
                              {INTERVIEW_STATUS_LABELS[person.interview_status] ||
                                person.interview_status}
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
                            {person.status === 'shortlisted' && !person.interview_started ? (
                              <div className="interview-link-actions">
                                <a
                                  href={`/?interview_id=${encodeURIComponent(person.interview_id)}`}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  Open link
                                </a>
                                <button
                                  className="action-button"
                                  type="button"
                                  onClick={() => void copyInterviewLink(person)}
                                >
                                  Copy link
                                </button>
                              </div>
                            ) : person.interview_started ? (
                              <span className="muted">Interview started · link disabled</span>
                            ) : (
                              <span className="muted">Available after shortlisting</span>
                            )}
                          </td>
                          <td>
                            <div className="item-actions">
                              <button
                                className="action-button"
                                type="button"
                                disabled={
                                  pendingRequests > 0 ||
                                  (!person.interview_started && !person.recording_available)
                                }
                                onClick={() => void refreshCandidateInterview(person)}
                              >
                                {loadingTarget === `interview:${person.id}` ? (
                                  <span className="button-loader">
                                    <span className="loading-spinner" />
                                    Refreshing…
                                  </span>
                                ) : (
                                  'Refresh interview'
                                )}
                              </button>
                              <button
                                className="action-button"
                                type="button"
                                disabled={pendingRequests > 0 || !person.recording_available}
                                onClick={() => viewInterviewRecording(person)}
                              >
                                {loadingTarget === `recording:${person.id}` ? (
                                  <span className="button-loader">
                                    <span className="loading-spinner" />
                                    Loading…
                                  </span>
                                ) : (
                                  'View recording'
                                )}
                              </button>
                              <button
                                className="action-button"
                                type="button"
                                disabled={
                                  pendingRequests > 0 || person.interview_status === 'not_started'
                                }
                                onClick={() => viewInterviewReport(person)}
                              >
                                {loadingTarget === `report:${person.id}` ? (
                                  <span className="button-loader">
                                    <span className="loading-spinner" />
                                    Loading…
                                  </span>
                                ) : (
                                  'View report'
                                )}
                              </button>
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
          </>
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
        {reportPreview && (
          <div className="modal-backdrop" onMouseDown={() => setReportPreview(null)}>
            <section
              className="edit-modal report-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="report-preview-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="resume-modal-header">
                <div>
                  <h2 id="report-preview-title">Interview report card</h2>
                  <p>{reportPreview.candidateName}</p>
                </div>
                <button
                  className="action-button"
                  type="button"
                  aria-label="Close interview report"
                  onClick={() => setReportPreview(null)}
                >
                  Close
                </button>
              </header>
              <div className="report-summary">
                <div>
                  <span>Role</span>
                  <strong>{reportPreview.report.role_title || 'Not assigned'}</strong>
                </div>
                <div>
                  <span>Resume score</span>
                  <strong>
                    {typeof reportPreview.report.resume_score === 'number'
                      ? `${reportPreview.report.resume_score.toFixed(1)}%`
                      : 'Pending'}
                  </strong>
                </div>
                <div>
                  <span>Interview score</span>
                  <strong>
                    {typeof reportPreview.report.total_score === 'number'
                      ? `${reportPreview.report.total_score.toFixed(1)} / 100`
                      : 'Pending'}
                  </strong>
                </div>
                <div>
                  <span>Status</span>
                  <strong>{reportPreview.report.final_status}</strong>
                </div>
              </div>
              <div className="report-question-list">
                {reportPreview.report.questions.map((item, index) => (
                  <article className="report-question" key={item.question_id}>
                    <header>
                      <strong>
                        {index + 1}. {item.skill} · {formatDifficultyLabel(item.difficulty)}
                      </strong>
                      <span>{formatQuestionScore(item)}</span>
                    </header>
                    <p>
                      <b>Question:</b> {item.question_text}
                    </p>
                    <p>
                      <b>Answer:</b> {item.answer_text || 'No answer submitted'}
                    </p>
                    <p>
                      <b>Justification:</b> {formatQuestionJustification(item)}
                    </p>
                  </article>
                ))}
              </div>
              <footer className="resume-modal-footer">
                <span>Interview ID: {reportPreview.report.interview_identifier}</span>
                <button
                  className="secondary"
                  type="button"
                  onClick={() =>
                    void downloadAdminReportPdf({
                      id: reportPreview.assignmentId,
                      interview_id: reportPreview.report.interview_identifier,
                    })
                  }
                >
                  Download PDF
                </button>
              </footer>
            </section>
          </div>
        )}
        {recordingPreview && (
          <div className="modal-backdrop" onMouseDown={() => setRecordingPreview(null)}>
            <section
              className="edit-modal recording-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="recording-preview-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="resume-modal-header">
                <div>
                  <h2 id="recording-preview-title">Interview recording</h2>
                  <p>{recordingPreview.candidateName}</p>
                </div>
                <button
                  className="action-button"
                  type="button"
                  aria-label="Close interview recording"
                  onClick={() => setRecordingPreview(null)}
                >
                  Close
                </button>
              </header>
              <video
                className="interview-recording-player"
                src={recordingPreview.signedUrl}
                controls
                playsInline
                preload="metadata"
              >
                Your browser cannot play this interview recording.
              </video>
              <footer className="resume-modal-footer">
                <span>
                  {(recordingPreview.fileSize / (1024 * 1024)).toFixed(2)} MiB · Secure link expires
                  in {Math.ceil(recordingPreview.expiresIn / 60)} minutes.
                </span>
                <a href={recordingPreview.signedUrl} target="_blank" rel="noreferrer">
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
