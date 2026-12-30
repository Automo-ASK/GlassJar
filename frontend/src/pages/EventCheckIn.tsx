import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router-dom'
import jsQR from 'jsqr'
import { Camera, CameraOff, ChevronLeft } from 'lucide-react'
import Button from '../components/ui/Button'
import ErrorState from '../components/ui/ErrorState'
import LoadingState from '../components/ui/LoadingState'
import { checkInTicket, getEvent } from '../lib/api'
import { clockTime, errorText, groupCode } from '../lib/events'
import type { CheckInResult, ManagedEvent } from '../lib/types'

const SCAN_INTERVAL_MS = 150
const FRAME_WIDTH = 480
// A ticket held in front of the camera is read many times a second. It only
// counts as a new scan after leaving the frame for this long; otherwise a
// guest just admitted would immediately flash up as "already used".
const RESCAN_GAP_MS = 2000

const OUTCOME: Record<CheckInResult['result'], { title: string; className: string }> = {
  admitted: { title: 'Let them in', className: 'bg-teal-400' },
  already_used: { title: 'Already used', className: 'bg-rose-600 text-white' },
  void: { title: 'Voided ticket', className: 'bg-rose-600 text-white' },
  not_found: { title: 'Not a ticket for this event', className: 'bg-rose-600 text-white' },
}

export default function EventCheckIn() {
  const { eventId: rawEventId } = useParams<{ eventId: string }>()
  const eventId = Number(rawEventId)

  const [event, setEvent] = useState<ManagedEvent | null>(null)
  const [error, setError] = useState('')
  const [result, setResult] = useState<CheckInResult | null>(null)
  const [submitError, setSubmitError] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [cameraOn, setCameraOn] = useState(false)
  const [cameraError, setCameraError] = useState('')
  const videoRef = useRef<HTMLVideoElement>(null)
  const inFlight = useRef(false)

  const load = useCallback(async () => {
    try {
      setEvent(await getEvent(eventId))
      setError('')
    } catch (e: unknown) {
      setError(errorText(e, 'Failed to load event'))
    }
  }, [eventId])

  useEffect(() => { load() }, [load])

  /** Resolves true once the server has answered, whatever the answer was. */
  const submit = useCallback(async (raw: string): Promise<boolean> => {
    if (inFlight.current) return false
    inFlight.current = true
    setBusy(true)
    setSubmitError('')
    try {
      const outcome = await checkInTicket(eventId, raw)
      setResult(outcome)
      navigator.vibrate?.(outcome.result === 'admitted' ? 80 : [80, 60, 80])
      if (outcome.result === 'admitted') {
        setEvent((prev) => prev && { ...prev, checked_in: prev.checked_in + 1 })
      }
      return true
    } catch (e: unknown) {
      setResult(null)
      setSubmitError(errorText(e, 'Could not reach the server. Nobody was checked in.'))
      return false
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }, [eventId])

  useEffect(() => {
    if (!cameraOn) return
    let stream: MediaStream | null = null
    let timer: number | undefined
    let stopped = false
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    let lastCode = ''
    let lastSeen = 0

    const scan = async () => {
      const video = videoRef.current
      if (video && ctx && video.videoWidth > 0) {
        canvas.width = FRAME_WIDTH
        canvas.height = Math.round((video.videoHeight / video.videoWidth) * FRAME_WIDTH)
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
        const frame = ctx.getImageData(0, 0, canvas.width, canvas.height)
        const found = jsQR(frame.data, frame.width, frame.height, { inversionAttempts: 'dontInvert' })?.data
        if (found) {
          const isNew = found !== lastCode || Date.now() - lastSeen > RESCAN_GAP_MS
          // A failed request leaves lastCode clear so the same ticket retries.
          if (isNew) lastCode = (await submit(found)) ? found : ''
          lastSeen = Date.now()
        }
      }
      if (!stopped) timer = window.setTimeout(scan, SCAN_INTERVAL_MS)
    }

    ;(async () => {
      try {
        if (!navigator.mediaDevices) throw new Error('insecure')
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } })
        if (stopped || !videoRef.current) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        videoRef.current.srcObject = stream
        await videoRef.current.play()
        scan()
      } catch {
        if (stopped) return
        setCameraError('Could not open the camera. Allow camera access in your browser, or type the code below.')
        setCameraOn(false)
      }
    })()

    return () => {
      stopped = true
      clearTimeout(timer)
      stream?.getTracks().forEach((t) => t.stop())
    }
  }, [cameraOn, submit])

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (code.trim() && (await submit(code))) setCode('')
  }

  if (error) return <ErrorState message={error} onRetry={load} />
  if (!event) return <LoadingState />

  const outcome = result && OUTCOME[result.result]

  return (
    <div className="mx-auto flex max-w-md flex-col gap-5">
      <div>
        <Link to={`/events/${eventId}`} className="flex items-center gap-1 text-[13px] text-on-surface-variant hover:text-primary">
          <ChevronLeft size={14} /> {event.title}
        </Link>
        <div className="mt-2 flex items-baseline justify-between">
          <h1 className="text-[28px] font-bold tracking-tight">Check in</h1>
          <p className="text-[14px]"><b>{event.checked_in}</b> of {event.tickets_sold} in</p>
        </div>
      </div>

      <div role="status" aria-live="assertive">
        {outcome && result && (
          <div className={`border-4 border-black p-5 ${outcome.className}`}>
            <p className="text-[24px] font-bold">{outcome.title}</p>
            {result.buyer_name && <p className="mt-1 text-[16px]">{result.buyer_name} · {result.ticket_type_name}</p>}
            {result.result === 'already_used' && result.checked_in_at && (
              <p className="text-[14px]">
                Checked in at {clockTime(result.checked_in_at)}
              </p>
            )}
            <p className="mt-1 font-mono text-[13px]">{groupCode(result.code)}</p>
          </div>
        )}
        {submitError && (
          <div className="border-2 border-error bg-error-container p-4 text-[14px] font-bold text-error">{submitError}</div>
        )}
      </div>

      {cameraOn && (
        <video ref={videoRef} muted playsInline className="aspect-square w-full border-4 border-black bg-black object-cover" />
      )}
      {cameraError && <p className="text-[13px] font-bold text-error">{cameraError}</p>}
      <Button variant={cameraOn ? 'white' : 'primary'} size="lg" fullWidth
        onClick={() => { setCameraError(''); setCameraOn((on) => !on) }}>
        {cameraOn ? <><CameraOff size={16} /> Stop camera</> : <><Camera size={16} /> Scan with camera</>}
      </Button>

      <form onSubmit={handleSubmit} className="flex flex-col gap-2 border-2 border-black bg-white p-4">
        <label htmlFor="code" className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Or type the ticket code</label>
        <div className="flex gap-2">
          <input id="code" value={code} onChange={(e) => setCode(e.target.value.toUpperCase())}
            autoComplete="off" autoCapitalize="characters" spellCheck={false} placeholder="K7QF2-M9XRT" maxLength={64}
            className="min-w-0 flex-1 border-2 border-black px-3 py-2 font-mono text-[16px] uppercase focus:shadow-neo-sm focus:outline-none" />
          <Button type="submit" variant="black" loading={busy} disabled={!code.trim()}>Check in</Button>
        </div>
      </form>
    </div>
  )
}
