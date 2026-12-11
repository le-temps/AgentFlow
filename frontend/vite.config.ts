import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// FastAPI 把构建产物挂在 /agentflow/assets/（见 app.py 的 StaticFiles mount），
// 并在返回 index.html 时把 "/assets/" 重写成该前缀。JS 里动态引用的资源
// （例如 pdf.js 的 worker）不经过这段重写，因此生产构建必须直接用该前缀作为 base；
// dev server 保持 "/" 以维持 npm run dev 的默认访问路径。
export default defineConfig(({ command }) => ({
  plugins: [react()],
  base: command === 'build' ? '/agentflow/' : '/',
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
}))
