import { defineConfig } from '@hey-api/openapi-ts'

// Requires the BE running: `cd BE && uv run uvicorn app.main:app`
export default defineConfig({
  input: 'http://localhost:8000/openapi.json',
  output: { path: './src/client' },
  plugins: [
    // baseUrl: false -> relative URLs, so the Vite `/api` proxy is used
    { name: '@hey-api/client-fetch', baseUrl: false },
    '@hey-api/sdk',
    '@tanstack/react-query',
  ],
})
