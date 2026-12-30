import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { CalendarDays, MapPin, Minus, Plus, ShieldCheck } from 'lucide-react'
import Button from '../components/ui/Button'
import ErrorState from '../components/ui/ErrorState'
import Input from '../components/ui/Input'
import LoadingState from '../components/ui/LoadingState'
import { getPublicEvent, orderTickets } from '../lib/api'
import { errorText, eventDate, naira, priceLabel } from '../lib/events'
import type { PublicEvent as PublicEventData } from '../lib/types'

/** Shared event link: pick a ticket, leave a name, pay. No account needed. */
export default function PublicEvent() {
  const { shareToken = '' } = useParams<{ shareToken: string }>()
  const navigate = useNavigate()

  const [event, setEvent] = useState<PublicEventData | null>(null)
  const [error, setError] = useState('')
  const [typeId, setTypeId] = useState<number | null>(null)
  const [quantity, setQuantity] = useState(1)
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [phone, setPhone] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [orderError, setOrderError] = useState('')
  const [ordering, setOrdering] = useState(false)

  const load = useCallback(async () => {
    setError('')
    try {
      const data = await getPublicEvent(shareToken)
      setEvent(data)
      setTypeId((current) => {
        const kept = data.ticket_types.find((t) => t.id === current && t.remaining > 0)
        return (kept ?? data.ticket_types.find((t) => t.remaining > 0))?.id ?? null
      })
    } catch (e: unknown) {
      setError(errorText(e, 'This event link is invalid or has been removed.'))
    }
  }, [shareToken])

  useEffect(() => { load() }, [load])

  if (error) return <div className="mx-auto max-w-lg px-4 py-10"><ErrorState message={error} onRetry={load} /></div>
  if (!event) return <LoadingState />

  const selected = event.ticket_types.find((t) => t.id === typeId)
  const max = selected ? Math.min(event.max_per_order, selected.remaining) : 0
  const count = Math.min(quantity, Math.max(max, 1))
  const subtotal = (selected?.price ?? 0) * count
  const total = selected?.totals[count - 1] ?? subtotal

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault()
    if (!selected) return
    const errs: Record<string, string> = {}
    if (!name.trim()) errs.name = 'Enter your name'
    if (!/^\S+@\S+\.\S+$/.test(email.trim())) errs.email = 'Enter a valid email'
    setErrors(errs)
    if (Object.keys(errs).length) return
    setOrdering(true)
    setOrderError('')
    try {
      const placed = await orderTickets(shareToken, {
        ticket_type_id: selected.id, quantity: count,
        buyer_name: name.trim(), buyer_email: email.trim(), buyer_phone: phone.trim() || undefined,
      })
      navigate(`/tickets/${placed.order_token}`)
    } catch (e: unknown) {
      setOrderError(errorText(e, 'Could not place your order'))
      setOrdering(false)
      load() // someone may have taken the seats; show what is really left
    }
  }

  const closedMessage =
    event.status === 'cancelled' ? 'This event has been cancelled.'
    : !event.sales_open ? 'Ticket sales are closed for this event.'
    : !selected ? 'Sold out. If someone does not finish paying, their tickets come back on sale.'
    : ''

  return (
    <div className="min-h-screen bg-surface px-4 py-10">
      <div className="mx-auto flex max-w-lg flex-col gap-6">
        <header>
          <p className="break-words text-[13px] text-on-surface-variant">Hosted by <b>{event.organiser_name}</b></p>
          <h1 className="mt-1 break-words text-[32px] font-bold leading-tight tracking-tight">{event.title}</h1>
          <div className="mt-3 flex flex-col gap-1.5 text-[14px]">
            <p className="flex items-center gap-2"><CalendarDays size={15} className="shrink-0 text-primary" />{eventDate(event.starts_at)}</p>
            <p className="flex items-center gap-2"><MapPin size={15} className="shrink-0 text-primary" />{event.venue}</p>
          </div>
          {event.description && <p className="mt-4 whitespace-pre-line text-[14px] leading-relaxed">{event.description}</p>}
        </header>

        {closedMessage ? (
          <div className="border-2 border-black bg-surface-container p-4 text-center text-[14px] font-bold">{closedMessage}</div>
        ) : (
          <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-5 border-4 border-black neo-shadow-lg bg-white p-5 sm:p-6">
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Choose a ticket</legend>
              {event.ticket_types.map((t) => (
                <label key={t.id}
                  className={`flex items-center justify-between gap-3 border-2 border-black p-3 ${
                    t.remaining === 0 ? 'opacity-50' : 'cursor-pointer'} ${t.id === typeId ? 'bg-gold-400' : 'bg-white'}`}>
                  <span className="flex items-center gap-3">
                    <input type="radio" name="ticket" className="h-4 w-4 accent-primary"
                      checked={t.id === typeId} disabled={t.remaining === 0} onChange={() => setTypeId(t.id)} />
                    <span>
                      <span className="block text-[15px] font-bold">{t.name}</span>
                      {t.remaining <= 10 && (
                        <span className="text-[12px]">{t.remaining === 0 ? 'Sold out' : `${t.remaining} left`}</span>
                      )}
                    </span>
                  </span>
                  <span className="text-[15px] font-bold">{priceLabel(t.price)}</span>
                </label>
              ))}
            </fieldset>

            <div className="flex items-center justify-between">
              <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Quantity</span>
              <div className="flex items-center gap-4">
                <button type="button" aria-label="Fewer tickets" disabled={count <= 1} onClick={() => setQuantity(count - 1)}
                  className="border-2 border-black bg-white p-2.5 disabled:opacity-30"><Minus size={16} /></button>
                <span aria-live="polite" className="w-6 text-center text-[18px] font-bold">{count}</span>
                <button type="button" aria-label="More tickets" disabled={count >= max} onClick={() => setQuantity(count + 1)}
                  className="border-2 border-black bg-white p-2.5 disabled:opacity-30"><Plus size={16} /></button>
              </div>
            </div>

            <Input id="name" label="Your name" autoComplete="name" maxLength={255}
              value={name} onChange={(e) => setName(e.target.value)} error={errors.name} />
            <Input id="email" label="Email" type="email" autoComplete="email" hint="So the organisers can reach you"
              value={email} onChange={(e) => setEmail(e.target.value)} error={errors.email} />
            <Input id="phone" label="Phone (optional)" type="tel" autoComplete="tel" maxLength={32}
              value={phone} onChange={(e) => setPhone(e.target.value)} />

            {total > 0 && (
              <div className="flex items-baseline justify-between border-t-2 border-black pt-4 text-[16px] font-bold">
                <p>Total {total > subtotal && <span className="text-[12px] font-normal text-on-surface-variant">includes fees</span>}</p>
                <p>{naira(total)}</p>
              </div>
            )}

            {orderError && <p role="alert" className="text-[13px] font-bold text-error">{orderError}</p>}

            <Button type="submit" fullWidth size="lg" loading={ordering}>
              {total > 0 ? `Pay ${naira(total)}` : `Get ${count === 1 ? 'ticket' : 'tickets'}`}
            </Button>
            {total > 0 && (
              <p className="flex items-center justify-center gap-1.5 text-center text-[12px] text-on-surface-variant">
                <ShieldCheck size={13} className="shrink-0 text-primary" />
                You'll get an account number to transfer to. Your tickets appear once it lands.
              </p>
            )}
          </form>
        )}
        <p className="text-center text-[12px] text-on-surface-variant">Powered by GlassJarr</p>
      </div>
    </div>
  )
}
