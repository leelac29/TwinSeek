import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development the UI runs on Vite (5173) and calls the API on 8000. Start both with the
// same KB_API_TOKEN, and the proxy adds it to each API call (the dev page has no token tag).
// Development only: production serves web/dist from the FastAPI app.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        headers: process.env.KB_API_TOKEN ? { 'X-KB-Token': process.env.KB_API_TOKEN } : {},
      },
    },
  },
})
