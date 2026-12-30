import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { QRCodeSVG } from 'qrcode.react'
import { AlertTriangle, Building2, CalendarDays, Check, Copy, MapPin } from 'lucide-react'
import Badge from '../components/ui/Badge'
import Button from '../components/ui/Button'
import ErrorState from '../components/ui/ErrorState'
import LoadingState from '../components/ui/LoadingState'
import { getPublicOrder, syncPublicOrder } from '../lib/api'
import { clockTime, errorText, eventDate, groupCode, naira } from '../lib/events'
import type { PublicOrder } from '../lib/types'

/** The buyer's page: payment instructions first, then the tickets. The link
 *  itself is the credential, so we keep telling them to save it. */
export default function TicketOrder() {
  const { orderToken = '' } = useParams<{ orderToken: string }>()
  const [order, setOrder] = useState<PublicOrder | null>(null)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState('')
  const [checking, setChecking] = useState(false)
  const [checkNote, setCheckNote] = useState('')

  const load = useCallback(async () => {
    try {
      setOrder(await getPublicOrder(orderToken))
      setError('')
    } catch (e: unknown) {
      setError(errorText(e, 'We could not find that ticket.'))
    }
  }, [orderToken])

  useEffect(() => { load() }, [load])

  // Keep checking while money may still arrive, more slowly once the hold is gone.
  const pollMs = order?.status !== 'pending' ? null : order.hold_expired ? 30000 : 5000
  useEffect(() => {
    if (pollMs === null) return
    const timer = window.setInterval(load, pollMs)
    return () => clearInterval(timer)
  }, [pollMs, load])

  const copy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(key)
      setTimeout(() => setCopied(''), 2000)
    } catch { /* the text is on screen to copy by hand */ }
  }

  const checkNow = async () => {
    setChecking(true); setCheckNote('')
    try {
      const latest = await syncPublicOrder(orderToken)
      setOrder(latest)
      if (latest.status === 'pending') setCheckNote('Not in yet. Bank transfers can take a few minutes, and this page keeps checking.')
    } catch (e: unknown) {
      setCheckNote(errorText(e, 'Could not check just now. This page keeps checking.'))
    } finally { setChecking(false) }
  }

  // A failed poll must not wipe tickets that are already on screen.
  if (!order) {
    return error
      ? <div className="mx-auto max-w-lg px-4 py-10"><ErrorState message={error} onRetry={load} /></div>
      : <LoadingState />
  }

  const saveLink = (
    <div className="border-2 border-black bg-gold-400 p-4">
      <p className="text-[14px] font-bold">Save this page's link</p>
      <p className="mb-3 mt-1 text-[13px]">It's the only way back to your tickets. Anyone with the link can use them, so don't post it.</p>
      <Button variant="white" size="sm" onClick={() => copy('link', window.location.href)}>
        {copied === 'link' ? <Check size={13} /> : <Copy size={13} />} {copied === 'link' ? 'Copied' : 'Copy ticket link'}
      </Button>
    </div>
  )

  return (
    <div className="min-h-screen bg-surface px-4 py-10">
      <div className="mx-auto flex max-w-md flex-col gap-6">
        <header>
          <p className="break-words text-[13px] text-on-surface-variant">Hosted by <b>{order.organiser_name}</b></p>
          <h1 className="mt-1 break-words text-[28px] font-bold leading-tight tracking-tight">{order.event_title}</h1>
          <div className="mt-2 flex flex-col gap-1 text-[14px]">
            <p className="flex items-center gap-2"><CalendarDays size={14} className="shrink-0 text-primary" />{eventDate(order.starts_at)}</p>
            <p className="flex items-center gap-2"><MapPin size={14} className="shrink-0 text-primary" />{order.venue}</p>
          </div>
          <p className="mt-2 text-[14px]">{order.quantity} × {order.ticket_type_name} for <b>{order.buyer_name}</b></p>
        </header>

        {order.event_status === 'cancelled' && (
          <div className="flex gap-3 border-2 border-black bg-error-container p-4 text-[14px]">
            <AlertTriangle size={18} className="shrink-0 text-error" />
            <p><b>This event has been cancelled.</b> Contact {order.organiser_name} about your refund.</p>
          </div>
        )}

        {order.status === 'pending' && !order.hold_expired && order.event_status !== 'cancelled' && (
          <>
            <div className="border-4 border-black neo-shadow-lg bg-white p-6">
              <Building2 size={28} className="mb-3 text-primary" />
              <h2 className="text-[20px] font-bold">Transfer to get your tickets</h2>
              <p className="mt-1 text-[13px] text-on-surface-variant">
                {order.hold_expires_at && <>Your seats are reserved. Pay before <b>{clockTime(order.va_expires_at ?? order.hold_expires_at)}</b>. </>}
                This page updates by itself when the money lands.
              </p>
              <dl className="mt-4 flex flex-col gap-3 border-2 border-black bg-surface-container p-4">
                <div>
                  <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-on-surface-variant">Amount</dt>
                  <dd className="text-[22px] font-bold text-primary">{naira(order.va_amount ?? order.amount)}</dd>
                  <dd className="text-[12px] text-on-surface-variant">Send exactly this. The bank rejects any other amount.</dd>
                  {order.va_amount !== null && order.va_amount > order.amount && (
                    <dd className="text-[12px] text-on-surface-variant">Includes fees.</dd>
                  )}
                </div>
                <div>
                  <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-on-surface-variant">Bank</dt>
                  <dd className="text-[15px] font-bold">{order.va_bank_name}</dd>
                </div>
                <div>
                  <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-on-surface-variant">Account number</dt>
                  <dd className="flex items-center gap-3">
                    <span className="text-[20px] font-bold tracking-[0.08em]">{order.va_account_number}</span>
                    <button onClick={() => copy('account', order.va_account_number ?? '')} aria-label="Copy account number"
                      className="border-2 border-black bg-white p-2 neo-shadow-sm neo-btn">
                      {copied === 'account' ? <Check size={14} /> : <Copy size={14} />}
                    </button>
                  </dd>
                </div>
              </dl>
              <p role="status" className="mt-4 flex items-center justify-center gap-2 text-[13px] font-bold">
                <span className="h-3 w-3 animate-spin rounded-full border-2 border-black border-t-transparent" /> Waiting for your transfer
              </p>
              <Button variant="white" size="sm" fullWidth className="mt-4" loading={checking} onClick={checkNow}>I've paid, check now</Button>
              {checkNote && <p role="status" className="mt-2 text-center text-[13px]">{checkNote}</p>}
            </div>
            {saveLink}
          </>
        )}

        {((order.status === 'pending' && order.hold_expired) || order.status === 'failed') && (
          <div className="flex flex-col gap-4 border-2 border-black bg-white p-6">
            <h2 className="text-[20px] font-bold">This order has expired</h2>
            <p className="text-[14px]">
              Don't transfer to the old account number. If you already paid, keep this link: your tickets will show up here if there are still seats, and the organisers will see your payment either way.
            </p>
            <Link to={`/e/${order.event_share_token}`} className="font-bold text-primary underline">Start a new order</Link>
          </div>
        )}

        {order.status === 'needs_review' && order.event_status !== 'cancelled' && (
          <div className="border-2 border-black bg-gold-400 p-6">
            <h2 className="text-[20px] font-bold">We got your payment</h2>
            <p className="mt-2 text-[14px]">
              It arrived after your reservation ended and the seats had gone. {order.organiser_name} has been flagged to either issue your tickets or refund you. Keep this link.
            </p>
          </div>
        )}

        {order.status === 'refunded' && (
          <div className="border-2 border-black bg-white p-6">
            <h2 className="text-[20px] font-bold">{order.amount > 0 ? 'Order refunded' : 'Order voided'}</h2>
            <p className="mt-2 text-[14px]">These tickets no longer work. Contact {order.organiser_name} if that's unexpected.</p>
          </div>
        )}

        {order.status === 'confirmed' && (
          <>
            {order.tickets.map((t, i) => (
              <article key={t.code} className="border-4 border-black neo-shadow-lg bg-white">
                <div className="flex items-center justify-between border-b-2 border-dashed border-black p-4">
                  <p className="text-[15px] font-bold">{order.ticket_type_name}</p>
                  {t.checked_in_at
                    ? <Badge color="gray">Used</Badge>
                    : <span className="font-mono text-[12px]">{i + 1} of {order.tickets.length}</span>}
                </div>
                <div className={`flex flex-col items-center gap-3 p-6 ${t.checked_in_at ? 'opacity-30' : ''}`}>
                  <QRCodeSVG value={t.code} size={220} marginSize={4} level="M" title={`Ticket ${groupCode(t.code)}`} />
                  <p className="font-mono text-[20px] font-bold tracking-[0.12em]">{groupCode(t.code)}</p>
                </div>
              </article>
            ))}
            {order.event_status !== 'cancelled' && saveLink}
          </>
        )}
      </div>
    </div>
  )
}
