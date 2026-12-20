import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// The API the dev server proxies to. End-to-end runs point this at a disposable backend.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    // The hosted site's content security policy allows fonts and images from its own
    // origin only, so nothing is inlined as a data: URI.
    assetsInlineLimit: 0,
    // Source maps are made for error reporting and never served: the image build moves
    // them out of the site (see the Dockerfile), and 'hidden' leaves no pointer to them.
    sourcemap: 'hidden',
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules')) {
            if (id.includes('/node_modules/@tanstack/')) return 'vendor-query'
            if (
              id.includes('/node_modules/react-router/') ||
              id.includes('/node_modules/react-router-dom/') ||
              id.includes('/node_modules/@remix-run/')
            ) {
              return 'vendor-router'
            }
            if (
              id.includes('/node_modules/react-dom/') ||
              id.includes('/node_modules/react/') ||
              id.includes('/node_modules/scheduler/')
            ) {
              return 'vendor-react'
            }
          }
        },
      },
    },
  },
  server: {
    proxy: {
      '/auth': apiTarget,
      '/api': apiTarget,
      '/health': apiTarget,
      // Other assistants reach the MCP endpoint through the same address (QRY-003).
      '/mcp': apiTarget,
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
    css: false,
    include: ['src/**/*.test.{ts,tsx}'],
  },
})
