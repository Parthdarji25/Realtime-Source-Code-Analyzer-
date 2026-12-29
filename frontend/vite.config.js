import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

const backend = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    // The browser only ever talks to this address; Vite passes these two
    // routes on to FastAPI, so no cross-site permission (CORS) is needed.
    cors: false,
    proxy: {
      '^/chatbot$': backend,
      '^/get$': backend,
    },
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.js'],
  },
})
