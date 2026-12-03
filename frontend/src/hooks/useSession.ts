import { useCallback, useEffect, useMemo, useState } from 'react'
import { carpoolApi } from '../api/carpool'
import { ApiError } from '../api/client'
import type { User } from '../types/api'

// sessionStorage: the token survives a reload of the tab but not its closing,
// and is dropped as soon as it expires. Nothing else about the user is stored.
const storageKey = 'carpool.session'
type Stored = { token: string; expiresAt: number }

function readStored(): Stored | null {
  try {
    const stored = JSON.parse(sessionStorage.getItem(storageKey) || 'null') as Stored | null
    return stored && typeof stored.token === 'string' && stored.expiresAt > Date.now() ? stored : null
  } catch {
    return null
  }
}

export function useSession(onExpired: () => void) {
  const [session, setSession] = useState<Stored | null>(readStored)
  const [user, setUser] = useState<User | null>(null)
  const token = session?.token || ''
  const api = useMemo(() => carpoolApi(token), [token])

  const logout = useCallback(() => {
    sessionStorage.removeItem(storageKey)
    setSession(null)
    setUser(null)
  }, [])

  const login = useCallback((accessToken: string, expiresInSeconds: number) => {
    const next = { token: accessToken, expiresAt: Date.now() + expiresInSeconds * 1000 }
    sessionStorage.setItem(storageKey, JSON.stringify(next))
    setSession(next)
  }, [])

  useEffect(() => {
    if (!session) return
    const timer = window.setTimeout(() => { logout(); onExpired() }, Math.max(0, session.expiresAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [session, logout, onExpired])

  useEffect(() => {
    if (!token) return
    let current = true
    api.me().then((me) => { if (current) setUser(me) }).catch((cause) => {
      if (current && cause instanceof ApiError && cause.sessionExpired) { logout(); onExpired() }
    })
    return () => { current = false }
  }, [api, token, logout, onExpired])

  return { token, api, user, login, logout, expiresAt: session?.expiresAt ?? null }
}
