import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  // Without a prefix loadEnv returns the process environment plus .env files.
  const env = loadEnv(mode, '.', '')
  return {
    plugins: [react()],
    server: {
      // With VITE_API_URL=/api/v1 the API is reached through the dev server, so a
      // single HTTPS tunnel to it serves the Telegram Mini App and the API alike.
      proxy: { '/api': env.VITE_API_PROXY_TARGET || 'http://localhost:8000' },
      // Extra hosts the dev server answers, e.g. `.trycloudflare.com` for a tunnel.
      allowedHosts: (env.VITE_ALLOWED_HOSTS || '').split(',').map((host) => host.trim()).filter(Boolean),
    },
  }
})
