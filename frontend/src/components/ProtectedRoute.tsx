import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../contexts/AuthContext'
import LoadingState from './ui/LoadingState'

export default function ProtectedRoute() {
  const { user, loading } = useAuth()
  const { pathname } = useLocation()
  if (loading) return <LoadingState message="Verifying session…" />
  if (!user) return <Navigate to="/login" replace state={{ from: pathname }} />
  return <Outlet />
}
