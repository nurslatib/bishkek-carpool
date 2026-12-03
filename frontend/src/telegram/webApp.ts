// Telegram Mini App bridge without telegram-web-app.js (ADR 0007): Telegram puts the
// launch parameters into the URL hash, and the client talks back through the same
// postEvent channel the official script uses. Outside Telegram everything is a no-op.

const storageKey = 'carpool.telegram-launch'

function readLaunchParams(): URLSearchParams | null {
  const hash = window.location.hash.slice(1)
  const params = new URLSearchParams(hash)
  if (params.has('tgWebAppData')) {
    // Keep it for reloads, but out of the address bar where it could be copied along.
    sessionStorage.setItem(storageKey, hash)
    history.replaceState(null, '', window.location.pathname + window.location.search)
    return params
  }
  const saved = sessionStorage.getItem(storageKey)
  return saved ? new URLSearchParams(saved) : null
}

const launch = readLaunchParams()

/** Signed launch data for `POST /auth/telegram`; empty outside Telegram. */
export const telegramInitData = launch?.get('tgWebAppData') ?? ''
export const inTelegram = telegramInitData !== ''

type WebviewProxy = { postEvent: (eventType: string, eventData?: string) => void }

function postEvent(eventType: string, eventData?: object) {
  if (!inTelegram) return
  const proxy = (window as Window & { TelegramWebviewProxy?: WebviewProxy }).TelegramWebviewProxy
  if (proxy) {
    // Telegram for Android, iOS and desktop.
    proxy.postEvent(eventType, eventData === undefined ? undefined : JSON.stringify(eventData))
  } else if (window.parent !== window) {
    // Telegram Web runs the app in an iframe.
    window.parent.postMessage(JSON.stringify({ eventType, eventData }), 'https://web.telegram.org')
  }
}

/** Tells Telegram the app is drawn and asks for the full height. */
export function announceReady() {
  postEvent('web_app_ready')
  postEvent('web_app_expand')
}

/** Opens a chat with a Telegram user: inside Telegram without leaving the app. */
export function openTelegramChat(username: string) {
  const path = `/${encodeURIComponent(username)}`
  if (inTelegram) postEvent('web_app_open_tg_link', { path_full: path })
  else window.open(`https://t.me${path}`, '_blank', 'noopener')
}
