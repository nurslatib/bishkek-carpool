import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { auth, carpoolApi } from '../api/carpool'
import { ApiError } from '../api/client'
import { inTelegram, telegramInitData } from '../telegram/webApp'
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

/**
 * The signed-in user. Inside Telegram the signed launch data signs the user in,
 * and signs them in again when the token expires; elsewhere the user logs in by email.
 */
export function useSession(onMessage: (message: string) => void) {
  const [session, setSession] = useState<Stored | null>(readStored)
  const [user, setUser] = useState<User | null>(null)
  const [signingIn, setSigningIn] = useState(() => inTelegram && !readStored())
  const token = session?.token || ''
  const api = useMemo(() => carpoolApi(token), [token])
  const started = useRef(false)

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

  const signInWithTelegram = useCallback(async () => {
    setSigningIn(true)
    try {
      const result = await auth.telegram(telegramInitData)
      login(result.access_token, result.expires_in)
    } catch (cause) {
      logout()
      onMessage(cause instanceof Error ? cause.message : 'Не удалось войти через Telegram.')
    } finally {
      setSigningIn(false)
    }
  }, [login, logout, onMessage])

  /** The server refused the token, or it ran out. */
  const expire = useCallback(() => {
    logout()
    if (inTelegram) void signInWithTelegram()
    else onMessage('Сессия истекла — войдите снова.')
  }, [logout, signInWithTelegram, onMessage])

  useEffect(() => {
    if (!inTelegram || started.current || readStored()) return
    started.current = true
    void signInWithTelegram()
  }, [signInWithTelegram])

  useEffect(() => {
    if (!session) return
    const timer = window.setTimeout(expire, Math.max(0, session.expiresAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [session, expire])

  useEffect(() => {
    if (!token) return
    let current = true
    api.me().then((me) => { if (current) setUser(me) }).catch((cause) => {
      if (current && cause instanceof ApiError && cause.sessionExpired) expire()
    })
    return () => { current = false }
  }, [api, token, expire])

  return { token, api, user, login, logout, expire, signingIn, signInWithTelegram }
}
