import type { Point } from '../types/api'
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
}

export function PointFields({ keys, points, selected, onSelect, onChange }: Props) {
  return <>
    <p className="hint">Выберите точку и кликните по карте.</p>
    <div className="point-list">{keys.map((key) => <div className={`point-item ${selected === key ? 'selected' : ''}`} key={key}>
      <button type="button" className="point-select" aria-pressed={selected === key} onClick={() => onSelect(key)}><span className={`point-dot ${key}`} />{pointLabels[key]}</button>
    </div>)}</div>
    <details className="coordinates">
      <summary>Ввести координаты вручную</summary>
      {keys.map((key) => <div className="coordinate-row" key={key}>
        <label>{pointLabels[key].slice(0, 1)} · долгота<input type="number" step="any" value={points[key].longitude} onChange={(event) => onChange(key, { ...points[key], longitude: Number(event.target.value) })} /></label>
        <label>{pointLabels[key].slice(0, 1)} · широта<input type="number" step="any" value={points[key].latitude} onChange={(event) => onChange(key, { ...points[key], latitude: Number(event.target.value) })} /></label>
      </div>)}
    </details>
  </>
}
