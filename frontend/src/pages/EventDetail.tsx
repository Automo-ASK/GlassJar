import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  AlertTriangle, CalendarDays, Check, Copy, ExternalLink, MapPin, Pencil, RefreshCw, ScanLine,
} from 'lucide-react'
import Badge from '../components/ui/Badge'
import Button from '../components/ui/Button'
import ErrorState from '../components/ui/ErrorState'
import LoadingState from '../components/ui/LoadingState'
import EventMoney from '../components/EventMoney'
import {
  getEvent, getEventOrders, issueTicketOrder, refundTicketOrder, setEventStatus,
} from '../lib/api'
import { errorText, eventDate, naira, priceLabel } from '../lib/events'
import type { ManagedEvent, EventStatus, TicketOrder, TicketOrderStatus } from '../lib/types'
import { EventBadge } from './Events'

const ORDER_BADGE: Record<TicketOrderStatus, { color: 'green' | 'yellow' | 'red' | 'gray'; label: string }> = {
  confirmed: { color: 'green', label: 'Confirmed' },
  pending: { color: 'yellow', label: 'Awaiting payment' },
  needs_review: { color: 'red', label: 'Needs review' },
  refunded: { color: 'gray', label: 'Refunded' },
  failed: { color: 'gray', label: 'Failed' },
}

export default function EventDetail() {
  const { eventId: rawEventId } = useParams<{ eventId: string }>()
  const eventId = Number(rawEventId)
  const navigate = useNavigate()

  const [event, setEvent] = useState<ManagedEvent | null>(null)
  const [orders, setOrders] = useState<TicketOrder[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [actionError, setActionError] = useState('')
  const [busy, setBusy] = useState('')
  const [copied, setCopied] = useState('')
  const [confirming, setConfirming] = useState('') // 'cancel' or `refund-<id>`
  const [refundNote, setRefundNote] = useState('')
  const [search, setSearch] = useState('')

  const refresh = useCallback(async () => {
    const [ev, list] = await Promise.all([getEvent(eventId), getEventOrders(eventId)])
    setOrders(list)
    setEvent(ev)
  }, [eventId])

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      await refresh()
    } catch (e: unknown) {
      setError(errorText(e, 'Failed to load event'))
    } finally {
      setLoading(false)
    }
  }, [refresh])

  useEffect(() => { load() }, [load])

  const run = async (key: string, action: () => Promise<unknown>) => {
    setBusy(key)
    setActionError('')
    try {
      await action()
      setConfirming('')
      setRefundNote('')
      await refresh()
    } catch (e: unknown) {
      setActionError(errorText(e, 'That did not work'))
    } finally {
      setBusy('')
    }
  }

  const copy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(key)
      setTimeout(() => setCopied(''), 2000)
    } catch {
      setActionError(`Could not copy. The link is ${text}`)
    }
  }

  if (loading) return <LoadingState />
  if (error || !event) return <ErrorState message={error} onRetry={load} />

  const publicLink = `${window.location.origin}/e/${event.share_token}`
  const changeStatus = (status: EventStatus) => run(status, () => setEventStatus(eventId, status))
  const needle = search.trim().toLowerCase()
  const visibleOrders = needle
    ? orders.filter((o) =>
        [o.buyer_name, o.buyer_email, o.buyer_phone ?? ''].some((v) => v.toLowerCase().includes(needle)))
    : orders

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <EventBadge event={event} />
          <h1 className="mt-2 break-words text-[28px] font-bold tracking-tight">{event.title}</h1>
          <p className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-[14px] text-on-surface-variant">
            <span className="flex items-center gap-1.5"><CalendarDays size={14} />{eventDate(event.starts_at)}</span>
            <span className="flex items-center gap-1.5"><MapPin size={14} />{event.venue}</span>
          </p>
          {event.description && <p className="mt-3 max-w-2xl whitespace-pre-line text-[14px]">{event.description}</p>}
        </div>
        {event.status !== 'cancelled' && (
          <div className="flex gap-2">
            <Button variant="white" size="sm" onClick={() => navigate('edit')}><Pencil size={13} /> Edit</Button>
            <Button size="sm" onClick={() => navigate('check-in')}><ScanLine size={14} /> Check in</Button>
          </div>
        )}
      </div>

      {actionError && (
        <div role="alert" className="border-2 border-error bg-error-container p-3 text-[13px] font-bold text-error">{actionError}</div>
      )}

      {event.needs_review > 0 && (
        <div className="flex gap-3 border-2 border-black bg-gold-400 p-4 text-[13px]">
          <AlertTriangle size={18} className="shrink-0" />
          <p>
            <b>{event.needs_review} payment{event.needs_review !== 1 ? 's' : ''} need{event.needs_review === 1 ? 's' : ''} your decision.</b>{' '}
            The money arrived but there was no seat to give. Issue the tickets anyway, or send the money back and record the refund.
          </p>
        </div>
      )}

      <div className="grid grid-cols-3 border-2 border-black bg-white">
        {[
          ['Sold', String(event.tickets_sold)],
          ['Checked in', `${event.checked_in}/${event.tickets_sold}`],
          ['Revenue', naira(event.revenue)],
        ].map(([label, value], i) => (
          <div key={label} className={`p-4 ${i ? 'border-l-2 border-black' : ''}`}>
            <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-on-surface-variant">{label}</p>
            <p className="mt-1 break-words text-[18px] font-bold sm:text-[22px]">{value}</p>
          </div>
        ))}
      </div>

      {(event.revenue > 0 || event.balance !== 0) && <EventMoney event={event} onChanged={refresh} />}

      {event.status !== 'cancelled' && (
        <div className="border-2 border-black bg-white p-4">
          <p className="mb-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Public event link</p>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 truncate border-2 border-black bg-surface-container px-3 py-2 text-[13px]">{publicLink}</code>
            <Button variant="white" size="sm" onClick={() => copy('public', publicLink)}>
              {copied === 'public' ? <Check size={13} /> : <Copy size={13} />} {copied === 'public' ? 'Copied' : 'Copy'}
            </Button>
            <Button variant="white" size="sm" onClick={() => window.open(publicLink, '_blank', 'noopener')}>
              <ExternalLink size={13} /> Open
            </Button>
          </div>
        </div>
      )}

      <section className="border-2 border-black bg-white">
        <h2 className="border-b-2 border-black p-4 text-[16px] font-bold">Ticket types</h2>
        {event.ticket_types.map((t) => (
          <div key={t.id} className="border-b border-black/20 p-4 last:border-b-0">
            <div className="flex flex-wrap items-baseline justify-between gap-2 text-[14px]">
              <span><b>{t.name}</b> <span className="text-on-surface-variant">{priceLabel(t.price)}</span></span>
              <span className="text-on-surface-variant">
                {t.sold} of {t.quantity} sold{t.held > 0 && `, ${t.held} reserved`}
              </span>
            </div>
            <div className="mt-2 h-2 border border-black bg-surface-container">
              <div className="h-full bg-teal-400" style={{ width: `${Math.min(100, (t.sold / t.quantity) * 100)}%` }} />
            </div>
          </div>
        ))}
        {event.capacity !== null && (
          <p className="border-t-2 border-black p-4 text-[13px] text-on-surface-variant">Total capacity: {event.capacity}</p>
        )}
      </section>

      <section className="border-2 border-black bg-white">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b-2 border-black p-4">
          <h2 className="text-[16px] font-bold">Orders</h2>
          <div className="flex gap-2">
            {orders.length > 0 && (
              <input type="search" aria-label="Search orders" placeholder="Search name, email, phone"
                value={search} onChange={(e) => setSearch(e.target.value)}
                className="w-52 border-2 border-black px-3 py-1.5 text-[13px] focus:shadow-neo-sm focus:outline-none" />
            )}
            <Button variant="white" size="sm" loading={busy === 'refresh'} aria-label="Refresh"
              onClick={() => run('refresh', async () => {})}><RefreshCw size={13} /></Button>
          </div>
        </div>
        {visibleOrders.length === 0 && (
          <p className="p-6 text-center text-[14px] text-on-surface-variant">
            {orders.length ? 'No orders match that search.' : 'No orders yet. Share the event link to start selling.'}
          </p>
        )}
        {visibleOrders.map((o) => {
          const badge = ORDER_BADGE[o.status]
          const link = `${window.location.origin}/tickets/${o.order_token}`
          const refundKey = `refund-${o.id}`
          const canRefund = o.status === 'needs_review' || (o.status === 'confirmed' && o.checked_in === 0)
          return (
            <div key={o.id} className="border-b border-black/20 p-4 last:border-b-0">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="font-bold">{o.buyer_name}</p>
                  <p className="break-all text-[13px] text-on-surface-variant">
                    {o.buyer_email}{o.buyer_phone && ` · ${o.buyer_phone}`}
                  </p>
                  <p className="mt-1 text-[13px]">
                    {o.quantity} × {o.ticket_type_name} · <b>{priceLabel(o.amount)}</b>
                    {o.checked_in > 0 && ` · ${o.checked_in} checked in`}
                  </p>
                  {o.note && <p className="mt-1 text-[12px] text-on-surface-variant">{o.note}</p>}
                </div>
                <Badge color={badge.color}>{o.status === 'refunded' && o.amount === 0 ? 'Voided' : badge.label}</Badge>
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                {o.status === 'needs_review' && event.status !== 'cancelled' && (
                  <Button size="sm" loading={busy === `issue-${o.id}`}
                    onClick={() => run(`issue-${o.id}`, () => issueTicketOrder(eventId, o.id))}>
                    Issue anyway
                  </Button>
                )}
                {o.status !== 'refunded' && (
                  <Button variant="white" size="sm" onClick={() => copy(`order-${o.id}`, link)}>
                    {copied === `order-${o.id}` ? <Check size={13} /> : <Copy size={13} />}
                    {copied === `order-${o.id}` ? 'Copied' : 'Ticket link'}
                  </Button>
                )}
                {canRefund && confirming !== refundKey && (
                  <Button variant="white" size="sm" onClick={() => { setConfirming(refundKey); setRefundNote('') }}>
                    {o.amount > 0 ? 'Record refund' : 'Void tickets'}
                  </Button>
                )}
              </div>
              {confirming === refundKey && (
                <div className="mt-3 flex flex-col gap-3 border-2 border-black bg-surface-container-low p-3">
                  <p className="text-[13px]">
                    {o.amount > 0
                      ? <>This voids any tickets and takes {naira(o.amount)} off this event's balance. <b>It does not send money</b>, so transfer it back to the buyer yourself first.</>
                      : 'This voids the tickets and frees the seats.'}
                  </p>
                  <input aria-label="Note" placeholder="Note (optional)" value={refundNote}
                    onChange={(e) => setRefundNote(e.target.value)}
                    className="border-2 border-black bg-white px-3 py-2 text-[13px] focus:outline-none" />
                  <div className="flex gap-2">
                    <Button variant="danger" size="sm" loading={busy === refundKey}
                      onClick={() => run(refundKey, () => refundTicketOrder(eventId, o.id, refundNote.trim()))}>
                      {o.amount > 0 ? "I've refunded them" : 'Void tickets'}
                    </Button>
                    <Button variant="white" size="sm" onClick={() => setConfirming('')}>Keep order</Button>
                  </div>
                </div>
              )}
            </div>
          )
        })}
      </section>

      {event.status !== 'cancelled' && (
        <section className="flex flex-col gap-3 border-2 border-black bg-white p-4">
          <h2 className="text-[16px] font-bold">Manage sales</h2>
          <div className="flex flex-wrap gap-2">
            {event.status === 'active' ? (
              <Button variant="white" size="sm" loading={busy === 'closed'} onClick={() => changeStatus('closed')}>Stop sales</Button>
            ) : (
              <Button variant="white" size="sm" loading={busy === 'active'} onClick={() => changeStatus('active')}>Reopen sales</Button>
            )}
            {confirming !== 'cancel' && (
              <Button variant="danger" size="sm" onClick={() => setConfirming('cancel')}>Cancel event</Button>
            )}
          </div>
          {confirming === 'cancel' && (
            <div className="flex flex-col gap-3 border-2 border-error bg-error-container p-3">
              <p className="text-[13px]">
                <b>This can't be undone.</b> Sales and check-in stop for good. Buyers see it on their ticket page, but nobody is messaged and refunds are not automatic.
              </p>
              <div className="flex gap-2">
                <Button variant="danger" size="sm" loading={busy === 'cancelled'} onClick={() => changeStatus('cancelled')}>Yes, cancel event</Button>
                <Button variant="white" size="sm" onClick={() => setConfirming('')}>Keep event</Button>
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  )
}
