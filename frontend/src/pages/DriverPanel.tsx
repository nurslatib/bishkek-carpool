import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { BookingCard } from '../components/BookingCard'
import { emptyScene, type MapScene } from '../components/MapView'
import { PointFields } from '../components/PointFields'
import { Tabs } from '../components/Tabs'
import type { PanelProps, PointKey } from '../components/types'
import { usePolling } from '../hooks/usePolling'
import {
  bishkekInputValue, bookingStatusText, formatClock, formatTime, groupReasonText, kmText, minutesText,
  passengersText, rejectedText, routeText, seatsText, toIsoInstant, walks,
} from '../lib/format'
import { hubName } from '../lib/hubs'
import { bookingPins, passengerPins, tripPins } from '../lib/pins'
import { keepIfEqual } from '../lib/state'
import type { Booking, BookingRef, PassengerMatch, PassengerMatchResponse, Trip, Vehicle } from '../types/api'

const keys: PointKey[] = ['origin', 'destination']
const recentMs = 3 * 60 * 60_000
const tripStatusText = { active: 'активна', cancelled: 'отменена', completed: 'завершена' } as const
const tripTimeText = (trip: Trip) =>
  `${formatTime(trip.departure_at)}${trip.arrive_by ? ` · прибытие к ${formatClock(trip.arrive_by)}` : ''}`

export function DriverPanel({
  api, run, busy, tab, setTab, points, setPoint, hubs, hubIds, setHub, selected, setSelected, showScene, setNotice,
}: PanelProps) {
  const [vehicles, setVehicles] = useState<Vehicle[]>([])
  const [trips, setTrips] = useState<Trip[]>([])
  const [incoming, setIncoming] = useState<Booking[]>([])
  const [loaded, setLoaded] = useState(false)
  const [tripId, setTripId] = useState('')
  const [proposal, setProposal] = useState<{ tripId: string; report: PassengerMatchResponse } | null>(null)

  const [originName, setOriginName] = useState('')
  const [destinationName, setDestinationName] = useState('')
  const [time, setTime] = useState(() => bishkekInputValue())
  const [seats, setSeats] = useState(3)
  const [maxDetour, setMaxDetour] = useState(15)
  const [vehicleId, setVehicleId] = useState('')
  const [model, setModel] = useState('')
  const [color, setColor] = useState('')
  const [vehicleSeats, setVehicleSeats] = useState(4)

  const load = useCallback(async () => {
    const [nextVehicles, nextTrips, nextIncoming] = await Promise.all([api.vehicles(), api.myTrips(), api.incoming()])
    setVehicles(keepIfEqual(nextVehicles))
    setTrips(keepIfEqual(nextTrips))
    setIncoming(keepIfEqual(nextIncoming))
    setLoaded(true)
  }, [api])
  const refresh = useCallback(() => { void run(load, { quiet: true }) }, [run, load])
  usePolling(refresh, 30_000)
  useEffect(() => { if (tab === 'mine') refresh() }, [tab, refresh])

  const vehicle = vehicles.find((item) => item.id === vehicleId) ?? vehicles[0] ?? null
  // A trip to a hub is published by its arrival time; the departure is derived (ADR 0008).
  const originHub = hubName(hubs, hubIds.origin)
  const destinationHub = hubName(hubs, hubIds.destination)
  const toHub = hubIds.destination !== null
  const now = Date.now()
  const upcoming = trips
    .filter((trip) => trip.status === 'active' && Date.parse(trip.departure_at) > now - recentMs)
    .sort((a, b) => Date.parse(a.departure_at) - Date.parse(b.departure_at))
  const past = trips.filter((trip) => !upcoming.includes(trip))
  const selectedTrip = upcoming.find((trip) => trip.id === tripId) ?? upcoming[0] ?? null
  const report = proposal && proposal.tripId === selectedTrip?.id ? proposal.report : null

  const waiting = (booking: Booking) => booking.status === 'pending' && booking.initiated_by === 'passenger'
  const takenSeats = (trip: Trip) => incoming
    .filter((booking) => booking.trip_id === trip.id && booking.status === 'confirmed')
    .reduce((sum, booking) => sum + booking.requested_seats, 0)
  const attention = incoming.filter((booking) => waiting(booking) && upcoming.some((trip) => trip.id === booking.trip_id)).length
  const ofTrip = incoming.filter((booking) => booking.trip_id === selectedTrip?.id)
  const asking = ofTrip.filter(waiting)
  const riding = ofTrip.filter((booking) => booking.status === 'confirmed')
  const invited = ofTrip.filter((booking) => booking.status === 'pending' && booking.initiated_by === 'driver')
  const closed = ofTrip.filter((booking) => booking.status === 'rejected' || booking.status === 'cancelled')

  // The proposal is a snapshot; its invitations move on (accepted, declined) as bookings refresh.
  const liveRef = (match: PassengerMatch): BookingRef | null => {
    const live = match.booking && incoming.find((booking) => booking.id === match.booking!.id)
    return live ? { id: live.id, status: live.status, initiated_by: live.initiated_by } : match.booking
  }
  const isOpen = (ref: BookingRef | null) => ref?.status === 'pending' || ref?.status === 'confirmed'
  const nobodyPicked = !report || report.assigned_count + report.confirmed_count === 0

  // The selected trip, its confirmed passengers (✓) and the numbered proposal.
  const scene = useMemo<MapScene | null>(() => {
    if (!selectedTrip) return null
    const confirmed = incoming
      .filter((booking) => booking.trip_id === selectedTrip.id && booking.status === 'confirmed')
      .flatMap((booking) => bookingPins(booking, '✓'))
    const confirmedIds = new Set(incoming.filter((booking) => booking.status === 'confirmed').map((booking) => booking.id))
    const proposed = report?.items.flatMap((match, index) => (match.booking && confirmedIds.has(match.booking.id) ? [] :
      passengerPins(match.request.id, match.selected_pickup ?? match.request.pickup, match.selected_dropoff ?? match.request.dropoff, String(index + 1), `пассажир ${index + 1}`))) ?? []
    const picked = report && report.assigned_count + report.confirmed_count > 0
    return {
      pins: [...tripPins(selectedTrip), ...confirmed, ...proposed],
      base: report?.baseline_route ?? null,
      shared: picked ? report.final_route : null,
      corridors: report ? { narrow: report.corridor_500, wide: report.corridor_1000 } : null,
    }
  }, [selectedTrip, incoming, report])
  useEffect(() => { if (tab === 'mine' && scene) showScene(scene) }, [tab, scene, showScene])

  async function addVehicle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await run(async () => {
      const created = await api.addVehicle({ make_model: model, color, passenger_seats: vehicleSeats })
      setVehicleId(created.id)
      setSeats((current) => Math.min(current, created.passenger_seats))
      await load()
      setNotice('Автомобиль сохранён. Теперь можно опубликовать поездку.')
    })
  }

  async function showRoute() {
    await run(async () => {
      const result = await api.route(points.origin, points.destination)
      showScene({ ...emptyScene, base: result.route })
      if (!result.route) setNotice(result.reason === 'no_route' ? 'По дорогам между этими точками нет маршрута.' : 'Сервис дорожных маршрутов недоступен — линия не показана.')
    })
  }

  async function findPassengers(trip: Trip) {
    const result = await api.findPassengers(trip.id)
    setProposal({ tripId: trip.id, report: result })
    if (result.quality === 'preliminary') setNotice(`Подбор не выполнен: ${result.reason ? groupReasonText[result.reason] : 'маршрутизатор недоступен'}.`)
    else if (!result.items.length) setNotice('Подходящих пассажиров пока нет. Новые запросы появляются со временем — повторите подбор позже.')
  }

  async function publish(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await run(async () => {
      if (!vehicle) throw new Error('Сначала добавьте автомобиль.')
      const trip = await api.createTrip({
        vehicle_id: vehicle.id,
        ...(hubIds.origin ? { origin_hub_id: hubIds.origin } : { origin: points.origin, origin_name: originName.trim() }),
        ...(hubIds.destination
          ? { destination_hub_id: hubIds.destination, arrive_by: toIsoInstant(time) }
          : { destination: points.destination, destination_name: destinationName.trim(), departure_at: toIsoInstant(time) }),
        offered_seats: Math.min(seats, vehicle.passenger_seats), max_detour_minutes: maxDetour,
      })
      await load()
      setTripId(trip.id)
      setTab('mine')
      setNotice(trip.arrive_by
        ? `Поездка опубликована. Выезд в ${formatClock(trip.departure_at)} — так вы будете у ${trip.destination_name} к ${formatClock(trip.arrive_by)} даже с объездом за попутчиками.`
        : 'Поездка опубликована: пассажиры увидят её в поиске.')
      await findPassengers(trip)
    })
  }

  function updateProposal(requestId: string, booking: BookingRef) {
    setProposal((current) => current && { ...current, report: { ...current.report,
      items: current.report.items.map((item) => (item.request.id === requestId ? { ...item, booking } : item)) } })
  }

  async function invite(trip: Trip, match: PassengerMatch) {
    await run(async () => {
      const booking = await api.invite(trip.id, { passenger_request_id: match.request.id, pickup: match.selected_pickup, dropoff: match.selected_dropoff })
      updateProposal(match.request.id, { id: booking.id, status: booking.status, initiated_by: booking.initiated_by })
      await load()
      setNotice('Приглашение отправлено. Пассажир примет или отклонит его у себя в «Мои поездки».')
    })
  }

  // A confirmed passenger changes the route, so the old proposal no longer holds.
  const confirm = (booking: Pick<Booking, 'id'>) => run(async () => {
    await api.confirm(booking.id)
    setProposal(null)
    await load()
    setNotice('Пассажир подтверждён. Подбор сброшен: нажмите «Подобрать пассажиров», чтобы найти попутчиков на оставшиеся места.')
  })
  const reject = (booking: Booking) => run(async () => {
    await api.reject(booking.id)
    await load()
    setNotice('Заявка отклонена.')
  })
  const cancel = (booking: Booking) => {
    const text = booking.status === 'confirmed'
      ? `Отменить бронь пассажира ${booking.passenger_name}? Он увидит отмену.`
      : 'Отозвать приглашение?'
    if (!window.confirm(text)) return
    void run(async () => {
      await api.cancelBooking(booking.id)
      if (booking.status === 'confirmed') setProposal(null)
      await load()
      setNotice(booking.status === 'confirmed' ? 'Бронь пассажира отменена, место свободно.' : 'Приглашение отозвано.')
    })
  }

  async function cancelTrip(trip: Trip) {
    if (!window.confirm('Отменить поездку? Все заявки, приглашения и подтверждённые брони по ней будут отменены.')) return
    await run(async () => {
      await api.cancelTrip(trip.id)
      setProposal(null)
      await load()
      setNotice('Поездка отменена. Пассажиры увидят это в своих бронях.')
    })
  }

  const showBooking = (booking: Booking) => {
    if (selectedTrip) showScene({ ...emptyScene, pins: [...tripPins(selectedTrip), ...bookingPins(booking)] })
  }
  const bookingCards = (list: Booking[]) => list.map((booking) =>
    <BookingCard key={booking.id} booking={booking} viewer="driver" busy={busy} onShow={showBooking} onConfirm={confirm} onReject={reject} onCancel={cancel} />)

  return <>
    <Tabs tab={tab} setTab={setTab} planLabel="Новая поездка" attention={attention} />
    {tab === 'plan' ? <>
      {loaded && !vehicle && <form className="card" onSubmit={addVehicle}>
        <div className="card-heading">Ваш автомобиль</div>
        <p className="hint">Нужен, чтобы опубликовать поездку. Марку и цвет увидят пассажиры, чтобы узнать машину.</p>
        <label>Марка и модель<input required minLength={2} maxLength={100} placeholder="Toyota Prius" value={model} onChange={(event) => setModel(event.target.value)} /></label>
        <label className="form-field">Цвет<input required minLength={2} maxLength={50} placeholder="белый" value={color} onChange={(event) => setColor(event.target.value)} /></label>
        <label className="form-field">Пассажирских мест<input required type="number" min={1} max={8} value={vehicleSeats} onChange={(event) => setVehicleSeats(Number(event.target.value))} /></label>
        <button className="primary" disabled={busy}>Сохранить автомобиль</button>
      </form>}

      <form className="card" onSubmit={publish}>
        <div className="card-heading">Маршрут поездки</div>
        <PointFields keys={keys} points={points} selected={selected} onSelect={setSelected} onChange={setPoint} hubs={hubs} hubIds={hubIds} onHub={setHub} />
        <div className="field-pair">
          <label className="form-field">Откуда{originHub
            ? <input disabled value={originHub} />
            : <input required minLength={2} maxLength={120} placeholder="мкр. Асанбай" value={originName} onChange={(event) => setOriginName(event.target.value)} />}</label>
          <label className="form-field">Куда{destinationHub
            ? <input disabled value={destinationHub} />
            : <input required minLength={2} maxLength={120} placeholder="ул. Токтогула, 125" value={destinationName} onChange={(event) => setDestinationName(event.target.value)} />}</label>
        </div>
        <label className="form-field">{toHub ? 'Приехать к' : 'Отправление'} · время Бишкека<input required type="datetime-local" value={time} onChange={(event) => setTime(event.target.value)} /></label>
        {toHub && <p className="hint">Время выезда посчитаем сами: дорога плюс ваш запас на объезд — так вы успеете к сроку, даже забрав всех попутчиков.</p>}
        <div className="field-pair">
          <label className="form-field">Свободных мест<input required type="number" min={1} max={vehicle?.passenger_seats ?? 8} value={seats} onChange={(event) => setSeats(Number(event.target.value))} /></label>
          <label className="form-field">Объезд до, мин<input required type="number" min={0} max={120} value={maxDetour} onChange={(event) => setMaxDetour(Number(event.target.value))} /></label>
        </div>
        {vehicles.length > 1 && <label className="form-field">Автомобиль<select value={vehicle?.id ?? ''} onChange={(event) => setVehicleId(event.target.value)}>{vehicles.map((item) => <option key={item.id} value={item.id}>{item.make_model}, {item.color} · {seatsText(item.passenger_seats)}</option>)}</select></label>}
        {vehicles.length === 1 && vehicle && <p className="hint">Автомобиль: {vehicle.make_model}, {vehicle.color} · {seatsText(vehicle.passenger_seats)}</p>}
        <button type="button" className="secondary" disabled={busy} onClick={showRoute}>Показать маршрут по дорогам</button>
        <button className="primary" disabled={busy || !vehicle}>{busy ? 'Подождите…' : 'Опубликовать и подобрать пассажиров'}</button>
      </form>
    </> : <>
      <section className="card">
        <div className="card-heading">Ближайшие поездки<button type="button" className="text-button" onClick={refresh}>Обновить</button></div>
        {loaded && upcoming.length === 0 && <p className="hint">Активных поездок нет — опубликуйте новую во вкладке «Новая поездка».</p>}
        {upcoming.map((trip) => {
          const pending = incoming.filter((booking) => booking.trip_id === trip.id && waiting(booking)).length
          return <button type="button" key={trip.id} className={`trip-row ${trip.id === selectedTrip?.id ? 'selected' : ''}`} onClick={() => setTripId(trip.id)}>
            <strong>{trip.origin_name} → {trip.destination_name}</strong>
            <span>{tripTimeText(trip)} · занято {takenSeats(trip)} из {trip.offered_seats}</span>
            {pending > 0 && <span className="badge" aria-label={`новых заявок: ${pending}`}>{pending}</span>}
          </button>
        })}
      </section>

      {selectedTrip && <section className="card">
        <div className="card-heading">{selectedTrip.origin_name} → {selectedTrip.destination_name}</div>
        <p className="hint">{tripTimeText(selectedTrip)} · свободно {seatsText(selectedTrip.offered_seats - takenSeats(selectedTrip))} из {selectedTrip.offered_seats} · объезд до {minutesText(selectedTrip.max_detour_minutes)}</p>
        <div className="item-actions">
          <button type="button" className="secondary accept" disabled={busy} onClick={() => run(() => findPassengers(selectedTrip))}>Подобрать пассажиров</button>
          <button type="button" className="secondary danger" disabled={busy} onClick={() => cancelTrip(selectedTrip)}>Отменить поездку</button>
        </div>
        {asking.length > 0 && <><h3 className="subheading">Просятся в поездку</h3>{bookingCards(asking)}</>}
        {riding.length > 0 && <><h3 className="subheading">Едут с вами</h3>{bookingCards(riding)}</>}
        {invited.length > 0 && <><h3 className="subheading">Ждут ответа на приглашение</h3>{bookingCards(invited)}</>}
        {!asking.length && !riding.length && !invited.length && <p className="hint">Пассажиров пока нет. Нажмите «Подобрать пассажиров» — покажем запросы по пути и предложим, кого пригласить.</p>}
        {closed.length > 0 && <details className="history"><summary>Отклонённые и отменённые · {closed.length}</summary>{bookingCards(closed)}</details>}
      </section>}

      {selectedTrip && report && <section className="card result-card">
        <div className="card-heading">Подбор пассажиров<span className="muted">{report.quality === 'road_checked' ? 'проверено по дорогам' : 'предварительно'}</span></div>
        {report.confirmed_count > 0 && <div className="metric"><span>Уже едут с вами</span><strong>{passengersText(report.confirmed_count)}</strong></div>}
        <div className="metric"><span>Предлагаем пригласить</span><strong>{passengersText(report.assigned_count)}</strong></div>
        {report.baseline_route && <div className="metric"><span>Ваш маршрут без попутчиков</span><strong>{routeText(report.baseline_route)}</strong></div>}
        {!nobodyPicked && report.final_route && <div className="metric"><span>С попутчиками</span><strong>{routeText(report.final_route)}</strong></div>}
        {!nobodyPicked && report.baseline_route && report.final_route && <div className="metric accent"><span>Крюк</span><strong>+{kmText(Math.max(0, report.final_route.distance_m - report.baseline_route.distance_m))} · +{minutesText((report.final_route.duration_seconds - report.baseline_route.duration_seconds) / 60)}</strong></div>}
        {report.items.map((match, index) => { const ref = liveRef(match); return <div className="item" key={match.request.id}>
          <div className="item-heading">
            <strong>Пассажир {index + 1} · {seatsText(match.request.requested_seats)}</strong>
            {ref && <span className={`chip ${ref.status}${ref.status === 'pending' && ref.initiated_by === 'passenger' ? ' action' : ''}`}>{bookingStatusText(ref, 'driver')}</span>}
          </div>
          <span>Посадка ≈ в {match.pickup_eta_at ? formatClock(match.pickup_eta_at) : '—'} · {match.request.desired_departure_at
            ? `хочет в ${formatClock(match.request.desired_departure_at)}`
            : `успеть к ${formatClock(match.request.arrive_by ?? '')}`}</span>
          {walks(match.pickup_walking_minutes) && <span>Посадка на вашем маршруте — пассажир подойдёт пешком за {minutesText(match.pickup_walking_minutes)}</span>}
          {walks(match.walking_minutes) && <span>Высадка у вашего маршрута, дальше пешком {minutesText(match.walking_minutes)}</span>}
          <div className="item-actions">
            {!isOpen(ref) && <button type="button" className="secondary accept" disabled={busy} onClick={() => invite(selectedTrip, match)}>Пригласить</button>}
            {ref?.status === 'pending' && ref.initiated_by === 'passenger' && <button type="button" className="secondary accept" disabled={busy} onClick={() => confirm(ref)}>Подтвердить заявку</button>}
          </div>
        </div> })}
        {Object.entries(report.rejected).filter(([, count]) => count > 0).map(([reason, count]) =>
          <p className="hint" key={reason}>Не подошли — {rejectedText(reason)}: {count}</p>)}
        <p className="hint">Это предложение, не бронь: место закрепится, когда пассажир примет приглашение. Номера совпадают с метками на карте. Общий предел дополнительного пути — {report.max_extra_distance_m == null ? 'не задан' : kmText(report.max_extra_distance_m)}.</p>
      </section>}

      {past.length > 0 && <details className="card history">
        <summary>Прошедшие и отменённые поездки · {past.length}</summary>
        {past.map((trip) => <div className="item" key={trip.id}>
          <strong>{trip.origin_name} → {trip.destination_name}</strong>
          <span>{tripTimeText(trip)} · {tripStatusText[trip.status]}</span>
        </div>)}
      </details>}
    </>}
  </>
}
