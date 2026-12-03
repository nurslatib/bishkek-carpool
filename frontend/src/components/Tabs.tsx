import type { Tab } from './types'

type Props = { tab: Tab; setTab: (tab: Tab) => void; planLabel: string; attention: number }

/** "Plan a ride" and "My rides"; the badge counts what waits for this user's decision. */
export function Tabs({ tab, setTab, planLabel, attention }: Props) {
  return <div className="segmented tabs" role="tablist">
    <button type="button" role="tab" aria-selected={tab === 'plan'} className={tab === 'plan' ? 'active' : ''} onClick={() => setTab('plan')}>{planLabel}</button>
    <button type="button" role="tab" aria-selected={tab === 'mine'} className={tab === 'mine' ? 'active' : ''} onClick={() => setTab('mine')}>
      Мои поездки{attention > 0 && <span className="badge" aria-label={`требуют решения: ${attention}`}>{attention}</span>}
    </button>
  </div>
}
