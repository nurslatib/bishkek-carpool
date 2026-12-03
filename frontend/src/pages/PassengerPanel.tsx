import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { BookingCard } from '../components/BookingCard'
import { emptyScene } from '../components/MapView'
import { PointFields } from '../components/PointFields'
import { Tabs } from '../components/Tabs'
import type { PanelProps, PointKey } from '../components/types'
import { usePolling } from '../hooks/usePolling'
import {
  bishkekInputValue, bookingStatusText, formatClock, formatTime, minutesText, seatsText, toIsoInstant,
} from '../lib/format'
import { bookingPins, passengerPins, tripPins } from '../lib/pins'
import { keepIfEqual } from '../lib/state'
import type { Booking, PassengerRequest, Point, TripMatch, TripSearchResponse } from '../types/api'

const keys: PointKey[] = ['pickup', 'dropoff']
const recentMs = 3 * 60 * 60_000
const samePlace = (a: Point, b: Point) => Math.abs(a.longitude - b.longitude) + Math.abs(a.latitude - b.latitude) < 0.0002

export function PassengerPanel({ api, run, busy, tab, setTab, points, setPoint, selected, setSelected, showScene, setNotice }: PanelProps) {
  const [time, setTime] = useState(() => bishkekInputValue())
  const [seats, setSeats] = useState(1)
  const [results, setResults] = useState<{ signature: string; response: TripSearchResponse } | null>(null)
  const [bookings, setBookings] = useState<Booking[]>([])
  const [requests, setRequests] = useState<PassengerRequest[]>([])

  // Results belong to the points and seats they were searched for.
  const signature = JSON.stringify([points.pickup, points.dropoff, seats])
  const found = results?.signature === signature ? results.response : null

  const load = useCallback(async () => {
    const [nextBookings, nextRequests] = await Promise.all([api.myBookings(), api.myRequests()])
    setBookings(keepIfEqual(nextBookings))
    setRequests(keepIfEqual(nextRequests))
  }, [api])
  const refresh = useCallback(() => { void run(load, { quiet: true }) }, [run, load])
  usePolling(refresh, 30_000)
  useEffect(() => { if (tab === 'mine') refresh() }, [tab, refresh])

  const now = Date.now()
  const activeRequests = requests.filter((request) => request.status === 'active')
  // An invitation answers one of the passenger's requests; it may drop them off away from its point B.
  const walkGoal = (booking: Booking) => {
    const request = requests.find((item) => item.id === booking.passenger_request_id)
    return request && !samePlace(booking.dropoff, request.dropoff) ? request : null
  }
  const invitations = bookings.filter((booking) => booking.status === 'pending' && booking.initiated_by === 'driver')
  const upcoming = bookings.filter((booking) =>
    (booking.status === 'confirmed' || (booking.status === 'pending' && booking.initiated_by === 'passenger'))
    && Date.parse(booking.trip.departure_at) > now - recentMs)
  const history = bookings.filter((booking) => !invitations.includes(booking) && !upcoming.includes(booking))
  const activeOnTrip = new Map(bookings
    .filter((booking) => booking.status === 'pending' || booking.status === 'confirmed')
    .map((booking) => [booking.trip_id, booking]))

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await run(async () => {
      const response = await api.searchTrips({ pickup: points.pickup, dropoff: points.dropoff, desired_departure_at: toIsoInstant(time), requested_seats: seats })
      setResults({ signature, response })
      showScene(emptyScene)
      if (!response.items.length) setNotice('Подходящих поездок пока нет. Опубликуйте запрос — водители по пути смогут пригласить вас.')
      else if (response.quality !== 'road_checked') setNotice('Часть совпадений предварительная: дорожный маршрут не проверен.')
    })
  }

  async function book(match: TripMatch) {
    await run(async () => {
      await api.book({ trip_id: match.trip.id, pickup: points.pickup, dropoff: points.dropoff, requested_seats: seats })
      await load()
      setNotice('Запрос отправлен водителю. Ответ появится во вкладке «Мои поездки».')
    })
  }

  async function publishRequest() {
    await run(async () => {
      await api.createRequest({ pickup: points.pickup, dropoff: points.dropoff, desired_departure_at: toIsoInstant(time), requested_seats: seats })
      await load()
      setNotice('Запрос опубликован. Водители по пути увидят его и смогут пригласить вас — приглашения появятся в «Мои поездки».')
    })
  }

  function showMatch(match: TripMatch) {
    showScene({ pins: tripPins(match.trip), base: match.driver_route, shared: match.shared_route, corridors: null })
    setNotice(match.quality === 'road_checked' ? '' : 'Совпадение предварительное: дорожный маршрут не показан.')
  }

  const showBooking = (booking: Booking) => {
    const goal = walkGoal(booking)
    const walkTo = goal
      ? [{ id: `goal-${goal.id}`, kind: 'destination' as const, point: goal.dropoff, label: '★', title: 'Ваша точка Б — дальше пешком' }]
      : []
    showScene({ ...emptyScene, pins: [...bookingPins(booking), ...walkTo] })
  }

  const accept = (booking: Booking) => run(async () => {
    await api.confirm(booking.id)
    await load()
    setNotice(`Вы едете с водителем ${booking.trip.driver_name}: ${booking.trip.vehicle_make_model}, ${booking.trip.vehicle_color.toLowerCase()}. Выезд ${formatTime(booking.trip.departure_at)}.`)
  })
  const decline = (booking: Booking) => run(async () => {
    await api.reject(booking.id)
    await load()
    setNotice('Приглашение отклонено. Ваш запрос по-прежнему виден водителям.')
  })
  const cancel = (booking: Booking) => {
    const text = booking.status === 'confirmed'
      ? 'Отменить подтверждённую поездку? Водитель увидит отмену, место освободится.'
      : 'Отозвать запрос на эту поездку?'
    if (!window.confirm(text)) return
    void run(async () => { await api.cancelBooking(booking.id); await load(); setNotice('Бронь отменена.') })
  }

  async function cancelRequest(request: PassengerRequest) {
    if (!window.confirm('Отменить запрос? Приглашения по нему и поездка, подтверждённая по нему, тоже будут отменены.')) return
    await run(async () => { await api.cancelRequest(request.id); await load(); setNotice('Запрос отменён.') })
  }

  const invitationNote = (booking: Booking) => walkGoal(booking)
    ? 'Водитель высадит вас у своего маршрута — дальше пешком до вашей точки Б (★ на карте).'
    : 'Посадка и высадка — точки вашего запроса.'

  return <>
    <Tabs tab={tab} setTab={setTab} planLabel="Найти поездку" attention={invitations.length} />
    {tab === 'plan' ? <>
      <form className="card" onSubmit={search}>
        <div className="card-heading">Куда едем?</div>
        <PointFields keys={keys} points={points} selected={selected} onSelect={setSelected} onChange={setPoint} />
        <label className="form-field">Когда удобно сесть · время Бишкека<input required type="datetime-local" value={time} onChange={(event) => setTime(event.target.value)} /></label>
        <label className="form-field">Сколько мест нужно<input required type="number" min={1} max={8} value={seats} onChange={(event) => setSeats(Number(event.target.value))} /></label>
        <button className="primary" disabled={busy}>{busy ? 'Подождите…' : 'Найти водителей'}</button>
      </form>

      {found && <section className="card">
        <div className="card-heading">Водители по пути<span className="muted">{found.items.length}</span></div>
        {found.items.length === 0 && <p className="hint">Пока никого. Опубликуйте запрос ниже — водитель сможет пригласить вас, когда поедет в вашу сторону.</p>}
        {found.items.map((match) => {
          const booking = activeOnTrip.get(match.trip.id)
          return <div className="item" key={match.trip.id}>
            <div className="item-heading">
              <strong>{match.trip.origin_name} → {match.trip.destination_name}</strong>
              {booking && <span className={`chip ${booking.status}`}>{bookingStatusText(booking, 'passenger')}</span>}
            </div>
            <span>Выезд водителя: {formatTime(match.trip.departure_at)}</span>
            {match.quality === 'road_checked' && match.pickup_eta_at
              ? <span>Заберёт вас ≈ в {formatClock(match.pickup_eta_at)} · объезд водителя +{minutesText(match.detour_minutes ?? 0)}</span>
              : <span>Предварительно: посадка в {Math.round(match.pickup_distance_m)} м от линии маршрута, дорога не проверена</span>}
            <div className="item-actions">
              <button type="button" className="secondary" onClick={() => showMatch(match)}>На карте</button>
              {!booking && <button type="button" className="secondary accept" disabled={busy} onClick={() => book(match)}>Забронировать {seatsText(seats)}</button>}
            </div>
          </div>
        })}
        {found.items.length > 0 && <p className="hint">Бронь — запрос водителю. Место закрепится, когда он подтвердит.</p>}
      </section>}

      <section className="card">
        <div className="card-heading">Запрос для водителей</div>
        <p className="hint">Не нашли подходящую поездку? Опубликуйте запрос с этими точками и временем: водители по пути увидят его и смогут пригласить вас. Запросов может быть несколько — например, на утро и на вечер.</p>
        <button type="button" className="secondary" disabled={busy} onClick={publishRequest}>Опубликовать запрос</button>
        {activeRequests.length > 0 && <p className="hint">Опубликовано запросов: {activeRequests.length}. <button type="button" className="link-button" onClick={() => setTab('mine')}>Открыть «Мои поездки»</button></p>}
      </section>
    </> : <>
      {invitations.length > 0 && <section className="card attention">
        <div className="card-heading">Вас приглашают</div>
        {invitations.map((booking) => <BookingCard key={booking.id} booking={booking} viewer="passenger" busy={busy} note={invitationNote(booking)} onShow={showBooking} onConfirm={accept} onReject={decline} />)}
      </section>}

      <section className="card">
        <div className="card-heading">Ближайшие поездки<button type="button" className="text-button" onClick={refresh}>Обновить</button></div>
        {upcoming.length === 0 && <p className="hint">Пока пусто. Найдите водителя или опубликуйте запрос — приглашения появятся здесь.</p>}
        {upcoming.map((booking) => <BookingCard key={booking.id} booking={booking} viewer="passenger" busy={busy} onShow={showBooking} onCancel={cancel} />)}
      </section>

      {activeRequests.length > 0 && <section className="card">
        <div className="card-heading">Мои запросы для водителей</div>
        {activeRequests.map((request) => <div className="item" key={request.id}>
          <span>Посадка {formatTime(request.desired_departure_at)} · {seatsText(request.requested_seats)}</span>
          <div className="item-actions">
            <button type="button" className="secondary" onClick={() => showScene({ ...emptyScene, pins: passengerPins(request.id, request.pickup, request.dropoff, '', 'мой запрос') })}>На карте</button>
            <button type="button" className="secondary danger" disabled={busy} onClick={() => cancelRequest(request)}>Отменить запрос</button>
          </div>
        </div>)}
      </section>}

      {history.length > 0 && <details className="card history">
        <summary>История · {history.length}</summary>
        {history.map((booking) => <BookingCard key={booking.id} booking={booking} viewer="passenger" busy={busy} onShow={showBooking} />)}
      </details>}
    </>}
  </>
}
