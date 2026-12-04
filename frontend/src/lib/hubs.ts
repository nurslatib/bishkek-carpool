import type { Hub, HubSlot } from '../types/api'
import { formatClock, passengersText, seatsText } from './format'

/** A short map label: the quoted name («Манас») or the first word (АУЦА, КГТУ). */
export function hubLabel(hub: Pick<Hub, 'short_name'>): string {
  const quoted = hub.short_name.match(/«([^»]+)»/)
  return quoted ? quoted[1] : hub.short_name.split(' ')[0]
}

/** Which demand matters at a ride end: arrivals for point B, departures for point A. */
export const hubSlots = (hub: Hub, end: 'from' | 'to'): HubSlot[] => (end === 'to' ? hub.arrivals : hub.departures)

const total = (slots: HubSlot[], field: 'passengers' | 'free_seats') => slots.reduce((sum, slot) => sum + slot[field], 0)

/** Drivers care about waiting riders, passengers about free seats. */
export function hubCount(hub: Hub, end: 'from' | 'to', viewer: 'driver' | 'passenger'): number {
  return total(hubSlots(hub, end), viewer === 'driver' ? 'passengers' : 'free_seats')
}

export function slotText(slot: HubSlot): string {
  const end = new Date(Date.parse(slot.at) + 30 * 60_000).toISOString()
  const parts = [
    slot.passengers > 0 ? `ждут ${passengersText(slot.passengers)}` : '',
    slot.free_seats > 0 ? `свободно ${seatsText(slot.free_seats)}` : '',
  ].filter(Boolean)
  return `${formatClock(slot.at)}–${formatClock(end)}: ${parts.join(', ')}`
}

export const hubName = (hubs: Hub[], id: string | null) => (id ? hubs.find((hub) => hub.id === id)?.short_name ?? null : null)
