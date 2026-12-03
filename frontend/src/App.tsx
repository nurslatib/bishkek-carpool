import { useCallback, useEffect, useState } from 'react'
import { ApiError } from './api/client'
import { AuthCard } from './components/AuthCard'
import { emptyScene, MapView, type MapPin, type MapScene } from './components/MapView'
import { pointLabels } from './components/PointFields'
import type { PanelProps, PointKey, Role, Run, Tab } from './components/types'
import { useSession } from './hooks/useSession'
import { announceReady, inTelegram } from './telegram/webApp'
import { DriverPanel } from './pages/DriverPanel'
import { PassengerPanel } from './pages/PassengerPanel'
import type { Point } from './types/api'

const initialPoints: Record<PointKey, Point> = {
  origin: { longitude: 74.569, latitude: 42.8775 }, destination: { longitude: 74.625, latitude: 42.857 },
  pickup: { longitude: 74.582, latitude: 42.872 }, dropoff: { longitude: 74.61, latitude: 42.862 },
}
const roleKeys: Record<Role, PointKey[]> = { driver: ['origin', 'destination'], passenger: ['pickup', 'dropoff'] }

export default function App() {
  const [role, setRole] = useState<Role>('passenger')
  const [tab, setTabState] = useState<Tab>('plan')
  const [points, setPoints] = useState(initialPoints)
  const [selected, setSelected] = useState<PointKey>('pickup')
  const [scene, setScene] = useState<MapScene>(emptyScene)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const { token, api, user, login, logout, expire, signingIn, signInWithTelegram } = useSession(setError)
  useEffect(announceReady, [])

  const run: Run = useCallback(async (action, options) => {
    const quiet = options?.quiet ?? false
    if (!quiet) { setBusy(true); setError(''); setNotice('') }
    try {
      await action()
      return true
    } catch (cause) {
      if (cause instanceof ApiError && cause.sessionExpired) expire()
      else if (!quiet) setError(cause instanceof Error ? cause.message : 'Операция не выполнена.')
      return false
    } finally {
      if (!quiet) setBusy(false)
    }
  }, [expire])

  const setTab = useCallback((next: Tab) => {
    setTabState(next); setScene(emptyScene); setError(''); setNotice('')
  }, [])
  function switchRole(next: Role) {
    setRole(next); setTab('plan'); setSelected(roleKeys[next][0])
  }
  const setPoint = useCallback((key: PointKey, point: Point) => {
    setPoints((current) => ({ ...current, [key]: point }))
    setScene(emptyScene)
  }, [])

  const planning = tab === 'plan'
  const editable: MapPin[] = planning ? roleKeys[role].map((key, index) => ({
    id: `edit-${key}`, kind: key, point: points[key], label: index === 0 ? 'А' : 'Б', title: pointLabels[key],
  })) : []
  const panel: PanelProps = { api, run, busy, tab, setTab, points, setPoint, selected, setSelected, showScene: setScene, setNotice }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark">↗</span><div><strong>Carpooling</strong><small>Бишкек · попутчики</small></div></div>
      <div className="segmented role-switch" aria-label="Режим">
        <button type="button" className={role === 'passenger' ? 'active' : ''} onClick={() => switchRole('passenger')}>Я пассажир</button>
        <button type="button" className={role === 'driver' ? 'active' : ''} onClick={() => switchRole('driver')}>Я водитель</button>
      </div>
      {!token ? <>
        <div className="eyebrow">{role === 'driver' ? 'Предложить поездку' : 'Найти поездку'}</div>
        <h1>{role === 'driver' ? 'Ваш маршрут — попутчикам по пути.' : 'Из точки А в точку Б — вместе.'}</h1>
        <p className="intro">{role === 'driver'
          ? 'Опубликуйте маршрут и время — подберём пассажиров с посадкой и высадкой по пути и пригласим их.'
          : 'Укажите посадку, высадку и время — найдём водителей по пути. Или опубликуйте запрос, и водитель пригласит вас сам.'}</p>
        {inTelegram ? <section className="card">
          <div className="card-heading">{signingIn ? 'Входим через Telegram…' : 'Вход через Telegram'}</div>
          <p className="hint">Аккаунт создаётся по вашему профилю Telegram: имя видят попутчики, а username — только после подтверждения поездки.</p>
          {!signingIn && <button type="button" className="primary" onClick={() => void signInWithTelegram()}>Войти через Telegram</button>}
        </section> : <AuthCard run={run} busy={busy} onLogin={login} />}
      </> : <>
        <div className="user-line"><span>{user ? `Вы вошли как ${user.name}` : 'Вход выполнен'}</span>{!inTelegram && <button type="button" className="text-button" onClick={logout}>Выйти</button>}</div>
        {role === 'passenger' ? <PassengerPanel {...panel} /> : <DriverPanel {...panel} />}
      </>}
      <p className="footnote">Маршруты считает OSRM по графу OpenStreetMap; карта — только фон. Актуальные знаки и перекрытия проверяйте на месте.</p>
      {(error || notice) && <div className="toasts">
        {error && <div className="notice error" role="alert"><span>{error}</span><button type="button" aria-label="Скрыть" onClick={() => setError('')}>×</button></div>}
        {notice && <div className="notice info" role="status"><span>{notice}</span><button type="button" aria-label="Скрыть" onClick={() => setNotice('')}>×</button></div>}
      </div>}
    </aside>
    <MapView scene={scene} editable={editable} onPick={planning ? (point) => setPoint(selected, point) : null} pickHint={planning ? pointLabels[selected] : null} />
  </div>
}
