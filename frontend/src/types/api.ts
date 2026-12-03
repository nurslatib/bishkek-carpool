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
  departure_at: string
  offered_seats: number
  max_detour_minutes: number
  status: TripStatus
  created_at: string
}
export type TripInput = {
  vehicle_id: string
  origin: Point
  destination: Point
  origin_name: string
  destination_name: string
  departure_at: string
  offered_seats: number
  max_detour_minutes: number
}

export type SearchInput = { pickup: Point; dropoff: Point; desired_departure_at: string; requested_seats: number }
export type TripMatch = {
  trip: Trip
  pickup_distance_m: number
  dropoff_distance_m: number
  departure_difference_minutes: number
  quality: RouteQuality
  routing_checked: boolean
  detour_minutes: number | null
  detour_distance_m: number | null
  pickup_eta_at: string | null
  pickup_time_difference_minutes: number | null
  driver_route: Route | null
  shared_route: Route | null
}
export type TripSearchResponse = {
  quality: RouteQuality | 'mixed'
  routing_checked: boolean
  items: TripMatch[]
  limit: number
  offset: number
}

export type PassengerRequestStatus = 'active' | 'cancelled'
export type PassengerRequest = SearchInput & {
  id: string
  passenger_id: string
  status: PassengerRequestStatus
  created_at: string
}

export type BookingStatus = 'pending' | 'confirmed' | 'rejected' | 'cancelled'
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
  created_at: string
  updated_at: string
  trip: {
    origin_name: string
    destination_name: string
    departure_at: string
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
export type InvitationInput = { passenger_request_id: string; dropoff?: Point | null }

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
  selected_dropoff: Point | null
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
