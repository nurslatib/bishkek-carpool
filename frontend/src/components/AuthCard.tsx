import { useState, type FormEvent } from 'react'
import { auth } from '../api/carpool'
import type { Run } from './types'

type Props = { run: Run; busy: boolean; onLogin: (token: string, expiresIn: number) => void }

export function AuthCard({ run, busy, onLogin }: Props) {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await run(async () => {
      if (mode === 'register') await auth.register({ name, email, password })
      const result = await auth.login({ email, password })
      setPassword('')
      onLogin(result.access_token, result.expires_in)
    })
  }

  return <section className="card auth-card">
    <div className="segmented">
      <button type="button" className={mode === 'login' ? 'active' : ''} onClick={() => setMode('login')}>Вход</button>
      <button type="button" className={mode === 'register' ? 'active' : ''} onClick={() => setMode('register')}>Регистрация</button>
    </div>
    <form onSubmit={submit}>
      {mode === 'register' && <label>Имя — его увидят попутчики<input required minLength={2} maxLength={100} autoComplete="given-name" value={name} onChange={(event) => setName(event.target.value)} /></label>}
      <label>Email<input required type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} /></label>
      <label>Пароль{mode === 'register' && ' — не короче 10 символов'}<input required type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={mode === 'register' ? 10 : undefined} value={password} onChange={(event) => setPassword(event.target.value)} /></label>
      <button className="primary" disabled={busy}>{busy ? 'Подождите…' : mode === 'login' ? 'Войти' : 'Создать аккаунт'}</button>
    </form>
    <p className="hint">Один аккаунт — и для поездок пассажиром, и для поездок за рулём. Для проверки используйте вымышленные данные.</p>
  </section>
}
