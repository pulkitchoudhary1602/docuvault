import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
  },
  server: {
    port: 5173,
    strictPort: true, // fail if it's taken, instead of using another port
    proxy: {
      // The browser only talks to this server, so CORS isn't needed in development.
      '/api': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
        ws: true, // for /api/ws/notifications
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
})
