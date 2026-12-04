// Shapes of the backend API (/api/v1). OpenAPI at /docs stays the source of truth.

export type Point = { longitude: number; latitude: number }
export type RouteQuality = 'preliminary' | 'road_checked'

export type Route = {
  distance_m: number
  duration_seconds: number
  geometry: { type: 'LineString'; coordinates: [number, number][] }
}
export type Corridor = { type: 'Polygon'; coordinates: [number, number][][] }

export type User = { id: string; name: string; email: string | null; created_at: string }
export type TokenResponse = { access_token: string; token_type: string; expires_in: number }

export type Vehicle = { id: string; owner_id: string; make_model: string; color: string; passenger_seats: number }
export type VehicleInput = Pick<Vehicle, 'make_model' | 'color' | 'passenger_seats'>

export type TripStatus = 'active' | 'cancelled' | 'completed'
export type Trip = {
  id: string
  driver_id: string
  vehicle_id: string
  origin: Point
  destination: Point
  origin_name: string
  destination_name: string
  /** For a trip to a hub it is derived from `arrive_by` (ADR 0008). */
  departure_at: string
  origin_hub_id: string | null
  destination_hub_id: string | null
  /** Set exactly for trips to a hub: the driver is there by then at the latest. */
  arrive_by: string | null
  offered_seats: number
  max_detour_minutes: number
  /** The evening run may invite matching passengers on the driver's behalf (ADR 0010). */
  auto_invite: boolean
  /** Set for a trip created from the driver's regular schedule. */
  schedule_id: string | null
  status: TripStatus
  created_at: string
}
/** Each end is a point (with a name) or a hub; a trip to a hub gives `arrive_by`, any other `departure_at`. */
export type TripInput = {
  vehicle_id: string
  origin?: Point
  origin_hub_id?: string
  destination?: Point
  destination_hub_id?: string
  origin_name?: string
  destination_name?: string
  departure_at?: string
  arrive_by?: string
  offered_seats: number
  max_detour_minutes: number
  auto_invite?: boolean
}

/** Each end is a point or a hub; a ride to a hub gives `arrive_by`, any other `desired_departure_at`. */
export type SearchInput = {
  pickup?: Point
  pickup_hub_id?: string
  dropoff?: Point
  dropoff_hub_id?: string
  desired_departure_at?: string
  arrive_by?: string
  requested_seats: number
  /** How long the passenger walks at most to a pickup on, or from a dropoff on, the driver's route. */
  max_walk_minutes: WalkMinutes
}
/** 0 — the car comes to the passenger's own points (ADR 0009). */
export type WalkMinutes = 0 | 3 | 5
export type TripMatch = {
  trip: Trip
  pickup_distance_m: number
  dropoff_distance_m: number
  /** Rides with a pickup time. */
  departure_difference_minutes: number | null
  /** Rides to a hub: how much earlier than the deadline the trip arrives. */
  arrival_difference_minutes: number | null
  quality: RouteQuality
  routing_checked: boolean
  detour_minutes: number | null
  detour_distance_m: number | null
  pickup_eta_at: string | null
  pickup_time_difference_minutes: number | null
  driver_route: Route | null
  shared_route: Route | null
  /** Road-checked only: where the driver picks the passenger up; away from point A it is a virtual stop. */
  selected_pickup: Point | null
  pickup_walking_minutes: number | null
}
export type TripSearchResponse = {
  quality: RouteQuality | 'mixed'
  routing_checked: boolean
  items: TripMatch[]
  limit: number
  offset: number
}

export type PassengerRequestStatus = 'active' | 'cancelled'
export type PassengerRequest = {
  id: string
  passenger_id: string
  pickup: Point
  dropoff: Point
  pickup_hub_id: string | null
  dropoff_hub_id: string | null
  /** Exactly one of the two times is set: a deadline for rides to a hub. */
  desired_departure_at: string | null
  arrive_by: string | null
  requested_seats: number
  max_walk_minutes: WalkMinutes
  status: PassengerRequestStatus
  /** Set for a request created from the passenger's regular schedule. */
  schedule_id: string | null
  created_at: string
}

/** `expired`: an evening invitation nobody accepted in time (ADR 0010). */
export type BookingStatus = 'pending' | 'confirmed' | 'rejected' | 'cancelled' | 'expired'
export type BookingInitiator = 'passenger' | 'driver'
export type BookingRef = { id: string; status: BookingStatus; initiated_by: BookingInitiator }
export type Booking = {
  id: string
  trip_id: string
  passenger_id: string
  passenger_request_id: string | null
  initiated_by: BookingInitiator
  pickup: Point
  dropoff: Point
  requested_seats: number
  status: BookingStatus
  route_quality: RouteQuality
  detour_minutes: number | null
  detour_distance_m: number | null
  routing_checked_at: string | null
  /** Evening invitations only: accept by then, or the invitation expires and frees the seat. */
  expires_at: string | null
  created_at: string
  updated_at: string
  trip: {
    origin_name: string
    destination_name: string
    departure_at: string
    arrive_by: string | null
    status: TripStatus
    driver_name: string
    vehicle_make_model: string
    vehicle_color: string
    /** Only once the booking is confirmed. */
    driver_telegram_username: string | null
  }
  passenger_name: string
  /** Only once the booking is confirmed. */
  passenger_telegram_username: string | null
}
export type BookingInput = { trip_id: string; pickup: Point; dropoff: Point; requested_seats: number }
export type InvitationInput = { passenger_request_id: string; pickup?: Point | null; dropoff?: Point | null }

export type PassengerMatch = {
  request: PassengerRequest
  pickup_distance_m: number
  dropoff_distance_m: number
  quality: RouteQuality
  detour_minutes: number | null
  detour_distance_m: number | null
  pickup_eta_at: string | null
  pickup_time_difference_minutes: number | null
  driver_route: Route | null
  shared_route: Route | null
  /** Planned stops; away from the passenger's own points they walk to the pickup and from the dropoff. */
  selected_pickup: Point | null
  pickup_walking_minutes: number | null
  selected_dropoff: Point | null
  /** The walk from the dropoff to the passenger's point B. */
  walking_minutes: number | null
  corridor_m: number | null
  booking: BookingRef | null
}
export type GroupReason = 'router_unavailable' | 'walking_router_unavailable' | 'no_route' | 'confirmed_route_infeasible'
export type PassengerMatchResponse = {
  quality: RouteQuality | 'mixed'
  items: PassengerMatch[]
  limit: number
  offset: number
  reason: GroupReason | null
  confirmed_count: number
  baseline_route: Route | null
  final_route: Route | null
  corridor_500: Corridor | null
  corridor_1000: Corridor | null
  assigned_count: number
  rejected: Record<string, number>
  max_extra_distance_m: number | null
}

export type SimpleRouteResponse = { quality: RouteQuality; reason: 'router_unavailable' | 'no_route' | null; route: Route | null }

export type HubKind = 'university' | 'business_center'
/** Open demand in a half-hour slot starting at `at`: unmatched riders' seats and free seats of trips. */
export type HubSlot = { at: string; passengers: number; free_seats: number }
export type Hub = {
  id: string
  code: string
  name: string
  short_name: string
  kind: HubKind
  location: Point
  /** Rides to the hub by their deadline, the next 24 hours. */
  arrivals: HubSlot[]
  /** Rides from the hub by their pickup or departure time, the next 24 hours. */
  departures: HubSlot[]
}

/** ISO weekday: 1 = Monday … 7 = Sunday. */
export type Weekday = 1 | 2 | 3 | 4 | 5 | 6 | 7
export type ScheduleStatus = 'active' | 'paused'
/**
 * A regular ride in one direction (ADR 0010). `local_time` ("08:30:00") is Bishkek time:
 * the departure or pickup, or the arrival deadline when the ride ends at a hub.
 */
type Recurrence = {
  weekdays: Weekday[]
  local_time: string
  valid_until: string | null
}
type ScheduleState = Recurrence & {
  id: string
  status: ScheduleStatus
  created_at: string
  /** The next ride of an active schedule. */
  next_at: string | null
}
export type TripSchedule = ScheduleState & {
  driver_id: string
  vehicle_id: string
  origin: Point
  destination: Point
  origin_name: string
  destination_name: string
  origin_hub_id: string | null
  destination_hub_id: string | null
  offered_seats: number
  max_detour_minutes: number
  auto_invite: boolean
}
export type RideSchedule = ScheduleState & {
  passenger_id: string
  pickup: Point
  dropoff: Point
  pickup_hub_id: string | null
  dropoff_hub_id: string | null
  requested_seats: number
  max_walk_minutes: WalkMinutes
}
export type TripScheduleInput = Omit<TripInput, 'departure_at' | 'arrive_by'> & Partial<Recurrence> & Pick<Recurrence, 'weekdays' | 'local_time'>
export type RideScheduleInput = Omit<SearchInput, 'desired_departure_at' | 'arrive_by'> & Partial<Recurrence> & Pick<Recurrence, 'weekdays' | 'local_time'>
