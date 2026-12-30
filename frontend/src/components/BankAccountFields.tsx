import { useEffect, useState } from 'react'
import { CheckCircle } from 'lucide-react'
import Input from './ui/Input'
import { getBanks, resolveAccount } from '../lib/api'
import type { Bank } from '../lib/types'

export interface BankAccount {
  destination_bank_name: string
  destination_bank_code: string
  destination_account_number: string
  destination_account_name: string
}

/** Bank + account number, with the holder's name looked up as soon as both are
 *  in. `onChange` gets the account once it is verified, and null until then. */
export default function BankAccountFields({ onChange, error }: {
  onChange: (account: BankAccount | null) => void
  error?: string
}) {
  const [banks, setBanks] = useState<Bank[]>([])
  const [banksError, setBanksError] = useState('')
  const [bankCode, setBankCode] = useState('')
  const [accountNumber, setAccountNumber] = useState('')
  const [verifiedName, setVerifiedName] = useState('')
  const [verifying, setVerifying] = useState(false)
  const [verifyError, setVerifyError] = useState('')

  useEffect(() => {
    getBanks()
      .then((b) => { setBanks(b); if (b.length) setBankCode(b[0].code) })
      .catch((e: unknown) => setBanksError(e instanceof Error ? e.message : 'Failed to load bank list'))
  }, [])

  const invalidate = () => {
    setVerifiedName('')
    setVerifyError('')
    onChange(null)
  }

  // Debounced, and guarded against stale responses if the input changes
  // mid-request.
  useEffect(() => {
    const trimmed = accountNumber.trim()
    const bank = banks.find((b) => b.code === bankCode)
    if (!bank || !/^\d{10}$/.test(trimmed)) return

    let cancelled = false
    const timer = setTimeout(async () => {
      setVerifying(true)
      setVerifyError('')
      try {
        const result = await resolveAccount(trimmed, bankCode)
        if (cancelled) return
        setVerifiedName(result.account_name)
        onChange({
          destination_bank_name: bank.name,
          destination_bank_code: bankCode,
          destination_account_number: trimmed,
          destination_account_name: result.account_name,
        })
      } catch (e: unknown) {
        if (!cancelled) setVerifyError(e instanceof Error ? e.message : 'Could not resolve this account')
      } finally {
        if (!cancelled) setVerifying(false)
      }
    }, 400)

    return () => { cancelled = true; clearTimeout(timer); setVerifying(false) }
    // onChange is a state setter at every call site, so it never goes stale.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountNumber, bankCode, banks])

  return (
    <>
      {banksError && <p className="text-[12px] text-error font-bold">{banksError}</p>}

      <div className="flex flex-col gap-1.5">
        <label htmlFor="bank" className="text-[12px] font-bold uppercase tracking-[0.08em]">Bank</label>
        <select
          id="bank"
          value={bankCode}
          onChange={(e) => { setBankCode(e.target.value); invalidate() }}
          disabled={banks.length === 0}
          className="w-full border-2 border-black bg-white px-4 py-3 text-[15px] font-sans focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-50"
        >
          {banks.map((b) => <option key={b.code} value={b.code}>{b.name}</option>)}
        </select>
      </div>

      <Input id="accountNumber" label="Account Number" placeholder="10-digit account number" inputMode="numeric"
        value={accountNumber}
        onChange={(e) => { setAccountNumber(e.target.value); invalidate() }} />

      {verifying && <p className="text-[12px] text-on-surface-variant">Looking up account name…</p>}
      {verifyError && <p className="text-[12px] text-error font-bold">{verifyError}</p>}
      {verifiedName && (
        <div className="flex items-center gap-2 border-2 border-secondary bg-secondary-container/30 px-3 py-2">
          <CheckCircle size={14} className="text-secondary flex-shrink-0" />
          <p className="text-[13px] font-bold">{verifiedName}</p>
        </div>
      )}
      {error && !verifiedName && <p className="text-[12px] text-error font-bold">{error}</p>}
    </>
  )
}
