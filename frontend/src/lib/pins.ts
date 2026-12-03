import type { MapPin } from '../components/MapView'
import type { Booking, Point, Trip } from '../types/api'

/** A passenger's pickup and dropoff as map pins. */
export function passengerPins(id: string, pickup: Point, dropoff: Point, label: string, who: string): MapPin[] {
  return [
    { id: `pickup-${id}`, kind: 'pickup', point: pickup, label: label || 'А', title: `Посадка${who ? `: ${who}` : ''}` },
    { id: `dropoff-${id}`, kind: 'dropoff', point: dropoff, label: label || 'Б', title: `Высадка${who ? `: ${who}` : ''}` },
  ]
}

export const bookingPins = (booking: Booking, label = '') =>
  passengerPins(booking.id, booking.pickup, booking.dropoff, label, booking.passenger_name)

/** Start and finish of a driver's trip. */
export function tripPins(trip: Pick<Trip, 'id' | 'origin' | 'destination' | 'origin_name' | 'destination_name'>): MapPin[] {
  return [
    { id: `origin-${trip.id}`, kind: 'origin', point: trip.origin, label: 'А', title: `Старт водителя: ${trip.origin_name}` },
    { id: `destination-${trip.id}`, kind: 'destination', point: trip.destination, label: 'Б', title: `Финиш водителя: ${trip.destination_name}` },
  ]
}
