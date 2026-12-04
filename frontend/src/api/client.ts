// HTTP client: one place that knows the base URL, the token and how to turn
// backend errors into messages a user can act on.

const apiUrl = (import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1').replace(/\/$/, '')

export class ApiError extends Error {
  readonly status: number
  // A request with a token was refused: the session is over, not the action.
  readonly sessionExpired: boolean

  constructor(message: string, status: number, sessionExpired = false) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.sessionExpired = sessionExpired
  }
}

type Options = { token?: string; method?: 'GET' | 'POST' | 'PUT' | 'DELETE'; body?: object }

export async function request<T>(path: string, { token, method = 'GET', body }: Options = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${apiUrl}${path}`, {
      method,
      headers: {
        ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    })
  } catch {
    throw new ApiError('Нет связи с сервером. Проверьте подключение и повторите.', 0)
  }
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const expired = response.status === 401 && Boolean(token)
    throw new ApiError(expired ? 'Сессия истекла — войдите снова.' : describeError(response.status, payload?.detail), response.status, expired)
  }
  return payload as T
}

// Backend messages are English and stable; anything unknown falls back to the status.
const messages: Record<string, string> = {
  'Invalid email or password': 'Неверный email или пароль.',
  'Email is already registered': 'Этот email уже зарегистрирован — войдите.',
  'Booking not found': 'Бронь не найдена или уже недоступна.',
  'Passenger request not found': 'Запрос пассажира не найден.',
  'Trip not found': 'Поездка не найдена.',
  'Vehicle not found': 'Автомобиль не найден.',
  'Active trip offers more seats': 'В активной поездке на этом автомобиле предложено больше мест.',
  'Booking is not active': 'Бронь уже не активна.',
  'Booking is not pending': 'Решение по брони уже принято.',
  'Not enough free seats on the trip': 'В поездке не осталось столько свободных мест.',
  'Not enough seats': 'Свободных мест уже не хватает.',
  'Passenger already has an active booking on this trip': 'У пассажира уже есть активная бронь или приглашение на эту поездку.',
  'Passenger request is already matched': 'Этот пассажир уже едет с другим водителем.',
  'Passenger request is not active': 'Запрос пассажира уже отменён.',
  'Seats or the passenger request were just taken; retry': 'Места или пассажира только что заняли. Обновите данные и повторите.',
  'Confirmed passengers of the trip changed meanwhile; retry': 'Состав пассажиров только что изменился. Повторите действие.',
  'Trip is not active': 'Поездка уже не активна.',
  'Trip is not available': 'Поездка отменена или уже началась.',
  'You already have an active request': 'У вас уже есть активная бронь на эту поездку.',
  'Invalid Telegram init data': 'Telegram не подтвердил вход. Закройте приложение и откройте его снова из чата с ботом.',
  'Telegram login is not configured': 'Вход через Telegram на сервере не настроен.',
  'Cannot book your own trip': 'Нельзя забронировать собственную поездку.',
  'Cannot invite yourself': 'Нельзя пригласить самого себя.',
  'Departure must be in the future': 'Время отправления должно быть в будущем.',
  'Desired departure must be in the future': 'Желаемое время посадки должно быть в будущем.',
  'Desired time must be in the future': 'Желаемое время посадки должно быть в будущем.',
  'Pickup and dropoff do not match the trip': 'Посадка и высадка не подходят к маршруту этой поездки.',
  'Pickup and dropoff must differ': 'Посадка и высадка должны различаться.',
  'Origin and destination must differ': 'Старт и финиш должны различаться.',
  'Origin/destination and pickup/dropoff must differ': 'Точки А и Б должны различаться.',
  'Too many offered seats': 'Мест больше, чем пассажирских мест в автомобиле.',
  'Too many requested seats': 'Мест больше, чем предлагает водитель.',
  'Road router is unavailable; try again later': 'Сервис дорожных маршрутов недоступен. Повторите позже.',
  'Road route is unavailable or exceeds trip detour limit': 'Дорожный маршрут недоступен или объезд больше, чем готов сделать водитель.',
  "Passenger does not fit the trip's detour, pickup time window or seats": 'Пассажир не укладывается в объезд, окно посадки или свободные места.',
  "Route with all confirmed passengers exceeds the trip's detour, pickup time window or seats":
    'Вместе с уже подтверждёнными пассажирами маршрут превышает объезд, окно посадки или места.',
  "Dropoff is too far to walk to the passenger's destination": 'От точки высадки слишком далеко идти до цели пассажира.',
  "Walking router is required for a dropoff away from the passenger's destination":
    'Пешеходный маршрутизатор недоступен: высадку в стороне от цели проверить нельзя.',
  "Pickup is too far to walk from the passenger's start": 'До точки посадки пассажиру идти дольше, чем он готов.',
  "Walking router is required for a pickup away from the passenger's start":
    'Пешеходный маршрутизатор недоступен: посадку в стороне от точки пассажира проверить нельзя.',
  'A stop at a hub cannot be moved': 'Посадку и высадку у вуза нельзя перенести: это общая точка для всех.',
  'Name must contain at least two characters': 'Имя — не короче 2 символов.',
  'Point name must contain at least two characters': 'Название точки — не короче 2 символов.',
  'Value must contain at least two characters': 'Значение — не короче 2 символов.',
  'Hub not found': 'Этот вуз больше не участвует в подборе. Обновите страницу и выберите точку заново.',
  'Each end needs either a point or a hub': 'Для каждой точки укажите место на карте или вуз.',
  'Point name is required without a hub': 'Укажите название точки, если это не вуз.',
  'Trips to a hub need arrive_by, other trips need departure_at': 'Для поездки к вузу укажите время прибытия, для остальных — время отправления.',
  'Rides to a hub need arrive_by, other rides need desired_departure_at': 'Для поездки к вузу укажите, к какому времени приехать, для остальных — время посадки.',
  'Arrival time must be in the future': 'Время прибытия должно быть в будущем.',
  'Arrival is too soon for this route': 'К этому времени уже не успеть: с учётом дороги и объезда выезжать нужно было раньше.',
  'No road route between origin and destination': 'По дорогам между стартом и финишем нет маршрута.',
  "Trip does not arrive at the passenger's hub in time": 'Поездка не успевает к вузу пассажира к нужному времени.',
  'Schedule not found': 'Расписание не найдено — возможно, его уже удалили.',
  'Schedule end date must not be in the past': 'Дата окончания расписания уже прошла.',
  'Schedule time is local to Asia/Bishkek and has no offset': 'Время расписания указывается по Бишкеку, без часового пояса.',
  'Invitation has expired': 'Срок приглашения истёк, место отдано другим. Ваш запрос по-прежнему виден водителям.',
}

const fields: Record<string, string> = {
  name: 'Имя', email: 'Email', password: 'Пароль', make_model: 'Марка и модель', color: 'Цвет',
  passenger_seats: 'Пассажирских мест', origin_name: 'Откуда', destination_name: 'Куда',
  offered_seats: 'Свободных мест', requested_seats: 'Нужно мест', max_detour_minutes: 'Максимальный объезд',
  departure_at: 'Время отправления', desired_departure_at: 'Желаемое время', arrive_by: 'Время прибытия', longitude: 'Долгота', latitude: 'Широта',
  max_walk_minutes: 'Готов дойти пешком', weekdays: 'Дни недели', local_time: 'Время', valid_until: 'Действует до',
}

type ValidationIssue = { type?: string; loc?: (string | number)[]; msg?: string; ctx?: Record<string, unknown> }

function describeIssue(issue: ValidationIssue): string {
  const raw = (issue.msg || '').replace(/^Value error, /, '')
  if (messages[raw]) return messages[raw]
  const field = [...(issue.loc || [])].reverse().find((part): part is string => typeof part === 'string' && part in fields)
  const ctx = issue.ctx || {}
  const rule = {
    missing: 'обязательное поле',
    string_too_short: `не короче ${ctx.min_length} симв.`,
    string_too_long: `не длиннее ${ctx.max_length} симв.`,
    greater_than_equal: `не меньше ${ctx.ge}`,
    less_than_equal: `не больше ${ctx.le}`,
    literal_error: `допустимо ${String(ctx.expected).replace(' or ', ' или ')}`,
    too_short: 'выберите хотя бы одно значение',
  }[issue.type || ''] || 'некорректное значение'
  return field ? `${fields[field]}: ${rule}.` : `Проверьте данные: ${rule}.`
}

export function describeError(status: number, detail: unknown): string {
  if (typeof detail === 'string' && messages[detail]) return messages[detail]
  if (Array.isArray(detail) && detail.length) return [...new Set(detail.map(describeIssue))].join(' ')
  if (status === 401) return 'Нужно войти заново.'
  if (status === 404) return 'Не найдено или нет доступа.'
  if (status === 409) return 'Данные изменились. Обновите и повторите.'
  if (status === 422) return 'Проверьте введённые данные.'
  if (status === 503) return 'Сервис временно недоступен. Повторите позже.'
  return `Ошибка сервера (${status}). Повторите позже.`
}
