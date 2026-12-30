import { lazy, Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { AuthProvider, useAuth } from './contexts/AuthContext'

// Public landing
import LandingPage from './pages/LandingPage'

// Auth
import Register from './pages/Register'
import Login from './pages/Login'

// App pages
import MyCommunities from './pages/MyCommunities'
import CreateCommunity from './pages/CreateCommunity'
import JoinCommunity from './pages/JoinCommunity'
import CommunityHome from './pages/CommunityHome'
import Members from './pages/Members'
import Collections from './pages/Collections'
import CreateCollection from './pages/CreateCollection'
import CollectionDetail from './pages/CollectionDetail'
import PaymentReturn from './pages/PaymentReturn'
import PublicPay from './pages/PublicPay'
import Events from './pages/Events'
import EventEditor from './pages/EventEditor'
import EventDetail from './pages/EventDetail'
import PublicEvent from './pages/PublicEvent'
import TicketOrder from './pages/TicketOrder'
import Expenses from './pages/Expenses'
import CreateExpense from './pages/CreateExpense'
import ExpenseApproval from './pages/ExpenseApproval'
import Ledger from './pages/Ledger'
import TransparencyReport from './pages/TransparencyReport'
import TreasuryAssistant from './pages/TreasuryAssistant'

// Layout / guards
import ProtectedRoute from './components/ProtectedRoute'
import AppLayout from './components/AppLayout'
import LoadingState from './components/ui/LoadingState'

// Pulls in the QR decoder, which only door staff need.
const EventCheckIn = lazy(() => import('./pages/EventCheckIn'))

function RootRedirect() {
  const { user, loading } = useAuth()
  if (loading) return <LoadingState />
  return user ? <Navigate to="/communities" replace /> : <LandingPage />
}

function AppRoutes() {
  return (
    <Routes>
      {/* Root — landing or redirect to communities */}
      <Route path="/" element={<RootRedirect />} />

      {/* Auth */}
      <Route path="/register" element={<Register />} />
      <Route path="/login" element={<Login />} />

      {/* Public payment return — no auth needed for the UI, but calls protected API internally */}
      <Route path="/payment-return" element={<PaymentReturn />} />

      {/* Public transparency report */}
      <Route path="/report/:collectionId" element={<TransparencyReport />} />

      {/* Public guest payment page — pick your name, pay, no account */}
      <Route path="/pay/:shareToken" element={<PublicPay />} />

      {/* Public event page and the buyer's ticket page */}
      <Route path="/e/:shareToken" element={<PublicEvent />} />
      <Route path="/tickets/:orderToken" element={<TicketOrder />} />

      {/* Protected app */}
      <Route element={<ProtectedRoute />}>
        {/* Community-less screens (no sidebar community nav) */}
        <Route element={<AppLayout />}>
          <Route path="/communities" element={<MyCommunities />} />
          <Route path="/communities/create" element={<CreateCommunity />} />
          <Route path="/communities/join" element={<JoinCommunity />} />
        </Route>

        {/* Community-scoped screens (sidebar shows community nav) */}
        <Route path="/communities/:id" element={<AppLayout />}>
          <Route index element={<CommunityHome />} />
          <Route path="members" element={<Members />} />
          <Route path="collections" element={<Collections />} />
          <Route path="collections/create" element={<CreateCollection />} />
          <Route path="expenses" element={<Expenses />} />
          <Route path="expenses/create" element={<CreateExpense />} />
          <Route path="ledger" element={<Ledger />} />
          <Route path="assistant" element={<TreasuryAssistant />} />
        </Route>

        {/* Events: a separate product from communities */}
        <Route path="/events" element={<AppLayout />}>
          <Route index element={<Events />} />
          <Route path="create" element={<EventEditor />} />
          <Route path=":eventId" element={<EventDetail />} />
          <Route path=":eventId/edit" element={<EventEditor />} />
          <Route
            path=":eventId/check-in"
            element={<Suspense fallback={<LoadingState />}><EventCheckIn /></Suspense>}
          />
        </Route>

        {/* Collection & expense detail — still protected but outside community path */}
        <Route element={<AppLayout />}>
          <Route path="/collections/:id" element={<CollectionDetail />} />
          <Route path="/expenses/:id" element={<ExpenseApproval />} />
        </Route>
      </Route>

      {/* Fallback */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  )
}
