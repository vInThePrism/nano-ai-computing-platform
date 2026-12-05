import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In dev, /api is proxied to the FastAPI backend so the browser sees one origin
// (no CORS needed). In the container image nginx does the same proxying.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': process.env.VITE_BACKEND_URL ?? 'http://localhost:8000',
    },
  },
})
