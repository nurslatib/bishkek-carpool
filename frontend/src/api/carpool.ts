import { request } from './client'
import type {
  Booking, BookingInput, Hub, InvitationInput, PassengerMatchResponse, PassengerRequest, Point, RideSchedule,
  RideScheduleInput, SearchInput, SimpleRouteResponse, TokenResponse, Trip, TripInput, TripSchedule, TripScheduleInput,
  TripSearchResponse, User, Vehicle, VehicleInput,
} from '../types/api'

export const auth = {
  register: (data: { name: string; email: string; password: string }) => request<User>('/auth/register', { method: 'POST', body: data }),
  login: (data: { email: string; password: string }) => request<TokenResponse>('/auth/login', { method: 'POST', body: data }),
  telegram: (initData: string) => request<TokenResponse>('/auth/telegram', { method: 'POST', body: { init_data: initData } }),
}

// Every call of a signed-in user; components never build URLs themselves.
export function carpoolApi(token: string) {
  const get = <T>(path: string) => request<T>(path, { token })
  const post = <T>(path: string, body?: object) => request<T>(path, { token, method: 'POST', body })
  const remove = (path: string) => request<null>(path, { token, method: 'DELETE' })
  return {
    me: () => get<User>('/auth/me'),
    vehicles: () => get<Vehicle[]>('/vehicles?limit=50'),
    addVehicle: (data: VehicleInput) => post<Vehicle>('/vehicles', data),
    hubs: () => get<Hub[]>('/hubs'),
    route: (origin: Point, destination: Point) => post<SimpleRouteResponse>('/routing/route', { origin, destination }),

    myTrips: () => get<Trip[]>('/trips/me?limit=50'),
    createTrip: (data: TripInput) => post<Trip>('/trips', data),
    cancelTrip: (id: string) => post<Trip>(`/trips/${id}/cancel`),
    findPassengers: (tripId: string) => get<PassengerMatchResponse>(`/trips/${tripId}/passengers`),
    invite: (tripId: string, data: InvitationInput) => post<Booking>(`/trips/${tripId}/invitations`, data),
    incoming: () => get<Booking[]>('/bookings/incoming?limit=100'),

    searchTrips: (data: SearchInput) => post<TripSearchResponse>('/trips/search', data),
    myRequests: () => get<PassengerRequest[]>('/passenger-requests/me'),
    createRequest: (data: SearchInput) => post<PassengerRequest>('/passenger-requests', data),
    cancelRequest: (id: string) => post<PassengerRequest>(`/passenger-requests/${id}/cancel`),
    book: (data: BookingInput) => post<Booking>('/bookings', data),
    myBookings: () => get<Booking[]>('/bookings/me?limit=100'),

    confirm: (id: string) => post<Booking>(`/bookings/${id}/confirm`),
    reject: (id: string) => post<Booking>(`/bookings/${id}/reject`),
    cancelBooking: (id: string) => post<Booking>(`/bookings/${id}/cancel`),

    // Regular rides (ADR 0010): the driver's trips and the passenger's rides.
    tripSchedules: () => get<TripSchedule[]>('/trip-schedules/me'),
    createTripSchedule: (data: TripScheduleInput) => post<TripSchedule>('/trip-schedules', data),
    setTripSchedule: (id: string, active: boolean) => post<TripSchedule>(`/trip-schedules/${id}/${active ? 'resume' : 'pause'}`),
    deleteTripSchedule: (id: string) => remove(`/trip-schedules/${id}`),
    rideSchedules: () => get<RideSchedule[]>('/ride-schedules/me'),
    createRideSchedule: (data: RideScheduleInput) => post<RideSchedule>('/ride-schedules', data),
    setRideSchedule: (id: string, active: boolean) => post<RideSchedule>(`/ride-schedules/${id}/${active ? 'resume' : 'pause'}`),
    deleteRideSchedule: (id: string) => remove(`/ride-schedules/${id}`),
  }
}

export type CarpoolApi = ReturnType<typeof carpoolApi>
