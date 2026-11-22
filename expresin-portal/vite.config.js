import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [vue()],
  build: {
    target: 'es2020',
    cssCodeSplit: true,
    // 运行时不随业务代码变化，单独分包便于浏览器长期缓存。
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (/node_modules[\\/]vue-router[\\/]/.test(id)) return 'vendor-router'
          if (/node_modules[\\/](vue|@vue)[\\/]/.test(id)) return 'vendor-vue'
        },
      },
    },
  },
})
