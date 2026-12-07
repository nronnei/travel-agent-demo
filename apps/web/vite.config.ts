import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    port: Number(process.env.VITE_PORT) || 5173,
    // Set to 0.0.0.0 in the dev container so the dev server is reachable.
    host: process.env.VITE_HOST,
    // Extra host names the dev server accepts; localhost needs none.
    allowedHosts: process.env.VITE_ALLOWED_HOSTS?.split(',') ?? [],
    proxy: {
      // Forward API calls to the Nest server: localhost on the host, the api
      // service in the cluster (the chart sets API_PROXY_TARGET).
      '/api': process.env.API_PROXY_TARGET ?? 'http://localhost:3000',
    },
  },
});
