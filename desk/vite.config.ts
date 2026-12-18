import vue from '@vitejs/plugin-vue'
import { defineConfig, loadEnv } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const target = loadEnv(mode, process.cwd(), 'PANEL_').PANEL_API_TARGET
  return {
    plugins: [vue()],
    server: target ? { proxy: { '/api': { target } } } : undefined,
  }
})
