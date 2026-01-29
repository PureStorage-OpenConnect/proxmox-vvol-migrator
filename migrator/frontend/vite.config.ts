import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import fs from 'fs'
import path from 'path'

// SSL certificate paths
const sslKeyPath = '/opt/migrator/ssl/server.key'
const sslCertPath = '/opt/migrator/ssl/server.crt'

// Check if SSL certificates exist
const sslEnabled = fs.existsSync(sslKeyPath) && fs.existsSync(sslCertPath)

export default defineConfig({
  plugins: [react()],
  server: {
    // Enable HTTPS if certificates exist
    https: sslEnabled ? {
      key: fs.readFileSync(sslKeyPath),
      cert: fs.readFileSync(sslCertPath),
    } : undefined,
    proxy: {
      '/api': {
        target: sslEnabled ? 'https://localhost:8000' : 'http://localhost:8000',
        changeOrigin: true,
        secure: false, // Accept self-signed certificates
      },
    },
  },
})

