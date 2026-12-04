import { bookingStatusText, formatClock, formatTime, minutesText, seatsText } from '../lib/format'
import { openTelegramChat } from '../telegram/webApp'
import type { Booking } from '../types/api'
import type { Role } from './types'

type Props = {
  booking: Booking
  viewer: Role
  busy: boolean
  note?: string
  onShow: (booking: Booking) => void
  onConfirm?: (booking: Booking) => void
  onReject?: (booking: Booking) => void
  onCancel?: (booking: Booking) => void
}

export function BookingCard({ booking, viewer, busy, note, onShow, onConfirm, onReject, onCancel }: Props) {
  const active = booking.status === 'pending' || booking.status === 'confirmed'
  // Whoever did not create a pending booking decides on it; its creator may withdraw it.
  const deciding = booking.status === 'pending' && booking.initiated_by !== viewer
  const { trip } = booking
  // The backend reveals usernames only for confirmed bookings.
  const contact = viewer === 'driver' ? booking.passenger_telegram_username : trip.driver_telegram_username
  const cancelLabel = booking.status === 'pending'
    ? viewer === 'driver' ? 'Отозвать приглашение' : 'Отозвать запрос'
    : viewer === 'driver' ? 'Отменить бронь пассажира' : 'Отменить бронь'

  return <div className={`item booking ${booking.status}`}>
    <div className="item-heading">
      <strong>{viewer === 'driver' ? booking.passenger_name : `${trip.origin_name} → ${trip.destination_name}`}</strong>
      <span className={`chip ${booking.status}${deciding ? ' action' : ''}`}>{bookingStatusText(booking, viewer)}</span>
    </div>
    {viewer === 'passenger' && <>
      <span>Выезд водителя: {formatTime(trip.departure_at)}{trip.arrive_by ? ` · прибытие к ${formatClock(trip.arrive_by)}` : ''}</span>
      <span>Водитель: {trip.driver_name} · {trip.vehicle_make_model}, {trip.vehicle_color.toLowerCase()}</span>
    </>}
    <span>{seatsText(booking.requested_seats)}{booking.route_quality === 'road_checked' && booking.detour_minutes != null
      ? ` · объезд водителя +${minutesText(booking.detour_minutes)}` : ' · дорога не проверена'}</span>
    {trip.status !== 'active' && <span className="warning-text">Поездка отменена водителем</span>}
    {booking.status === 'pending' && booking.expires_at && <span className="walk-line">{viewer === 'passenger'
      ? `Ответьте до ${formatClock(booking.expires_at)} — потом приглашение истечёт и место отдадут другим`
      : `Ждём ответа до ${formatClock(booking.expires_at)}; без ответа место освободится`}</span>}
    {note && <span>{note}</span>}
    <div className="item-actions">
      <button type="button" className="secondary" onClick={() => onShow(booking)}>На карте</button>
      {contact && <button type="button" className="secondary" onClick={() => openTelegramChat(contact)}>Написать в Telegram</button>}
      {deciding && onConfirm && <button type="button" className="secondary accept" disabled={busy} onClick={() => onConfirm(booking)}>{viewer === 'driver' ? 'Подтвердить' : 'Принять'}</button>}
      {deciding && onReject && <button type="button" className="secondary" disabled={busy} onClick={() => onReject(booking)}>Отклонить</button>}
      {active && !deciding && onCancel && <button type="button" className="secondary danger" disabled={busy} onClick={() => onCancel(booking)}>{cancelLabel}</button>}
    </div>
  </div>
}

