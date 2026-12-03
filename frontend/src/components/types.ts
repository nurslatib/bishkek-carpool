import type { CarpoolApi } from '../api/carpool'
import type { Point } from '../types/api'
import type { MapScene } from './MapView'

export type Role = 'passenger' | 'driver'
export type Tab = 'plan' | 'mine'
export type PointKey = 'origin' | 'destination' | 'pickup' | 'dropoff'

/** Runs a user action with the shared busy flag and error banner; `quiet` is for background refreshes. */
export type Run = (action: () => Promise<void>, options?: { quiet?: boolean }) => Promise<boolean>

/** What App gives each role's panel. */
export type PanelProps = {
  api: CarpoolApi
  run: Run
  busy: boolean
  tab: Tab
  setTab: (tab: Tab) => void
  points: Record<PointKey, Point>
  setPoint: (key: PointKey, point: Point) => void
  selected: PointKey
  setSelected: (key: PointKey) => void
  showScene: (scene: MapScene) => void
  setNotice: (text: string) => void
}
