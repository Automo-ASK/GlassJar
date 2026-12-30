export type CustomFieldType = 'text' | 'number' | 'phone' | 'email' | 'select' | 'checkbox'

export interface CustomFieldDef {
  key: string
  label: string
  type: CustomFieldType
  required: boolean
  options?: string[] | null
}

export type MemberRole = 'admin' | 'treasurer' | 'member'
export type CollectionStatus = 'draft' | 'active' | 'closed'
export type MemberPaymentStatus = 'pending' | 'paid' | 'waived'
export type PaymentStatus = 'pending' | 'paid' | 'failed' | 'reversed'
export type ManualChannel = 'manual_cash' | 'manual_transfer'
export type ExpenseStatus = 'pending' | 'awaiting_otp' | 'paid_out' | 'failed'
export type LedgerEntryType = 'credit' | 'debit'

export interface User {
  id: number
  email: string
  full_name: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
}

export interface ReservedAccount {
  bank_name: string
  account_number: string
  account_name: string
  status: 'active' | 'pending' | 'failed'
}

export interface Community {
  id: number
  name: string
  description: string | null
  invite_code: string
  created_by: number
  reserved_account?: ReservedAccount | null
}

// A roster entry. `user_id` is null until the person claims it with an account.
export interface CommunityMember {
  id: number
  community_id: number
  user_id: number | null
  display_name: string
  email?: string | null
  phone?: string | null
  role: MemberRole
  is_claimed: boolean
}

export interface UnclaimedMember {
  id: number
  display_name: string
}

export interface CommunityLookup {
  id: number
  name: string
  description: string | null
  unclaimed_members: UnclaimedMember[]
}

export interface Collection {
  id: number
  community_id: number
  title: string
  description: string | null
  amount_per_member: number
  target_amount: number | null
  deadline: string | null
  budget_allocation: Record<string, number> | null
  custom_fields: CustomFieldDef[] | null
  status: CollectionStatus
  share_token: string
  created_by: number
  created_at: string
}

export interface CollectionMemberEntry {
  id: number
  collection_id: number
  member_id: number
  display_name: string
  amount_due: number
  status: MemberPaymentStatus
  paid_at: string | null
  note: string | null
}

export interface CollectionDetail extends Collection {
  entries: CollectionMemberEntry[]
}

export interface ActiveCollectionSummary {
  id: number
  title: string
  target_amount: number | null
  amount_collected: number
  paid_count: number
  pending_count: number
}

export interface LedgerEntryOut {
  id: number
  type: LedgerEntryType
  amount: number
  reference_type: string
  reference_id: number
  description: string | null
  created_at: string
}

export interface CommunityDashboard {
  treasury_balance: number
  active_collections: ActiveCollectionSummary[]
  pending_expenses_count: number
  recent_ledger: LedgerEntryOut[]
}

export interface Expense {
  id: number
  community_id: number
  collection_id: number | null
  title: string
  amount: number
  category: string
  status: ExpenseStatus
  receipt_url: string | null
  requested_by: number
  created_at: string
  destination_bank_name: string | null
  destination_bank_code: string | null
  destination_account_number: string | null
  destination_account_name: string | null
  payout_reference: string | null
  payout_error: string | null
  manual_payout: boolean
  paid_out_at: string | null
  paid_out_by: number | null
}

export interface Bank {
  code: string
  name: string
}

export interface AccountLookup {
  account_number: string
  account_name: string
  bank_code: string
}

export interface LedgerResponse {
  entries: LedgerEntryOut[]
  balance: number
  total: number
}

export interface TransparencyExpense {
  title: string
  amount: number
  category: string
  status: ExpenseStatus
  payout_reference: string | null
  paid_out_at: string | null
}

export interface TransparencyReport {
  id: number
  title: string
  description: string | null
  target_amount: number | null
  amount_collected: number
  paid_count: number
  pending_count: number
  waived_count: number
  budget_allocation: Record<string, number> | null
  expenses: TransparencyExpense[]
  reserved_account?: ReservedAccount | null
}

// ── Public (guest) types ──────────────────────────────────────────────────────

export interface PublicCollection {
  id: number
  title: string
  description: string | null
  community_name: string
  amount_per_member: number
  target_amount: number | null
  amount_collected: number
  deadline: string | null
  status: CollectionStatus
  custom_fields: CustomFieldDef[] | null
}

export interface PublicPayment {
  payment_reference: string
  status: PaymentStatus
  amount: number
  paid_at: string | null
  custom_fields: CustomFieldDef[] | null
  form_submitted: boolean
  va_account_number: string | null
  va_bank_name: string | null
  va_expires_at: string | null
  // The exact amount to transfer; any other amount is rejected.
  va_amount: number | null
}

// Response from initiating a payment — transfer-to-this-account
// instructions, not a hosted checkout redirect.
export interface PayInitResponse {
  payment_reference: string
  checkout_url?: string | null
  va_account_number: string | null
  va_bank_name: string | null
  va_expires_at: string | null
  va_amount: number | null
}

export interface FormResponse {
  payment_id: number
  entry_id: number | null
  display_name: string
  amount: number
  paid_at: string | null
  submitted_at: string | null
  values: Record<string, string | boolean>
}

export interface CollectionResponses {
  custom_fields: CustomFieldDef[]
  responses: FormResponse[]
}

export interface ApiError {
  detail: string
}

// ── Events & ticketing ────────────────────────────────────────────────────────

export type EventStatus = 'active' | 'closed' | 'cancelled'
export type TicketOrderStatus = 'pending' | 'confirmed' | 'needs_review' | 'refunded' | 'failed'

export interface TicketType {
  id: number
  name: string
  price: number
  quantity: number
  sold: number
  held: number
  remaining: number
}

export interface ManagedEvent {
  id: number
  title: string
  organiser_name: string
  description: string | null
  venue: string
  starts_at: string
  ends_at: string | null
  capacity: number | null
  status: EventStatus
  sales_open: boolean
  share_token: string
  created_at: string
  ticket_types: TicketType[]
  tickets_sold: number
  checked_in: number
  revenue: number
  balance: number
  needs_review: number
}

export interface EventPayout {
  id: number
  amount: number
  status: ExpenseStatus
  destination_bank_name: string
  destination_account_number: string
  destination_account_name: string
  payout_reference: string | null
  payout_error: string | null
  paid_out_at: string | null
  created_at: string
}

export interface EventInput {
  title: string
  organiser_name: string | null // null: use my own name
  description: string | null
  venue: string
  starts_at: string
  ends_at: string | null
  capacity: number | null
  // `id` is set when editing a type that already exists.
  ticket_types: { id?: number; name: string; price: number; quantity: number }[]
}

export interface TicketOrder {
  id: number
  order_token: string
  status: TicketOrderStatus
  buyer_name: string
  buyer_email: string
  buyer_phone: string | null
  ticket_type_name: string
  quantity: number
  amount: number
  checked_in: number
  note: string | null
  created_at: string
  confirmed_at: string | null
}

export interface CheckInResult {
  result: 'admitted' | 'already_used' | 'void' | 'not_found'
  code: string
  buyer_name: string | null
  ticket_type_name: string | null
  checked_in_at: string | null
}

export interface PublicEvent {
  title: string
  description: string | null
  organiser_name: string
  venue: string
  starts_at: string
  ends_at: string | null
  status: EventStatus
  sales_open: boolean
  max_per_order: number
  // totals[n - 1] is what n tickets cost with Paystack's charge included.
  ticket_types: { id: number; name: string; price: number; remaining: number; totals: number[] }[]
}

export interface PublicOrder {
  order_token: string
  status: TicketOrderStatus
  hold_expired: boolean
  hold_expires_at: string | null
  event_title: string
  event_status: EventStatus
  event_share_token: string
  organiser_name: string
  venue: string
  starts_at: string
  ends_at: string | null
  ticket_type_name: string
  quantity: number
  amount: number
  buyer_name: string
  va_account_number: string | null
  va_bank_name: string | null
  va_expires_at: string | null
  va_amount: number | null
  tickets: { code: string; status: 'valid' | 'void'; checked_in_at: string | null }[]
}
