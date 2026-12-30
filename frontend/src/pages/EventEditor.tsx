import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { Plus, Trash2 } from 'lucide-react'
import Button from '../components/ui/Button'
import ErrorState from '../components/ui/ErrorState'
import Input from '../components/ui/Input'
import LoadingState from '../components/ui/LoadingState'
import { useAuth } from '../contexts/AuthContext'
import { createEvent, getEvent, updateEvent } from '../lib/api'
import { errorText, toLocalInput } from '../lib/events'
import type { ManagedEvent } from '../lib/types'

interface TypeRow {
  id?: number
  name: string
  price: string
  quantity: string
  taken: number // sold + held: the floor for quantity when editing
}

const BLANK_TYPE: TypeRow = { name: '', price: '', quantity: '', taken: 0 }

/** Create form, and the edit form when the route carries an event id. */
export default function EventEditor() {
  const { eventId } = useParams<{ eventId?: string }>()
  const { user } = useAuth()
  const editingId = eventId ? Number(eventId) : null
  const navigate = useNavigate()

  const [loading, setLoading] = useState(editingId !== null)
  const [loadError, setLoadError] = useState('')
  const [title, setTitle] = useState('')
  const [organiser, setOrganiser] = useState('')
  const [description, setDescription] = useState('')
  const [venue, setVenue] = useState('')
  const [startsAt, setStartsAt] = useState('')
  const [endsAt, setEndsAt] = useState('')
  const [capacity, setCapacity] = useState('')
  const [types, setTypes] = useState<TypeRow[]>([{ ...BLANK_TYPE, name: 'Regular' }])
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [saveError, setSaveError] = useState('')
  const [saving, setSaving] = useState(false)

  const fill = (event: ManagedEvent) => {
    setTitle(event.title)
    setOrganiser(event.organiser_name)
    setDescription(event.description ?? '')
    setVenue(event.venue)
    setStartsAt(toLocalInput(event.starts_at))
    setEndsAt(toLocalInput(event.ends_at))
    setCapacity(event.capacity?.toString() ?? '')
    setTypes(event.ticket_types.map((t) => ({
      id: t.id, name: t.name, price: String(t.price), quantity: String(t.quantity),
      taken: t.sold + t.held,
    })))
  }

  const load = useCallback(async () => {
    if (editingId === null) return
    setLoading(true)
    setLoadError('')
    try {
      fill(await getEvent(editingId))
    } catch (e: unknown) {
      setLoadError(errorText(e, 'Failed to load event'))
    } finally {
      setLoading(false)
    }
  }, [editingId])

  useEffect(() => { load() }, [load])

  const updateType = (i: number, field: 'name' | 'price' | 'quantity', value: string) =>
    setTypes((prev) => prev.map((t, idx) => (idx === i ? { ...t, [field]: value } : t)))

  const validate = () => {
    const e: Record<string, string> = {}
    if (!title.trim()) e.title = 'Title is required'
    if (!venue.trim()) e.venue = 'Venue is required'
    if (!startsAt) e.startsAt = 'Pick a start date and time'
    else if (editingId === null && new Date(startsAt) <= new Date()) e.startsAt = 'Must be in the future'
    if (endsAt && startsAt && new Date(endsAt) <= new Date(startsAt)) e.endsAt = 'Must be after the start'
    if (capacity && !(Number.isInteger(Number(capacity)) && Number(capacity) > 0)) {
      e.capacity = 'Enter a whole number, or leave blank'
    }
    const names = types.map((t) => t.name.trim().toLowerCase())
    for (const t of types) {
      const price = Number(t.price)
      const quantity = Number(t.quantity)
      if (!t.name.trim()) e.types = 'Every ticket type needs a name'
      else if (t.price === '' || isNaN(price) || price < 0) e.types = `Enter a price for ${t.name} (0 for free)`
      else if (!Number.isInteger(quantity) || quantity < 1) e.types = `Enter how many ${t.name} tickets there are`
      else if (quantity < t.taken) e.types = `${t.taken} ${t.name} tickets are already sold or reserved`
      if (e.types) break
    }
    if (!e.types && new Set(names).size !== names.length) e.types = 'Ticket type names must be different'
    return e
  }

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault()
    const errs = validate()
    setErrors(errs)
    if (Object.keys(errs).length) return
    setSaving(true)
    setSaveError('')
    const data = {
      title: title.trim(),
      organiser_name: organiser.trim() || null,
      description: description.trim() || null,
      venue: venue.trim(),
      starts_at: new Date(startsAt).toISOString(),
      ends_at: endsAt ? new Date(endsAt).toISOString() : null,
      capacity: capacity ? Number(capacity) : null,
      ticket_types: types.map((t) => ({
        ...(t.id ? { id: t.id } : {}),
        name: t.name.trim(), price: Number(t.price), quantity: Number(t.quantity),
      })),
    }
    try {
      const saved = editingId === null
        ? await createEvent(data)
        : await updateEvent(editingId, data)
      navigate(`/events/${saved.id}`)
    } catch (e: unknown) {
      setSaveError(errorText(e, 'Could not save the event'))
      setSaving(false)
    }
  }

  if (loading) return <LoadingState />
  if (loadError) return <ErrorState message={loadError} onRetry={load} />

  return (
    <div className="mx-auto max-w-xl">
      <div className="mb-8">
        <h1 className="text-[28px] font-bold tracking-tight">{editingId === null ? 'New Event' : 'Edit Event'}</h1>
        <p className="mt-1 text-[14px] text-on-surface-variant">
          {editingId === null
            ? 'You get a public link to share as soon as it is created.'
            : 'Price changes only affect new orders. Existing tickets stay valid.'}
        </p>
      </div>

      <div className="border-4 border-black neo-shadow-lg bg-white p-5 sm:p-8">
        <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-6">
          <Input id="title" label="Title" placeholder="e.g. Freshers Night" maxLength={255}
            value={title} onChange={(e) => setTitle(e.target.value)} error={errors.title} />

          <Input id="organiser" label="Hosted by" placeholder={user?.full_name} maxLength={255}
            hint="The name buyers see. Leave blank to use your own."
            value={organiser} onChange={(e) => setOrganiser(e.target.value)} />

          <div className="flex flex-col gap-1.5">
            <label htmlFor="desc" className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">
              Description (optional)
            </label>
            <textarea id="desc" rows={3} placeholder="What should people know?"
              value={description} onChange={(e) => setDescription(e.target.value)}
              className="w-full resize-none border-2 border-black bg-white px-3.5 py-2.5 text-[15px] focus:shadow-neo-sm focus:outline-none" />
          </div>

          <Input id="venue" label="Venue" placeholder="e.g. Main Auditorium" maxLength={255}
            value={venue} onChange={(e) => setVenue(e.target.value)} error={errors.venue} />

          <div className="grid gap-6 sm:grid-cols-2">
            <Input id="starts" label="Starts" type="datetime-local"
              value={startsAt} onChange={(e) => setStartsAt(e.target.value)} error={errors.startsAt} />
            <Input id="ends" label="Ends (optional)" type="datetime-local"
              value={endsAt} onChange={(e) => setEndsAt(e.target.value)} error={errors.endsAt}
              hint="Sales stop here, or at the start if blank" />
          </div>

          <fieldset className="flex flex-col gap-3 border-2 border-black bg-surface-container-low p-4">
            <legend className="px-1 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Ticket types</legend>
            {types.map((t, i) => (
              <div key={t.id ?? `new-${i}`} className="flex flex-wrap items-end gap-2">
                <div className="min-w-[140px] flex-[2]">
                  <Input id={`type-name-${i}`} label="Name" placeholder="VIP" maxLength={120}
                    value={t.name} onChange={(e) => updateType(i, 'name', e.target.value)} />
                </div>
                <div className="min-w-[90px] flex-1">
                  <Input id={`type-price-${i}`} label="Price (₦)" type="number" min="0" step="0.01" placeholder="0 = free"
                    value={t.price} onChange={(e) => updateType(i, 'price', e.target.value)} />
                </div>
                <div className="min-w-[80px] flex-1">
                  <Input id={`type-qty-${i}`} label="Quantity" type="number" min="1" step="1" placeholder="100"
                    value={t.quantity} onChange={(e) => updateType(i, 'quantity', e.target.value)} />
                </div>
                {types.length > 1 && t.taken === 0 && (
                  <button type="button" aria-label={`Remove ${t.name || 'ticket type'}`}
                    onClick={() => setTypes((prev) => prev.filter((_, idx) => idx !== i))}
                    className="border-2 border-black bg-white p-3 transition-colors hover:bg-error-container">
                    <Trash2 size={16} />
                  </button>
                )}
              </div>
            ))}
            {types.length < 10 && (
              <button type="button" onClick={() => setTypes((prev) => [...prev, { ...BLANK_TYPE }])}
                className="flex w-fit items-center gap-1 py-1 text-[12px] font-bold uppercase tracking-widest transition-colors hover:text-primary">
                <Plus size={13} /> Add ticket type
              </button>
            )}
            <p className="text-[12px] text-on-surface-variant">Buyers pay Paystack's charge on top of your price, so you get the full amount.</p>
            {errors.types && <p className="text-[12px] font-bold text-error">{errors.types}</p>}
          </fieldset>

          <Input id="capacity" label="Total capacity (optional)" type="number" min="1" step="1"
            hint="Caps all ticket types together, e.g. what the hall can hold"
            value={capacity} onChange={(e) => setCapacity(e.target.value)} error={errors.capacity} />

          {saveError && (
            <div role="alert" className="border-2 border-error bg-error-container p-3 text-[13px] font-bold text-error">{saveError}</div>
          )}

          <div className="flex gap-3">
            <Button type="button" variant="white" size="lg" onClick={() => navigate(-1)}>Back</Button>
            <Button type="submit" loading={saving} fullWidth size="lg">
              {editingId === null ? 'Create Event' : 'Save Changes'}
            </Button>
          </div>
        </form>
      </div>
    </div>
  )
}
