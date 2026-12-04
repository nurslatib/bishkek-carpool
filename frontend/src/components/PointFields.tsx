import { hubCount, hubLabel, hubSlots, slotText } from '../lib/hubs'
import type { Hub, Point } from '../types/api'
import type { PointKey } from './types'

export const pointLabels: Record<PointKey, string> = {
  origin: 'А — откуда выезжаете', destination: 'Б — куда едете',
  pickup: 'А — где сядете', dropoff: 'Б — где выйдете',
}

type Props = {
  keys: PointKey[]
  points: Record<PointKey, Point>
  selected: PointKey
  onSelect: (key: PointKey) => void
  onChange: (key: PointKey, point: Point) => void
  hubs: Hub[]
  hubIds: Record<PointKey, string | null>
  onHub: (key: PointKey, hub: Hub) => void
}

/** Points A and B: a click on the map, a hub (university) or coordinates typed in. */
export function PointFields({ keys, points, selected, onSelect, onChange, hubs, hubIds, onHub }: Props) {
  const viewer = keys[0] === 'origin' ? 'driver' : 'passenger'
  const current = keys.includes(selected) ? selected : keys[0]
  // Point A leaves a hub, point B arrives at one.
  const end = current === keys[0] ? 'from' : 'to'
  const letter = pointLabels[current].slice(0, 1)
  const chosen = hubs.find((hub) => hub.id === hubIds[current]) ?? null
  const slots = chosen ? hubSlots(chosen, end) : []

  return <>
    <p className="hint">Выберите точку и кликните по карте{hubs.length > 0 ? ' или выберите вуз' : ''}.</p>
    <div className="point-list">{keys.map((key) => {
      const hub = hubs.find((item) => item.id === hubIds[key])
      return <div className={`point-item ${selected === key ? 'selected' : ''}`} key={key}>
        <button type="button" className="point-select" aria-pressed={selected === key} onClick={() => onSelect(key)}>
          <span className={`point-dot ${key}`} />{pointLabels[key]}{hub && <span className="point-hub">{hub.short_name}</span>}
        </button>
      </div>
    })}</div>
    {hubs.length > 0 && <div className="hub-picker">
      <span className="hub-picker-title">{end === 'to' ? `Вуз как точка ${letter} — поедете к нему` : `Вуз как точка ${letter} — поедете от него`}</span>
      <div className="hub-chips">{hubs.map((hub) => {
        const count = hubCount(hub, end, viewer)
        return <button type="button" key={hub.id} className={`hub-chip ${chosen?.id === hub.id ? 'active' : ''}`} aria-pressed={chosen?.id === hub.id} title={hub.name} onClick={() => onHub(current, hub)}>
          {hubLabel(hub)}{count > 0 && <span className="hub-count">{count}</span>}
        </button>
      })}</div>
      <p className="hint">{viewer === 'driver'
        ? 'Число на вузе — сколько пассажиров ищут поездку в ближайшие сутки.'
        : 'Число на вузе — сколько свободных мест у водителей в ближайшие сутки.'}</p>
      {chosen && slots.length > 0 && <ul className="hub-slots">{slots.map((slot) => <li key={slot.at}>{slotText(slot)}</li>)}</ul>}
    </div>}
    <details className="coordinates">
      <summary>Ввести координаты вручную</summary>
      {keys.map((key) => <div className="coordinate-row" key={key}>
        <label>{pointLabels[key].slice(0, 1)} · долгота<input type="number" step="any" value={points[key].longitude} onChange={(event) => onChange(key, { ...points[key], longitude: Number(event.target.value) })} /></label>
        <label>{pointLabels[key].slice(0, 1)} · широта<input type="number" step="any" value={points[key].latitude} onChange={(event) => onChange(key, { ...points[key], latitude: Number(event.target.value) })} /></label>
      </div>)}
    </details>
  </>
}
