export function naira(n: number): string {
  return `₦${n.toLocaleString('en-NG')}`
}

export function priceLabel(n: number): string {
  return n === 0 ? 'Free' : naira(n)
}

export function eventDate(iso: string): string {
  return new Date(iso).toLocaleString('en-NG', {
    weekday: 'short', day: 'numeric', month: 'short', year: 'numeric',
    hour: 'numeric', minute: '2-digit', hour12: true,
  })
}

export function clockTime(iso: string): string {
  return new Date(iso).toLocaleTimeString('en-NG', { hour: 'numeric', minute: '2-digit', hour12: true })
}

/** ISO instant → the value a datetime-local input expects, in the user's zone. */
export function toLocalInput(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

/** K7QF2M9XRT → K7QF2-M9XRT, easier to read out at the door. */
export function groupCode(code: string): string {
  return code.length === 10 ? `${code.slice(0, 5)}-${code.slice(5)}` : code
}

export function errorText(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}
