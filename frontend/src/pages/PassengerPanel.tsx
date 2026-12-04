import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { BookingCard } from '../components/BookingCard'
import { emptyScene } from '../components/MapView'
import { PointFields } from '../components/PointFields'
import { RepeatToggle, ScheduleFields, ScheduleItem, workdays, type Repeat } from '../components/ScheduleFields'
import { Tabs } from '../components/Tabs'
import type { PanelProps, PointKey } from '../components/types'
import { usePolling } from '../hooks/usePolling'
import {
  bishkekInputValue, bookingStatusText, clockText, formatClock, formatTime, leaveAt, minutesText, rideTimeText, seatsText,
  toIsoInstant, walks, weekdaysText,
} from '../lib/format'
import { hubName } from '../lib/hubs'
import { bookingPins, passengerPins, tripPins } from '../lib/pins'
import { keepIfEqual } from '../lib/state'
import type {
  Booking, PassengerRequest, Point, RideSchedule, SearchInput, TripMatch, TripSearchResponse, WalkMinutes,
} from '../types/api'

const keys: PointKey[] = ['pickup', 'dropoff']
const recentMs = 3 * 60 * 60_000
const samePlace = (a: Point, b: Point) => Math.abs(a.longitude - b.longitude) + Math.abs(a.latitude - b.latitude) < 0.0002
const walkChoices: { value: WalkMinutes; label: string }[] = [
  { value: 5, label: 'до 5 минут' }, { value: 3, label: 'до 3 минут' }, { value: 0, label: 'не готов идти' },
]
const walkLimitText = (minutes: WalkMinutes) => minutes ? `пешком до ${minutes} мин` : 'без пешего подхода'

export function PassengerPanel({
  api, run, busy, tab, setTab, points, setPoint, hubs, hubIds, setHub, selected, setSelected, showScene, setNotice,
}: PanelProps) {
  const [time, setTime] = useState(() => bishkekInputValue())
  const [seats, setSeats] = useState(1)
  const [walk, setWalk] = useState<WalkMinutes>(5)
  const [results, setResults] = useState<{ signature: string; response: TripSearchResponse } | null>(null)
  const [bookings, setBookings] = useState<Booking[]>([])
  const [requests, setRequests] = useState<PassengerRequest[]>([])
  const [schedules, setSchedules] = useState<RideSchedule[]>([])
  // Regular rides (ADR 0010): one direction on chosen weekdays at a Bishkek time.
  const [regular, setRegular] = useState(false)
  const [repeat, setRepeat] = useState<Repeat>(workdays)
  const [savedSchedule, setSavedSchedule] = useState<RideSchedule | null>(null)

  // A ride to a hub is planned by when to arrive there, any other by when to be picked up (ADR 0008).
  const toHub = hubIds.dropoff !== null
  // Results belong to the points and seats they were searched for.
  const signature = JSON.stringify([points.pickup, points.dropoff, hubIds.pickup, hubIds.dropoff, seats, walk])
  const found = results?.signature === signature ? results.response : null

  const load = useCallback(async () => {
    const [nextBookings, nextRequests, nextSchedules] = await Promise.all([
      api.myBookings(), api.myRequests(), api.rideSchedules(),
    ])
    setBookings(keepIfEqual(nextBookings))
    setRequests(keepIfEqual(nextRequests))
    setSchedules(keepIfEqual(nextSchedules))
    return nextRequests
  }, [api])
  const refresh = useCallback(() => { void run(async () => { await load() }, { quiet: true }) }, [run, load])
  usePolling(refresh, 30_000)
  useEffect(() => { if (tab === 'mine') refresh() }, [tab, refresh])

  const now = Date.now()
  const activeRequests = requests.filter((request) => request.status === 'active')
  // An invitation answers one of the passenger's requests; it may pick them up and drop them off
  // on the driver's route, away from the request's points A and B (ADR 0009).
  const walkEnds = (booking: Booking) => {
    const request = requests.find((item) => item.id === booking.passenger_request_id)
    return {
      from: request && !samePlace(booking.pickup, request.pickup) ? request : null,
      to: request && !samePlace(booking.dropoff, request.dropoff) ? request : null,
    }
  }
  const invitations = bookings.filter((booking) => booking.status === 'pending' && booking.initiated_by === 'driver')
  const upcoming = bookings.filter((booking) =>
    (booking.status === 'confirmed' || (booking.status === 'pending' && booking.initiated_by === 'passenger'))
    && Date.parse(booking.trip.departure_at) > now - recentMs)
  const history = bookings.filter((booking) => !invitations.includes(booking) && !upcoming.includes(booking))
  const activeOnTrip = new Map(bookings
    .filter((booking) => booking.status === 'pending' || booking.status === 'confirmed')
    .map((booking) => [booking.trip_id, booking]))

  const ride = (): SearchInput => ({
    ...(hubIds.pickup ? { pickup_hub_id: hubIds.pickup } : { pickup: points.pickup }),
    ...(hubIds.dropoff
      ? { dropoff_hub_id: hubIds.dropoff, arrive_by: toIsoInstant(time) }
      : { dropoff: points.dropoff, desired_departure_at: toIsoInstant(time) }),
    requested_seats: seats,
    max_walk_minutes: walk,
  })

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (regular) return saveSchedule()
    await run(async () => {
      const response = await api.searchTrips(ride())
      setResults({ signature, response })
      showScene(emptyScene)
      if (!response.items.length) setNotice('Подходящих поездок пока нет. Опубликуйте запрос — водители по пути смогут пригласить вас.')
      else if (response.quality !== 'road_checked') setNotice('Часть совпадений предварительная: дорожный маршрут не проверен.')
    })
  }

  async function book(match: TripMatch) {
    await run(async () => {
      // The pickup the search chose: point A or a stop on the driver's route.
      await api.book({ trip_id: match.trip.id, pickup: match.selected_pickup ?? points.pickup, dropoff: points.dropoff, requested_seats: seats })
      await load()
      setNotice('Запрос отправлен водителю. Ответ появится во вкладке «Мои поездки».')
    })
  }

  async function publishRequest() {
    await run(async () => {
      await api.createRequest(ride())
      await load()
      setNotice('Запрос опубликован. Водители по пути увидят его и смогут пригласить вас — приглашения появятся в «Мои поездки».')
    })
  }

  async function saveSchedule() {
    await run(async () => {
      if (!repeat.weekdays.length) throw new Error('Выберите хотя бы один день недели.')
      const schedule = await api.createRideSchedule({
        ...(hubIds.pickup ? { pickup_hub_id: hubIds.pickup } : { pickup: points.pickup }),
        ...(hubIds.dropoff ? { dropoff_hub_id: hubIds.dropoff } : { dropoff: points.dropoff }),
        weekdays: repeat.weekdays, local_time: repeat.time, ...(repeat.until ? { valid_until: repeat.until } : {}),
        requested_seats: seats, max_walk_minutes: walk,
      })
      // A day whose evening run has passed (e.g. today) gets its request at once (ADR 0010).
      const already = (await load()).find((request) => request.schedule_id === schedule.id && request.status === 'active')
      setSavedSchedule(schedule)
      setNotice(`Регулярная поездка сохранена: ${weekdaysText(schedule.weekdays)} в ${clockText(schedule.local_time)}. ${already
        ? `Запрос (${rideTimeText(already)}) уже опубликован: водители по пути могут пригласить вас. На следующие дни водителя подберём вечером накануне в 20:00`
        : 'Вечером накануне в 20:00 подберём водителя'} — приглашение придёт сюда и в бот.`)
    })
  }

  const setEnd = (key: PointKey, hubId: string | null, point: Point) => {
    const hub = hubId ? hubs.find((item) => item.id === hubId) : undefined
    if (hub) setHub(key, hub)
    else setPoint(key, point)
  }
  /** The way back: the same days, the ends swapped; only the time is left to choose. */
  function addReturn(schedule: RideSchedule) {
    setEnd('pickup', schedule.dropoff_hub_id, schedule.dropoff)
    setEnd('dropoff', schedule.pickup_hub_id, schedule.pickup)
    setRepeat({ weekdays: schedule.weekdays, time: '', until: schedule.valid_until ?? '' })
    setSeats(schedule.requested_seats)
    setWalk(schedule.max_walk_minutes)
    setRegular(true)
    setSavedSchedule(null)
    setNotice('Обратная поездка: точки поменяли местами, дни недели те же. Укажите время и сохраните.')
  }

  const scheduleTitle = (schedule: RideSchedule) => {
    const from = hubName(hubs, schedule.pickup_hub_id)
    const to = hubName(hubs, schedule.dropoff_hub_id)
    return to ? `К ${to}` : from ? `От ${from}` : 'Между вашими точками А и Б'
  }
  const scheduleText = (schedule: RideSchedule) => [
    `${weekdaysText(schedule.weekdays)} · ${schedule.dropoff_hub_id ? 'успеть к' : 'посадка в'} ${clockText(schedule.local_time)}`,
    seatsText(schedule.requested_seats),
    walkLimitText(schedule.max_walk_minutes),
  ].join(' · ')
  const toggleSchedule = (schedule: RideSchedule) => run(async () => {
    const active = schedule.status !== 'active'
    await api.setRideSchedule(schedule.id, active)
    await load()
    setNotice(active ? 'Регулярная поездка снова активна.' : 'Регулярная поездка на паузе: новые запросы не публикуются. Уже опубликованные — в «Мои запросы».')
  })
  const deleteSchedule = (schedule: RideSchedule) => {
    if (!window.confirm('Удалить регулярную поездку? Уже опубликованные по ней запросы останутся — отмените их отдельно, если нужно.')) return
    void run(async () => { await api.deleteRideSchedule(schedule.id); await load(); setNotice('Регулярная поездка удалена.') })
  }

  function showMatch(match: TripMatch) {
    const stop = match.selected_pickup && walks(match.pickup_walking_minutes)
      ? [{ id: `stop-${match.trip.id}`, kind: 'stop' as const, point: match.selected_pickup, label: 'П', title: `Посадка на маршруте водителя — ${minutesText(match.pickup_walking_minutes)} пешком от точки А` }]
      : []
    showScene({ pins: [...tripPins(match.trip), ...stop], base: match.driver_route, shared: match.shared_route, corridors: null })
    setNotice(match.quality === 'road_checked' ? '' : 'Совпадение предварительное: дорожный маршрут не показан.')
  }

  const showBooking = (booking: Booking) => {
    const { from, to } = walkEnds(booking)
    const walkFrom = from
      ? [{ id: `start-${from.id}`, kind: 'origin' as const, point: from.pickup, label: '☆', title: 'Ваша точка А — отсюда пешком до посадки' }]
      : []
    const walkTo = to
      ? [{ id: `goal-${to.id}`, kind: 'destination' as const, point: to.dropoff, label: '★', title: 'Ваша точка Б — дальше пешком' }]
      : []
    showScene({ ...emptyScene, pins: [...bookingPins(booking), ...walkFrom, ...walkTo] })
  }

  const accept = (booking: Booking) => run(async () => {
    await api.confirm(booking.id)
    await load()
    setNotice(`Вы едете с водителем ${booking.trip.driver_name}: ${booking.trip.vehicle_make_model}, ${booking.trip.vehicle_color.toLowerCase()}. Выезд ${formatTime(booking.trip.departure_at)}${booking.trip.arrive_by ? `, прибытие к ${formatClock(booking.trip.arrive_by)}` : ''}.`)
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

  const requestText = (request: PassengerRequest) => {
    const to = hubName(hubs, request.dropoff_hub_id)
    const from = hubName(hubs, request.pickup_hub_id)
    const hub = to ? `к ${to}` : from ? `от ${from}` : ''
    return [hub, rideTimeText(request), walkLimitText(request.max_walk_minutes), request.schedule_id ? 'по расписанию' : '']
      .filter(Boolean).join(' · ')
  }

  const invitationNote = (booking: Booking) => {
    const { from, to } = walkEnds(booking)
    if (from && to) return 'Водитель заберёт и высадит вас на своём маршруте: пешком от вашей точки А (☆) до посадки и от высадки до точки Б (★).'
    if (from) return 'Водитель заберёт вас на своём маршруте — дойдите пешком от вашей точки А (☆ на карте) до точки посадки.'
    if (to) return 'Водитель высадит вас у своего маршрута — дальше пешком до вашей точки Б (★ на карте).'
    return 'Посадка и высадка — точки вашего запроса.'
  }

  return <>
    <Tabs tab={tab} setTab={setTab} planLabel="Найти поездку" attention={invitations.length} />
    {tab === 'plan' ? <>
      {savedSchedule && <section className="card attention">
        <div className="card-heading">Регулярная поездка сохранена</div>
        <p className="hint">{scheduleTitle(savedSchedule)} · {weekdaysText(savedSchedule.weekdays)} в {clockText(savedSchedule.local_time)}. Ездите и обратно? Добавьте обратную поездку — точки поменяем местами, дни оставим те же.</p>
        <div className="item-actions">
          <button type="button" className="secondary accept" onClick={() => addReturn(savedSchedule)}>Добавить обратную</button>
          <button type="button" className="secondary" onClick={() => setSavedSchedule(null)}>Не нужно</button>
        </div>
      </section>}

      <form className="card" onSubmit={search}>
        <div className="card-heading">Куда едем?</div>
        <RepeatToggle regular={regular} onChange={setRegular} />
        <PointFields keys={keys} points={points} selected={selected} onSelect={setSelected} onChange={setPoint} hubs={hubs} hubIds={hubIds} onHub={setHub} />
        {regular
          ? <ScheduleFields value={repeat} onChange={setRepeat} timeLabel={`${toHub ? 'Успеть к' : 'Посадка в'} · Бишкек`} />
          : <label className="form-field">{toHub ? 'К какому времени приехать' : 'Когда удобно сесть'} · время Бишкека<input required type="datetime-local" value={time} onChange={(event) => setTime(event.target.value)} /></label>}
        <label className="form-field">Сколько мест нужно<input required type="number" min={1} max={8} value={seats} onChange={(event) => setSeats(Number(event.target.value))} /></label>
        <label className="form-field">Готов дойти пешком до посадки и от высадки<select value={walk} onChange={(event) => setWalk(Number(event.target.value) as WalkMinutes)}>
          {walkChoices.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
        </select></label>
        <p className="hint">{walk === 0
          ? 'Подходящих поездок может быть меньше: водителю придётся заезжать прямо к вам.'
          : 'Водитель может забрать вас на своём маршруте неподалёку — ему не нужен крюк, и поездок найдётся больше.'}</p>
        {regular && <p className="hint">Одно направление. В каждый выбранный день опубликуем запрос, а вечером накануне в 20:00 подберём водителя по пути. Приглашение нужно принять до 23:00, иначе место отдадут другим. Обратную добавите сразу после сохранения.</p>}
        <button className="primary" disabled={busy}>{busy ? 'Подождите…' : regular ? 'Сохранить регулярную поездку' : 'Найти водителей'}</button>
      </form>

      {!regular && found && <section className="card">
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
            {match.trip.arrive_by && <span>Будет у {match.trip.destination_name} к {formatClock(match.trip.arrive_by)}{match.arrival_difference_minutes ? ` — на ${minutesText(match.arrival_difference_minutes)} раньше вашего срока` : ''}</span>}
            {match.quality === 'road_checked' && match.pickup_eta_at
              ? <>
                <span className="walk-line">{walks(match.pickup_walking_minutes)
                  ? `Пешком до посадки ${minutesText(match.pickup_walking_minutes)} — выйдите в ${leaveAt(match.pickup_eta_at, match.pickup_walking_minutes)}`
                  : 'Пешком до посадки 0 мин — водитель заберёт из вашей точки А'}</span>
                <span>Заберёт вас ≈ в {formatClock(match.pickup_eta_at)}{walks(match.pickup_walking_minutes) ? ' на своём маршруте (П на карте)' : ''} · объезд водителя +{minutesText(match.detour_minutes ?? 0)}</span>
              </>
              : <span>Предварительно: посадка в {Math.round(match.pickup_distance_m)} м от линии маршрута, дорога не проверена</span>}
            <div className="item-actions">
              <button type="button" className="secondary" onClick={() => showMatch(match)}>На карте</button>
              {!booking && <button type="button" className="secondary accept" disabled={busy} onClick={() => book(match)}>Забронировать {seatsText(seats)}</button>}
            </div>
          </div>
        })}
        {found.items.length > 0 && <p className="hint">Бронь — запрос водителю. Место закрепится, когда он подтвердит.</p>}
      </section>}

      {!regular && <section className="card">
        <div className="card-heading">Запрос для водителей</div>
        <p className="hint">Не нашли подходящую поездку? Опубликуйте запрос с этими точками и временем: водители по пути увидят его и смогут пригласить вас. Запросов может быть несколько — например, на утро и на вечер.</p>
        <button type="button" className="secondary" disabled={busy} onClick={publishRequest}>Опубликовать запрос</button>
        {activeRequests.length > 0 && <p className="hint">Опубликовано запросов: {activeRequests.length}. <button type="button" className="link-button" onClick={() => setTab('mine')}>Открыть «Мои поездки»</button></p>}
      </section>}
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
          <span>{requestText(request)} · {seatsText(request.requested_seats)}</span>
          <div className="item-actions">
            <button type="button" className="secondary" onClick={() => showScene({ ...emptyScene, pins: passengerPins(request.id, request.pickup, request.dropoff, '', 'мой запрос') })}>На карте</button>
            <button type="button" className="secondary danger" disabled={busy} onClick={() => cancelRequest(request)}>Отменить запрос</button>
          </div>
        </div>)}
      </section>}

      {schedules.length > 0 && <section className="card">
        <div className="card-heading">Регулярные поездки<span className="muted">{schedules.length}</span></div>
        {schedules.map((schedule) => <ScheduleItem key={schedule.id} title={scheduleTitle(schedule)} details={scheduleText(schedule)}
          schedule={schedule} busy={busy}
          onShow={() => showScene({ ...emptyScene, pins: passengerPins(schedule.id, schedule.pickup, schedule.dropoff, '', 'регулярная поездка') })}
          onToggle={() => toggleSchedule(schedule)} onDelete={() => deleteSchedule(schedule)} />)}
      </section>}

      {history.length > 0 && <details className="card history">
        <summary>История · {history.length}</summary>
        {history.map((booking) => <BookingCard key={booking.id} booking={booking} viewer="passenger" busy={busy} onShow={showBooking} />)}
      </details>}
    </>}
  </>
}
