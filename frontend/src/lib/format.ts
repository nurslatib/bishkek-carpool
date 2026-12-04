import type { Booking, BookingStatus, GroupReason, Route, Weekday } from '../types/api'

// Kyrgyzstan has been on UTC+6 without daylight saving since 2005.
const zone = 'Asia/Bishkek'
const offset = '+06:00'

/** A `datetime-local` value in Bishkek time, `minutesAhead` from now. */
export function bishkekInputValue(minutesAhead = 90): string {
  return new Intl.DateTimeFormat('sv-SE', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(new Date(Date.now() + minutesAhead * 60_000)).replace(' ', 'T')
}

/** The ride's time as the person thinks of it: pickup time, or "к 8:50" for a deadline at a hub. */
export function rideTimeText(ride: { desired_departure_at: string | null; arrive_by: string | null }): string {
  if (ride.arrive_by) return `успеть к ${formatTime(ride.arrive_by)}`
  return ride.desired_departure_at ? `посадка ${formatTime(ride.desired_departure_at)}` : ''
}

/** `datetime-local` value (Bishkek wall clock) → ISO instant for the API. */
export function toIsoInstant(value: string): string {
  const date = new Date(`${value}:00${offset}`)
  if (Number.isNaN(date.getTime())) throw new Error('Укажите корректные дату и время.')
  return date.toISOString()
}

export function formatTime(value: string): string {
  return new Intl.DateTimeFormat('ru-RU', {
    timeZone: zone, weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  }).format(new Date(value))
}

export function formatClock(value: string): string {
  return new Intl.DateTimeFormat('ru-RU', { timeZone: zone, hour: '2-digit', minute: '2-digit' }).format(new Date(value))
}

export function plural(count: number, one: string, few: string, many: string): string {
  const tens = Math.abs(count) % 100
  const units = tens % 10
  if (tens > 10 && tens < 20) return many
  if (units === 1) return one
  if (units >= 2 && units <= 4) return few
  return many
}

export const seatsText = (count: number) => `${count} ${plural(count, 'место', 'места', 'мест')}`
export const passengersText = (count: number) => `${count} ${plural(count, 'пассажир', 'пассажира', 'пассажиров')}`
export const minutesText = (minutes: number) => {
  const rounded = Math.max(0, Math.round(minutes))
  return `${rounded} мин`
}
/** A walk worth mentioning: shorter ones are the same place for the passenger. */
export const walks = (minutes: number | null | undefined): minutes is number => minutes != null && minutes >= 0.5
/** When to leave point A on foot to be at the pickup stop by the car's arrival. */
export const leaveAt = (pickupEta: string, walkingMinutes: number) =>
  formatClock(new Date(Date.parse(pickupEta) - Math.ceil(walkingMinutes) * 60_000).toISOString())
export const kmText = (meters: number) => `${(meters / 1000).toFixed(1).replace('.', ',')} км`
export const routeText = (route: Route) => `${kmText(route.distance_m)} · ${minutesText(route.duration_seconds / 60)}`

export function bookingStatusText(booking: Pick<Booking, 'status' | 'initiated_by'>, viewer: 'driver' | 'passenger'): string {
  if (booking.status === 'pending') {
    if (viewer === 'driver') return booking.initiated_by === 'driver' ? 'Ждём ответа' : 'Просит место'
    return booking.initiated_by === 'passenger' ? 'Ждём водителя' : 'Приглашение'
  }
  const labels: Record<BookingStatus, string> = {
    pending: '', confirmed: 'Подтверждено', rejected: 'Отклонено', cancelled: 'Отменено', expired: 'Истекло',
  }
  return labels[booking.status]
}

export const groupReasonText: Record<GroupReason, string> = {
  router_unavailable: 'дорожный маршрутизатор недоступен',
  walking_router_unavailable: 'пешеходный маршрутизатор недоступен',
  no_route: 'по дорогам нет маршрута',
  confirmed_route_infeasible: 'уже подтверждённые пассажиры больше не укладываются в объезд — проверьте поездку',
}

const rejectedLabels: Record<string, string> = {
  constraints_or_no_route: 'не укладываются в объезд, время или места',
  search_budget: 'не успели проверить (лимит расчётов)',
  already_assigned: 'уже подобраны в другой план',
  fixed_infeasible: 'подтверждённые пассажиры не помещаются',
}
export const rejectedText = (reason: string) => rejectedLabels[reason] || reason

export const weekdayNames = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'] as const
/** "по будням", "каждый день" or "пн, ср, пт". */
export function weekdaysText(days: Weekday[]): string {
  const key = [...days].sort().join('')
  if (key === '1234567') return 'каждый день'
  if (key === '12345') return 'по будням'
  if (key === '67') return 'по выходным'
  return days.map((day) => weekdayNames[day - 1].toLowerCase()).join(', ')
}
/** A schedule's "08:30:00" as "08:30". */
export const clockText = (localTime: string) => localTime.slice(0, 5)
