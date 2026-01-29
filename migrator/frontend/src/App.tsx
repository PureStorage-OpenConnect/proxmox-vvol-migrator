import { Routes, Route, Navigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useState, useEffect } from 'react'
import { getAuthStatus, getCurrentUser } from './api'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import MigrationDetail from './pages/MigrationDetail'
import Settings from './pages/Settings'
import Layout from './components/Layout'

function App() {
  const [isAuthenticated, setIsAuthenticated] = useState(false)
  const [isLoading, setIsLoading] = useState(true)

  const { data: authStatus } = useQuery({
    queryKey: ['authStatus'],
    queryFn: getAuthStatus,
  })

  useEffect(() => {
    const token = localStorage.getItem('token')
    if (token) {
      getCurrentUser()
        .then(() => {
          setIsAuthenticated(true)
          setIsLoading(false)
        })
        .catch(() => {
          localStorage.removeItem('token')
          setIsAuthenticated(false)
          setIsLoading(false)
        })
    } else {
      setIsLoading(false)
    }
  }, [])

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    )
  }

  return (
    <Routes>
      <Route
        path="/login"
        element={
          isAuthenticated ? (
            <Navigate to="/" replace />
          ) : (
            <Login
              needsSetup={authStatus?.needs_setup}
              onLogin={() => setIsAuthenticated(true)}
            />
          )
        }
      />
      <Route
        path="/"
        element={
          isAuthenticated ? (
            <Layout onLogout={() => {
              localStorage.removeItem('token')
              setIsAuthenticated(false)
            }}>
              <Dashboard />
            </Layout>
          ) : (
            <Navigate to="/login" replace />
          )
        }
      />
      <Route
        path="/migrations/:id"
        element={
          isAuthenticated ? (
            <Layout onLogout={() => {
              localStorage.removeItem('token')
              setIsAuthenticated(false)
            }}>
              <MigrationDetail />
            </Layout>
          ) : (
            <Navigate to="/login" replace />
          )
        }
      />
      <Route
        path="/settings"
        element={
          isAuthenticated ? (
            <Layout onLogout={() => {
              localStorage.removeItem('token')
              setIsAuthenticated(false)
            }}>
              <Settings />
            </Layout>
          ) : (
            <Navigate to="/login" replace />
          )
        }
      />
    </Routes>
  )
}

export default App

