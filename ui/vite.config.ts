import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Served by uarm.web under /ui/. Output lands in the Python package so the
// existing image (COPY uarm/) ships it; no separate web server or runtime Node.
export default defineConfig({
  base: '/ui/',
  plugins: [react(), tailwindcss()],
  build: { outDir: '../uarm/static/ui', emptyOutDir: true, assetsInlineLimit: 0 },
  server: { proxy: { '/api': 'http://127.0.0.1:8080' } },
  test: { environment: 'node', include: ['src/**/*.test.ts'] },
})
