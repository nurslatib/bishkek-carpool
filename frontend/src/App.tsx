import { useEffect, useState } from 'react'
import { divIcon, latLngBounds } from 'leaflet'
import { MapContainer, Marker, Polygon, Polyline, TileLayer, useMap, useMapEvents } from 'react-leaflet'

type Point = { longitude: number; latitude: number }
type Role = 'driver' | 'passenger'
type Key = 'origin' | 'destination' | 'pickup' | 'dropoff'
type Route = { distance_m: number; duration_seconds: number; geometry: { coordinates: [number, number][] } }
type Vehicle = { id: string; make_model: string; passenger_seats: number }
type Trip = { id: string; origin: Point; destination: Point; origin_name: string; destination_name: string; departure_at: string; status: string }
type Request = { id: string; pickup: Point; dropoff: Point; desired_departure_at: string; requested_seats: number; status: string }
type Match = { quality: 'preliminary' | 'road_checked'; detour_minutes: number | null; pickup_eta_at: string | null; driver_route: Route | null; shared_route: Route | null; trip?: Trip; request?: Request; selected_dropoff?: Point | null; walking_minutes?: number | null; corridor_m?: number | null }
type Corridor = { type: 'Polygon'; coordinates: [number, number][][] }
type GroupReport = { quality: string; reason: string | null; items: Match[]; baseline_route: Route | null; final_route: Route | null; corridor_500: Corridor | null; corridor_1000: Corridor | null; assigned_count: number; rejected: Record<string, number>; max_extra_distance_m: number | null }

const apiUrl = (import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1').replace(/\/$/, '')
const tileUrl = import.meta.env.VITE_TILE_URL || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
const tileAttribution = import.meta.env.VITE_TILE_ATTRIBUTION || '&copy; OpenStreetMap contributors'
const labels: Record<Key, string> = {
  origin: 'Точка А — старт водителя', destination: 'Точка Б — финиш водителя',
  pickup: 'Точка А — посадка', dropoff: 'Точка Б — высадка',
}
const initialPoints: Record<Key, Point> = {
  origin: { longitude: 74.569, latitude: 42.8775 }, destination: { longitude: 74.625, latitude: 42.857 },
  pickup: { longitude: 74.582, latitude: 42.872 }, dropoff: { longitude: 74.61, latitude: 42.862 },
}
const icons = Object.fromEntries((['origin', 'destination', 'pickup', 'dropoff'] as Key[]).map((key) => [key, divIcon({ className: `map-pin ${key}`, html: `<span>${key === 'origin' || key === 'pickup' ? 'А' : 'Б'}</span>`, iconSize: [34, 34], iconAnchor: [17, 17] })])) as Record<Key, ReturnType<typeof divIcon>>

function localTime(): string {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Bishkek', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(Date.now() + 90 * 60_000)).replace(' ', 'T')
}
function isoTime(value: string): string {
  const date = new Date(`${value}:00+06:00`)
  if (Number.isNaN(date.getTime())) throw new Error('Укажите корректное время поездки')
  return date.toISOString()
}
function displayTime(value: string): string {
  return new Intl.DateTimeFormat('ru-RU', { timeZone: 'Asia/Bishkek', dateStyle: 'short', timeStyle: 'short' }).format(new Date(value))
}
function positions(route: Route): [number, number][] {
  return route.geometry.coordinates.map(([lon, lat]) => [lat, lon])
}
function corridorPositions(corridor: Corridor): [number, number][][] {
  return corridor.coordinates.map((ring) => ring.map(([lon, lat]) => [lat, lon]))
}
function ClickSelector({ onSelect }: { onSelect: (point: Point) => void }) {
  useMapEvents({ click: (event) => onSelect({ longitude: event.latlng.lng, latitude: event.latlng.lat }) })
  return null
}
function FitRoute({ base, shared }: { base: Route | null; shared: Route | null }) {
  const map = useMap()
  useEffect(() => {
    const points = [...(base ? positions(base) : []), ...(shared ? positions(shared) : [])]
    if (points.length > 1) map.fitBounds(latLngBounds(points), { padding: [40, 40] })
  }, [map, base, shared])
  return null
}
async function api<T>(path: string, token: string, method = 'GET', body?: object): Promise<T> {
  const response = await fetch(`${apiUrl}${path}`, { method, headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) })
  const payload = await response.json().catch(() => null)
  if (!response.ok) throw new Error(typeof payload?.detail === 'string' ? payload.detail : `HTTP ${response.status}`)
  return payload as T
}

export default function App() {
  const [role, setRole] = useState<Role>('passenger')
  const [points, setPoints] = useState(initialPoints)
  const [selected, setSelected] = useState<Key>('pickup')
  const [token, setToken] = useState('')
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [time, setTime] = useState(localTime)
  const [seats, setSeats] = useState(1)
  const [maxDetour, setMaxDetour] = useState(15)
  const [vehicles, setVehicles] = useState<Vehicle[]>([])
  const [vehicleId, setVehicleId] = useState('')
  const [model, setModel] = useState('Toyota Prius')
  const [color, setColor] = useState('Белый')
  const [vehicleSeats, setVehicleSeats] = useState(3)
  const [trips, setTrips] = useState<Trip[]>([])
  const [tripId, setTripId] = useState('')
  const [requests, setRequests] = useState<Request[]>([])
  const [matches, setMatches] = useState<Match[]>([])
  const [selectedMatch, setSelectedMatch] = useState<Match | null>(null)
  const [searched, setSearched] = useState(false)
  const [baseRoute, setBaseRoute] = useState<Route | null>(null)
  const [sharedRoute, setSharedRoute] = useState<Route | null>(null)
  const [groupReport, setGroupReport] = useState<GroupReport | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const keys: Key[] = role === 'driver' ? ['origin', 'destination'] : ['pickup', 'dropoff']
  const markerKeys: Key[] = selectedMatch ? ['origin', 'destination', 'pickup', 'dropoff'] : keys

  useEffect(() => {
    if (!token) return
    Promise.all([api<Vehicle[]>('/vehicles', token), api<Trip[]>('/trips/me', token), api<Request[]>('/passenger-requests/me', token)]).then(([ownedVehicles, ownedTrips, ownRequests]) => {
      setVehicles(ownedVehicles); setTrips(ownedTrips); setRequests(ownRequests)
      setVehicleId(ownedVehicles[0]?.id || ''); setTripId(ownedTrips.find((trip) => trip.status === 'active')?.id || '')
    }).catch((cause) => setError(cause instanceof Error ? cause.message : 'Ошибка загрузки'))
  }, [token])

  function switchRole(next: Role) {
    setRole(next); setSelected(next === 'driver' ? 'origin' : 'pickup')
    setMatches([]); setSelectedMatch(null); setSearched(false); setBaseRoute(null); setSharedRoute(null); setGroupReport(null); setNotice(''); setError('')
  }
  function changePoint(key: Key, point: Point) {
    setPoints((previous) => ({ ...previous, [key]: point }))
    setMatches([]); setSelectedMatch(null); setSearched(false); setBaseRoute(null); setSharedRoute(null); setGroupReport(null); setNotice(''); setError('')
  }
  async function run(action: () => Promise<void>) {
    setBusy(true); setError(''); setNotice('')
    try { await action() } catch (cause) { setError(cause instanceof Error ? cause.message : 'Операция не выполнена') }
    finally { setBusy(false) }
  }
  async function authenticate(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await run(async () => {
      if (authMode === 'register') await api('/auth/register', '', 'POST', { name, email, password })
      const result = await api<{ access_token: string }>('/auth/login', '', 'POST', { email, password })
      setToken(result.access_token); setPassword('')
    })
  }
  async function showRoute() {
    await run(async () => {
      const result = await api<{ quality: string; route: Route | null }>('/routing/route', token, 'POST', { origin: points[keys[0]], destination: points[keys[1]] })
      setSelectedMatch(null)
      setGroupReport(null)
      setBaseRoute(result.route); setSharedRoute(null)
      if (result.quality !== 'road_checked') setNotice('OSRM не подтвердил дорожный маршрут. Линия не показана.')
    })
  }
  async function addVehicle() {
    await run(async () => {
      const vehicle = await api<Vehicle>('/vehicles', token, 'POST', { make_model: model, color, passenger_seats: vehicleSeats })
      setVehicles((current) => [vehicle, ...current]); setVehicleId(vehicle.id)
    })
  }
  async function findPassengers(id: string) {
    const result = await api<GroupReport>(`/trips/${id}/passengers`, token)
    const trip = trips.find((item) => item.id === id)
    if (trip) setPoints((current) => ({ ...current, origin: trip.origin, destination: trip.destination }))
    setSelectedMatch(null); setBaseRoute(result.baseline_route); setSharedRoute(result.final_route); setGroupReport(result)
    setMatches(result.items); setSearched(true)
    if (result.quality === 'preliminary') setNotice(`Подбор предварительный: ${result.reason || 'маршрутизатор недоступен'}. Подтверждённых пассажиров нет.`)
  }
  async function findDrivers() {
    const result = await api<{ quality: string; items: Match[] }>('/trips/search', token, 'POST', { pickup: points.pickup, dropoff: points.dropoff, desired_departure_at: isoTime(time), requested_seats: seats })
    setSelectedMatch(null); setBaseRoute(null); setSharedRoute(null); setGroupReport(null)
    setMatches(result.items); setSearched(true)
    if (result.quality === 'preliminary' && result.items.length) setNotice('Совпадения предварительные: дорожная проверка недоступна.')
  }
  async function publish() {
    await run(async () => {
      if (role === 'driver') {
        if (!vehicleId) throw new Error('Сначала добавьте автомобиль')
        const trip = await api<Trip>('/trips', token, 'POST', { vehicle_id: vehicleId, origin: points.origin, destination: points.destination, origin_name: 'Точка А', destination_name: 'Точка Б', departure_at: isoTime(time), offered_seats: seats, max_detour_minutes: maxDetour })
        setTrips((current) => [trip, ...current]); setTripId(trip.id)
        await findPassengers(trip.id)
      } else {
        const request = await api<Request>('/passenger-requests', token, 'POST', { pickup: points.pickup, dropoff: points.dropoff, desired_departure_at: isoTime(time), requested_seats: seats })
        setRequests((current) => [request, ...current]); await findDrivers()
      }
    })
  }
  function selectMatch(match: Match) {
    setSelectedMatch(match)
    setPoints((current) => ({ ...current,
      ...(match.trip ? { origin: match.trip.origin, destination: match.trip.destination } : {}),
      ...(match.request ? { pickup: match.request.pickup, dropoff: match.request.dropoff } : {}),
    }))
    setBaseRoute(match.driver_route); setSharedRoute(match.shared_route)
    setNotice(match.quality === 'preliminary' ? 'Совпадение предварительное — дорожная линия не подтверждена.' : '')
  }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark">↗</span><div><strong>Carpooling</strong><small>Бишкек · маршруты</small></div></div>
      <div className="segmented role-switch" aria-label="Режим поездки"><button type="button" className={role === 'passenger' ? 'active' : ''} onClick={() => switchRole('passenger')}>Я пассажир</button><button type="button" className={role === 'driver' ? 'active' : ''} onClick={() => switchRole('driver')}>Я водитель</button></div>
      <div className="eyebrow">{role === 'driver' ? 'Предложить поездку' : 'Найти поездку'}</div>
      <h1>{role === 'driver' ? 'Ваш маршрут — попутчикам по пути.' : 'Из точки А в точку Б — вместе.'}</h1>
      <p className="intro">{role === 'driver' ? 'Укажите маршрут и время. Найдём пассажиров с посадкой и высадкой по пути.' : 'Укажите посадку, высадку и время. Водитель увидит ваш запрос, если поездка подходит.'}</p>
      {!token ? <section className="card auth-card"><div className="segmented"><button type="button" className={authMode === 'login' ? 'active' : ''} onClick={() => setAuthMode('login')}>Вход</button><button type="button" className={authMode === 'register' ? 'active' : ''} onClick={() => setAuthMode('register')}>Регистрация</button></div><form onSubmit={authenticate}>{authMode === 'register' && <label>Имя<input required minLength={2} value={name} onChange={(event) => setName(event.target.value)} /></label>}<label>Email<input required type="email" value={email} onChange={(event) => setEmail(event.target.value)} /></label><label>Пароль<input required type="password" minLength={authMode === 'register' ? 10 : undefined} value={password} onChange={(event) => setPassword(event.target.value)} /></label><button className="primary" disabled={busy}>{authMode === 'login' ? 'Войти' : 'Создать аккаунт'}</button></form><p className="hint">Один аккаунт для обоих режимов. Для теста используйте вымышленные данные.</p></section> : <>
        <section className="card"><div className="card-heading"><span>{role === 'driver' ? 'Маршрут водителя' : 'Маршрут пассажира'}</span><button className="text-button" onClick={() => setToken('')}>Выйти</button></div><p className="hint">Выберите А или Б и кликните на карте. Координаты можно изменить вручную.</p><div className="point-list">{keys.map((key) => <div className={`point-item ${selected === key ? 'selected' : ''}`} key={key}><button type="button" className="point-select" onClick={() => setSelected(key)}><span className={`point-dot ${key}`} />{labels[key]}</button><div className="coordinate-row"><label>Долгота<input aria-label={`${labels[key]} — долгота`} type="number" step="any" value={points[key].longitude} onChange={(event) => changePoint(key, { ...points[key], longitude: Number(event.target.value) })} /></label><label>Широта<input aria-label={`${labels[key]} — широта`} type="number" step="any" value={points[key].latitude} onChange={(event) => changePoint(key, { ...points[key], latitude: Number(event.target.value) })} /></label></div></div>)}</div>
          <label className="form-field">{role === 'driver' ? 'Отправление' : 'Желаемая посадка'} · Бишкек<input type="datetime-local" value={time} onChange={(event) => setTime(event.target.value)} /></label><label className="form-field">{role === 'driver' ? 'Свободных мест' : 'Нужно мест'}<input type="number" min={1} max={8} value={seats} onChange={(event) => setSeats(Number(event.target.value))} /></label>
          {role === 'driver' && <><label className="form-field">Максимальный объезд, мин<input type="number" min={0} max={120} value={maxDetour} onChange={(event) => setMaxDetour(Number(event.target.value))} /></label>{vehicles.length > 0 && <label className="form-field">Автомобиль<select value={vehicleId} onChange={(event) => setVehicleId(event.target.value)}>{vehicles.map((vehicle) => <option key={vehicle.id} value={vehicle.id}>{vehicle.make_model} · {vehicle.passenger_seats} мест</option>)}</select></label>}</>}
          <button className="secondary" disabled={busy} onClick={showRoute}>Показать дорожный маршрут А → Б</button><button className="primary" disabled={busy} onClick={publish}>{busy ? 'Подождите…' : role === 'driver' ? 'Опубликовать поездку и найти пассажиров' : 'Опубликовать запрос и найти водителей'}</button></section>
        {role === 'driver' && <>{vehicles.length === 0 && <section className="card"><div className="card-heading">Добавить автомобиль</div><p className="hint">Нужен для публикации поездки.</p><label>Марка и модель<input value={model} onChange={(event) => setModel(event.target.value)} /></label><label className="form-field">Цвет<input value={color} onChange={(event) => setColor(event.target.value)} /></label><label className="form-field">Пассажирских мест<input type="number" min={1} max={8} value={vehicleSeats} onChange={(event) => setVehicleSeats(Number(event.target.value))} /></label><button className="secondary" disabled={busy} onClick={addVehicle}>Сохранить автомобиль</button></section>}{trips.some((trip) => trip.status === 'active') && <section className="card"><div className="card-heading">Мои поездки</div><label className="form-field">Выберите поездку<select value={tripId} onChange={(event) => setTripId(event.target.value)}>{trips.filter((trip) => trip.status === 'active').map((trip) => <option key={trip.id} value={trip.id}>{displayTime(trip.departure_at)} · А → Б</option>)}</select></label><button className="secondary" disabled={busy || !tripId} onClick={() => run(() => findPassengers(tripId))}>Найти пассажиров</button></section>}</>}
        {role === 'passenger' && <><p className="hint">Моих активных запросов: {requests.filter((request) => request.status === 'active').length}</p><button className="secondary" disabled={busy} onClick={() => run(findDrivers)}>Обновить поиск водителей</button></>}
      </>}
      {error && <div className="notice error" role="alert">{error}</div>}{notice && <div className="notice warning" role="status">{notice}</div>}
      {groupReport && <section className="card result-card">
        <div className="card-heading">Групповой подбор · {groupReport.quality === 'road_checked' ? 'дорожная проверка' : 'предварительно'}</div>
        <div className="metric"><span>Подобрано пассажиров</span><strong>{groupReport.assigned_count}</strong></div>
        {groupReport.baseline_route && <div className="metric"><span>Исходный маршрут</span><strong>{(groupReport.baseline_route.distance_m / 1000).toFixed(1)} км · {Math.round(groupReport.baseline_route.duration_seconds / 60)} мин</strong></div>}
        {groupReport.final_route && <div className="metric"><span>После подбора</span><strong>{(groupReport.final_route.distance_m / 1000).toFixed(1)} км · {Math.round(groupReport.final_route.duration_seconds / 60)} мин</strong></div>}
        {groupReport.baseline_route && groupReport.final_route && <div className="metric"><span>Дополнительно</span><strong>+{Math.max(0, (groupReport.final_route.distance_m - groupReport.baseline_route.distance_m) / 1000).toFixed(1)} км · +{Math.max(0, Math.round((groupReport.final_route.duration_seconds - groupReport.baseline_route.duration_seconds) / 60))} мин</strong></div>}
        {Object.entries(groupReport.rejected).map(([reason, count]) => <p className="hint" key={reason}>Не подошли ({reason}): {count}</p>)}
        <p className="hint">Подбор — предложение, не бронь. Общий предел дополнительного пути: {groupReport.max_extra_distance_m == null ? 'неизвестен' : `${(groupReport.max_extra_distance_m / 1000).toFixed(1)} км`}.</p>
      </section>}
      {baseRoute && !groupReport && <section className="card result-card"><div className="result-heading"><span className="status-dot" />Проверено по дорожному графу</div><div className="metric"><span>Основной маршрут</span><strong>{(baseRoute.distance_m / 1000).toFixed(1)} км · {Math.round(baseRoute.duration_seconds / 60)} мин</strong></div>{sharedRoute && <div className="metric"><span>Через пассажира</span><strong>{(sharedRoute.distance_m / 1000).toFixed(1)} км · {Math.round(sharedRoute.duration_seconds / 60)} мин</strong></div>}</section>}
      {matches.length > 0 && <section className="card"><div className="card-heading">{role === 'driver' ? 'Подходящие пассажиры' : 'Подходящие водители'}</div>{matches.map((match) => <div className="match-item" key={match.request?.id || match.trip?.id}><strong>{match.request ? `А → Б · ${match.request.requested_seats} мест` : `${match.trip?.origin_name} → ${match.trip?.destination_name}`}</strong><span>{match.request ? `Посадка: ${displayTime(match.pickup_eta_at || match.request.desired_departure_at)}` : `Выезд: ${displayTime(match.trip!.departure_at)}`}</span><span>{match.quality === 'road_checked' ? `Дорожный объезд: +${match.detour_minutes?.toFixed(1)} мин` : 'Предварительное совпадение'}</span>{match.selected_dropoff && <span>Высадка у маршрута · пешком {match.walking_minutes?.toFixed(1)} мин · коридор {match.corridor_m} м</span>}<button className="secondary" onClick={() => selectMatch(match)}>Показать совпадение</button></div>)}</section>}
      {searched && matches.length === 0 && <div className="notice warning">Совпадений пока нет. Для проверки создайте поездку и запрос двумя разными аккаунтами на близкое время.</div>}
      <p className="footnote">Совпадение не является бронью. OSRM рассчитывает дорожные линии; тайлы карты служат только фоном. Актуальные знаки проверяйте на месте.</p>
    </aside>
    <main className="map-area">
      <div className="map-topbar"><span className="map-topbar-title">Карта маршрута</span><span className="map-topbar-hint">Клик изменяет: {labels[selected]}</span></div>
      <MapContainer center={[42.87, 74.596]} zoom={13} scrollWheelZoom className="map">
        <TileLayer url={tileUrl} attribution={tileAttribution} />
        <ClickSelector onSelect={(point) => changePoint(selected, point)} />
        {groupReport?.corridor_1000 && <Polygon positions={corridorPositions(groupReport.corridor_1000)} pathOptions={{ color: '#7289a0', weight: 1, fillOpacity: 0.04 }} />}
        {groupReport?.corridor_500 && <Polygon positions={corridorPositions(groupReport.corridor_500)} pathOptions={{ color: '#305f82', weight: 1, fillOpacity: 0.1 }} />}
        {markerKeys.map((key) => <Marker key={key} position={[points[key].latitude, points[key].longitude]} icon={icons[key]} title={labels[key]} />)}
        {role === 'driver' && groupReport?.items.map((match, index) => match.request && <Marker key={`pickup-${match.request.id}`} position={[match.request.pickup.latitude, match.request.pickup.longitude]} icon={divIcon({ className: 'map-pin pickup', html: `<span>${index + 1}</span>`, iconSize: [34, 34], iconAnchor: [17, 17] })} title={`Посадка ${index + 1}`} />)}
        {role === 'driver' && groupReport?.items.map((match, index) => match.selected_dropoff && <Marker key={`dropoff-${match.request?.id}`} position={[match.selected_dropoff.latitude, match.selected_dropoff.longitude]} icon={divIcon({ className: 'map-pin dropoff', html: `<span>${index + 1}</span>`, iconSize: [34, 34], iconAnchor: [17, 17] })} title={`Высадка ${index + 1}`} />)}
        {baseRoute && <Polyline positions={positions(baseRoute)} pathOptions={{ color: '#305f82', weight: 6, opacity: 0.78, dashArray: '9 10' }} />}
        {sharedRoute && <Polyline positions={positions(sharedRoute)} pathOptions={{ color: '#e56b3a', weight: 6, opacity: 0.92 }} />}
        <FitRoute base={baseRoute} shared={sharedRoute} />
      </MapContainer>
      <div className="map-legend"><span><i className="legend-line base" />Исходный маршрут А → Б</span><span><i className="legend-line shared" />Маршрут с пассажирами</span>{groupReport && <span>Зоны посадки: 500 / 1000 м</span>}</div>
    </main>
  </div>
}
