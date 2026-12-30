import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { AlertTriangle, CalendarDays, MapPin, Plus } from 'lucide-react'
import Badge from '../components/ui/Badge'
import Button from '../components/ui/Button'
import EmptyState from '../components/ui/EmptyState'
import ErrorState from '../components/ui/ErrorState'
import LoadingState from '../components/ui/LoadingState'
import { getEvents } from '../lib/api'
import { errorText, eventDate, naira } from '../lib/events'
import type { ManagedEvent } from '../lib/types'

export function EventBadge({ event }: { event: Pick<ManagedEvent, 'status' | 'sales_open'> }) {
  if (event.status === 'cancelled') return <Badge color="red">Cancelled</Badge>
  if (event.sales_open) return <Badge color="green">On sale</Badge>
  return <Badge color="gray">{event.status === 'closed' ? 'Sales closed' : 'Ended'}</Badge>
}

export default function Events() {
  const navigate = useNavigate()
  const [events, setEvents] = useState<ManagedEvent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      setEvents(await getEvents())
    } catch (e: unknown) {
      setError(errorText(e, 'Failed to load events'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  if (loading) return <LoadingState />
  if (error) return <ErrorState message={error} onRetry={load} />

  const newEvent = (
    <Button size="sm" onClick={() => navigate('/events/create')}>
      <Plus size={14} /> New Event
    </Button>
  )

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-[28px] font-bold tracking-tight">My events</h1>
          <p className="text-[14px] text-on-surface-variant">
            {events.length} event{events.length !== 1 ? 's' : ''}
          </p>
        </div>
        {events.length > 0 && newEvent}
      </div>

      {events.length === 0 ? (
        <EmptyState
          icon={CalendarDays}
          title="No events yet"
          description="Create an event, share the link, and sell tickets. Buyers don't need an account."
          action={newEvent}
        />
      ) : (
        <div className="flex flex-col gap-3">
          {events.map((event) => (
            <button
              key={event.id}
              onClick={() => navigate(`/events/${event.id}`)}
              className="border-2 border-black bg-white p-5 neo-shadow neo-btn text-left"
            >
              <div className="mb-3 flex items-start justify-between gap-4">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[16px] font-bold">{event.title}</p>
                  <p className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-on-surface-variant">
                    <span className="flex items-center gap-1.5"><CalendarDays size={13} />{eventDate(event.starts_at)}</span>
                    <span className="flex items-center gap-1.5"><MapPin size={13} />{event.venue}</span>
                  </p>
                </div>
                <EventBadge event={event} />
              </div>
              <div className="flex flex-wrap gap-4 text-[13px]">
                <span>
                  <span className="font-bold">{event.tickets_sold}</span>
                  <span className="text-on-surface-variant"> sold</span>
                </span>
                <span>
                  <span className="font-bold">{naira(event.revenue)}</span>
                  <span className="text-on-surface-variant"> taken</span>
                </span>
                {event.needs_review > 0 && (
                  <span className="flex items-center gap-1 font-bold text-error">
                    <AlertTriangle size={13} /> {event.needs_review} to review
                  </span>
                )}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
