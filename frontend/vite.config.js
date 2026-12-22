/**
 * Vite configuration.
 *
 * - react():       enables JSX and fast refresh for React components.
 * - tailwindcss(): compiles Tailwind utility classes (Tailwind v4 plugin).
 * - server.proxy:  during development the React app runs on :5173 and the
 *                  FastAPI backend on :8000. Proxying "/api" means the browser
 *                  only ever talks to :5173, so there are no cross-origin
 *                  (CORS) problems and the frontend code can use relative URLs.
 */
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
})
