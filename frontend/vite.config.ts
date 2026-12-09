import path from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, lazyPlugins, type Plugin } from 'vite-plus'

/** 开发代理入口请求体硬上限（200 MB 音视频上限 + 1 MB multipart 开销） */
const MAX_API_PROXY_BODY_BYTES = Number(process.env.MAX_API_PROXY_BODY_BYTES || 201 * 1024 * 1024)

/** Vite 开发代理前置体积拦截插件：在转发至后端前拒绝明显超限的大包 */
function apiProxyBodyLimitPlugin(): Plugin {
  return {
    name: 'meet-api-proxy-body-limit',
    configureServer(server) {
      server.middlewares.use('/api', (req, res, next) => {
        const rawLength = req.headers['content-length']
        const contentLength = typeof rawLength === 'string' ? Number(rawLength) : Number.NaN
        if (Number.isFinite(contentLength) && contentLength > MAX_API_PROXY_BODY_BYTES) {
          res.statusCode = 413
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ detail: '请求体超出允许的体积上限' }))
          return
        }
        next()
      })
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  fmt: {
    semi: false,
    singleQuote: true,
    trailingComma: 'all',
    printWidth: 100,
  },
  lint: {
    plugins: ['react', 'typescript', 'oxc'],
    rules: {
      'react/rules-of-hooks': 'error',
      'react/only-export-components': [
        'warn',
        {
          allowConstantExport: true,
        },
      ],
      'vite-plus/prefer-vite-plus-imports': 'error',
    },
    options: {
      typeAware: true,
      typeCheck: true,
    },
    jsPlugins: [
      {
        name: 'vite-plus',
        specifier: 'vite-plus/oxlint-plugin',
      },
    ],
    overrides: [
      {
        files: ['src/components/ui/**'],
        rules: {
          'react/only-export-components': 'off',
        },
      },
    ],
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  plugins: lazyPlugins(() => [apiProxyBodyLimitPlugin(), react(), tailwindcss()]),
})
