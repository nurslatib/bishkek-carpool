import { clockText, formatTime, weekdayNames } from '../lib/format'
import type { ScheduleStatus, Weekday } from '../types/api'

/** A regular ride's days and Bishkek time, as edited in a form (ADR 0010). */
export type Repeat = { weekdays: Weekday[]; time: string; until: string }
export const workdays: Repeat = { weekdays: [1, 2, 3, 4, 5], time: '08:00', until: '' }
const days: Weekday[] = [1, 2, 3, 4, 5, 6, 7]

/** "Once" or "regularly": a ride on one date, or one direction on chosen weekdays. */
export function RepeatToggle({ regular, onChange }: { regular: boolean; onChange: (regular: boolean) => void }) {
  return <div className="segmented repeat-toggle" role="radiogroup" aria-label="Как часто">
    <button type="button" role="radio" aria-checked={!regular} className={regular ? '' : 'active'} onClick={() => onChange(false)}>Разово</button>
    <button type="button" role="radio" aria-checked={regular} className={regular ? 'active' : ''} onClick={() => onChange(true)}>Регулярно</button>
  </div>
}

type Props = { value: Repeat; onChange: (value: Repeat) => void; timeLabel: string }

export function ScheduleFields({ value, onChange, timeLabel }: Props) {
  const toggle = (day: Weekday) => onChange({
    ...value,
    weekdays: value.weekdays.includes(day) ? value.weekdays.filter((item) => item !== day) : [...value.weekdays, day].sort(),
  })
  return <>
    <div className="form-field">
      <span className="field-title">Дни недели</span>
      <div className="weekday-chips">
        {days.map((day) => <button type="button" key={day} aria-pressed={value.weekdays.includes(day)}
          className={`weekday-chip ${value.weekdays.includes(day) ? 'active' : ''}`} onClick={() => toggle(day)}>{weekdayNames[day - 1]}</button>)}
      </div>
    </div>
    <div className="field-pair">
      <label className="form-field">{timeLabel}<input required type="time" value={value.time} onChange={(event) => onChange({ ...value, time: event.target.value })} /></label>
      <label className="form-field">Действует до · необязательно<input type="date" value={value.until} onChange={(event) => onChange({ ...value, until: event.target.value })} /></label>
    </div>
  </>
}

type ItemProps = {
  title: string
  details: string
  schedule: { status: ScheduleStatus; next_at: string | null; local_time: string }
  busy: boolean
  onShow?: () => void
  onToggle: () => void
  onDelete: () => void
}

/** One schedule in "My rides": what, when next, and pause / resume / delete. */
export function ScheduleItem({ title, details, schedule, busy, onShow, onToggle, onDelete }: ItemProps) {
  const active = schedule.status === 'active'
  return <div className="item">
    <div className="item-heading">
      <strong>{title}</strong>
      <span className={`chip ${active ? 'confirmed' : 'cancelled'}`}>{active ? 'Активно' : 'На паузе'}</span>
    </div>
    <span>{details}</span>
    <span>{active
      ? schedule.next_at ? `Ближайшая: ${formatTime(schedule.next_at)}` : 'Ближайших поездок нет — проверьте дни и дату окончания'
      : `Поездки в ${clockText(schedule.local_time)} не создаются, пока расписание на паузе`}</span>
    <div className="item-actions">
      {onShow && <button type="button" className="secondary" onClick={onShow}>На карте</button>}
      <button type="button" className="secondary" disabled={busy} onClick={onToggle}>{active ? 'Пауза' : 'Возобновить'}</button>
      <button type="button" className="secondary danger" disabled={busy} onClick={onDelete}>Удалить</button>
    </div>
  </div>
}
