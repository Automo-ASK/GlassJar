import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { AlertTriangle } from 'lucide-react'
import BankAccountFields, { type BankAccount } from './BankAccountFields'
import Badge from './ui/Badge'
import Button from './ui/Button'
import Input from './ui/Input'
import { getEventPayouts, retryEventPayout, withdrawEventMoney } from '../lib/api'
import { errorText, eventDate, naira } from '../lib/events'
import type { EventPayout, ExpenseStatus, ManagedEvent } from '../lib/types'

const PAYOUT_BADGE: Record<ExpenseStatus, { color: 'yellow' | 'blue' | 'green' | 'red'; label: string }> = {
  pending: { color: 'yellow', label: 'Sending' },
  awaiting_otp: { color: 'blue', label: 'Needs approval' },
  paid_out: { color: 'green', label: 'Sent' },
  failed: { color: 'red', label: 'Failed' },
}

/** An event's balance, and getting it into the organiser's bank. */
export default function EventMoney({ event, onChanged }: {
  event: ManagedEvent
  onChanged: () => Promise<void>
}) {
  const [payouts, setPayouts] = useState<EventPayout[]>([])
  const [open, setOpen] = useState(false)
  const [amount, setAmount] = useState('')
  const [account, setAccount] = useState<BankAccount | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    try {
      setPayouts(await getEventPayouts(event.id))
    } catch (e: unknown) {
      setError(errorText(e, 'Could not load withdrawals'))
    }
  }, [event.id])

  useEffect(() => { load() }, [load])

  const run = async (key: string, action: () => Promise<unknown>) => {
    setBusy(key)
    setError('')
    try {
      await action()
      setOpen(false)
    } catch (e: unknown) {
      setError(errorText(e, 'That did not work'))
    }
    // Refresh either way: a withdrawal can be recorded and still fail to send.
    await Promise.all([load(), onChanged().catch(() => {})])
    setBusy('')
  }

  const inFlight = payouts.some((p) => p.status === 'pending' || p.status === 'awaiting_otp')
  useEffect(() => {
    if (!inFlight) return
    const timer = window.setInterval(() => { load(); onChanged().catch(() => {}) }, 5000)
    return () => clearInterval(timer)
  }, [inFlight, load, onChanged])

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const value = Number(amount)
    const errs: Record<string, string> = {}
    if (!amount || !(value > 0)) errs.amount = 'Enter an amount'
    else if (value > event.balance) errs.amount = `You can withdraw up to ${naira(event.balance)}`
    if (!account) errs.account = 'Enter your bank account so we can check the name'
    setErrors(errs)
    if (Object.keys(errs).length || !account) return
    run('withdraw', () => withdrawEventMoney(event.id, { ...account, amount: value }))
  }

  return (
    <section className="border-2 border-black bg-white">
      <div className="flex flex-wrap items-center justify-between gap-3 p-4">
        <div>
          <h2 className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-700">Available to withdraw</h2>
          <p className="mt-1 text-[24px] font-bold">{naira(event.balance)}</p>
        </div>
        {!open && event.balance > 0 && (
          <Button size="sm" onClick={() => {
            setAmount(String(event.balance)); setAccount(null); setErrors({}); setError(''); setOpen(true)
          }}>Withdraw to bank</Button>
        )}
      </div>

      {error && <p role="alert" className="border-t-2 border-black bg-error-container p-3 text-[13px] font-bold text-error">{error}</p>}

      {open && (
        <form onSubmit={submit} noValidate className="flex flex-col gap-4 border-t-2 border-black bg-surface-container p-4">
          <Input id="withdraw-amount" label="Amount (₦)" type="number" min="1" step="0.01"
            value={amount} onChange={(e) => { setAmount(e.target.value); setErrors((prev) => ({ ...prev, amount: '' })) }} error={errors.amount} />
          <BankAccountFields onChange={setAccount} error={errors.account} />
          <div className="flex gap-2">
            <Button type="submit" size="sm" loading={busy === 'withdraw'}>Withdraw {Number(amount) > 0 && naira(Number(amount))}</Button>
            <Button type="button" size="sm" variant="white" onClick={() => setOpen(false)}>Not now</Button>
          </div>
        </form>
      )}

      {payouts.map((p) => {
        const badge = PAYOUT_BADGE[p.status]
        return (
          <div key={p.id} className="flex flex-col gap-2 border-t border-black/20 p-4 text-[13px]">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-[15px] font-bold">{naira(p.amount)}</p>
                <p className="text-on-surface-variant">
                  {p.destination_account_name}, {p.destination_bank_name} {p.destination_account_number}
                </p>
                <p className="text-on-surface-variant">{eventDate(p.paid_out_at ?? p.created_at)}</p>
              </div>
              <Badge color={badge.color}>{badge.label}</Badge>
            </div>
            {p.payout_error && (
              <p className="flex gap-2"><AlertTriangle size={14} className="mt-0.5 shrink-0 text-error" />{p.payout_error}</p>
            )}
            {(p.status === 'failed' || p.status === 'awaiting_otp') && (
              <div>
                <Button size="sm" variant="white" loading={busy === `retry-${p.id}`}
                  onClick={() => run(`retry-${p.id}`, () => retryEventPayout(event.id, p.id))}>
                  {p.status === 'failed' ? 'Try again' : 'Check again'}
                </Button>
              </div>
            )}
          </div>
        )
      })}
    </section>
  )
}
