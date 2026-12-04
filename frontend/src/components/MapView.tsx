import { useEffect } from 'react'
import { divIcon, latLngBounds, type DivIcon } from 'leaflet'
import { MapContainer, Marker, Polygon, Polyline, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import type { Corridor, Point, Route } from '../types/api'

/** `stop` — a virtual stop on the driver's route the passenger walks to (ADR 0009). */
export type PinKind = 'origin' | 'destination' | 'pickup' | 'dropoff' | 'hub' | 'stop'
export type MapPin = { id: string; kind: PinKind; point: Point; label: string; title: string; onClick?: () => void }
/** What a panel wants on the map besides the points being edited. */
export type MapScene = {
  pins: MapPin[]
  base: Route | null
  shared: Route | null
  corridors: { narrow: Corridor | null; wide: Corridor | null } | null
}
export const emptyScene: MapScene = { pins: [], base: null, shared: null, corridors: null }

const tileUrl = import.meta.env.VITE_TILE_URL || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
const tileAttribution = import.meta.env.VITE_TILE_ATTRIBUTION || '&copy; OpenStreetMap contributors'

const icons = new Map<string, DivIcon>()
function pinIcon(kind: PinKind, label: string): DivIcon {
  const key = `${kind}:${label}`
  let icon = icons.get(key)
  if (!icon) {
    const text = label.replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`)
    // Hubs are wide labels; every other pin is a round letter.
    const size: [number, number] = kind === 'hub' ? [64, 22] : [34, 34]
    icon = divIcon({ className: `map-pin ${kind}`, html: `<span>${text}</span>`, iconSize: size, iconAnchor: [size[0] / 2, size[1] / 2] })
    icons.set(key, icon)
  }
  return icon
}

// GeoJSON is [longitude, latitude]; Leaflet wants [latitude, longitude].
const latLng = (point: Point): [number, number] => [point.latitude, point.longitude]
const routePositions = (route: Route): [number, number][] => route.geometry.coordinates.map(([lon, lat]) => [lat, lon])
const corridorPositions = (corridor: Corridor): [number, number][][] =>
  corridor.coordinates.map((ring) => ring.map(([lon, lat]) => [lat, lon]))

function ClickPicker({ onPick }: { onPick: (point: Point) => void }) {
  useMapEvents({ click: (event) => onPick({ longitude: event.latlng.lng, latitude: event.latlng.lat }) })
  return null
}

function FitScene({ scene }: { scene: MapScene }) {
  const map = useMap()
  useEffect(() => {
    const points = [
      ...scene.pins.map((pin) => latLng(pin.point)),
      ...(scene.base ? routePositions(scene.base) : []),
      ...(scene.shared ? routePositions(scene.shared) : []),
    ]
    if (points.length > 1) map.fitBounds(latLngBounds(points), { padding: [50, 50], maxZoom: 16 })
    else if (points.length === 1) map.setView(points[0], Math.max(map.getZoom(), 15))
  }, [map, scene])
  return null
}

type Props = {
  scene: MapScene
  editable: MapPin[]
  onPick: ((point: Point) => void) | null
  pickHint: string | null
}

export function MapView({ scene, editable, onPick, pickHint }: Props) {
  return <main className="map-area">
    <div className="map-topbar">
      <span className="map-topbar-title">Карта маршрута</span>
      {pickHint && <span className="map-topbar-hint">Клик по карте ставит: {pickHint}</span>}
    </div>
    <MapContainer center={[42.87, 74.596]} zoom={13} scrollWheelZoom className="map">
      <TileLayer url={tileUrl} attribution={tileAttribution} />
      {onPick && <ClickPicker onPick={onPick} />}
      {scene.corridors?.wide && <Polygon positions={corridorPositions(scene.corridors.wide)} pathOptions={{ color: '#7289a0', weight: 1, fillOpacity: 0.04 }} />}
      {scene.corridors?.narrow && <Polygon positions={corridorPositions(scene.corridors.narrow)} pathOptions={{ color: '#305f82', weight: 1, fillOpacity: 0.1 }} />}
      {scene.base && <Polyline positions={routePositions(scene.base)} pathOptions={{ color: '#305f82', weight: 6, opacity: 0.78, dashArray: '9 10' }} />}
      {scene.shared && <Polyline positions={routePositions(scene.shared)} pathOptions={{ color: '#e56b3a', weight: 6, opacity: 0.92 }} />}
      {[...scene.pins, ...editable].map((pin) => <Marker key={pin.id} position={latLng(pin.point)} icon={pinIcon(pin.kind, pin.label)} title={pin.title} eventHandlers={pin.onClick ? { click: pin.onClick } : undefined} />)}
      <FitScene scene={scene} />
    </MapContainer>
    {(scene.base || scene.shared || scene.corridors) && <div className="map-legend">
      {scene.base && <span><i className="legend-line base" />Маршрут водителя без попутчиков</span>}
      {scene.shared && <span><i className="legend-line shared" />Маршрут с пассажирами</span>}
      {scene.corridors && <span>Зоны посадки: 500 / 1000 м</span>}
    </div>}
  </main>
}
