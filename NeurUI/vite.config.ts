import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'
import { injectAntdImports, rewriteAntdImports, rewriteAntdImportsForScan } from './src/utils/antdOnDemand.ts'

// B12：按 SFC 模板实际用到的 <a-*> 标签注入组件级 ES 导入，并把根入口具名导入
// 改写到 ES 子模块，替代 main.ts 的全量 app.use(Antd)。
const ANTD_SOURCE_EXTENSIONS = ['.vue', '.ts', '.tsx', '.js', '.jsx']
const antdOnDemandPlugin = {
  name: 'neurova:antd-on-demand',
  enforce: 'pre' as const,
  transform(code: string, id: string) {
    if (id.includes('node_modules')) return null
    const cleanId = id.split('?')[0]
    if (!ANTD_SOURCE_EXTENSIONS.some((ext) => cleanId.endsWith(ext))) return null
    const injected = id === cleanId && cleanId.endsWith('.vue') ? injectAntdImports(code) : code
    const rewritten = rewriteAntdImports(injected)
    return rewritten === code ? null : { code: rewritten, map: null }
  },
}

// Vite 8 开发期依赖扫描不复用常规 transform：它直接抽取 SFC `<script>` 原文，
// 且对 TS 脚本额外追加 `import "ant-design-vue"` 之类的副作用导入以保住被擦除的
// 具名导入。这些根入口副作用导入会把 `es/index.js`（全量组件与 qrcode）拖进
// 开发期预构建，触发图标白名单缺 ReloadOutlined 并让 dev server 退出。
// 扫描阶段复用同一份根入口改写，并剥掉扫描器注入的 antd 根入口副作用导入。
const antdOnDemandScanPlugin = {
  name: 'neurova:antd-on-demand-scan',
  transform(code: string, id: string) {
    if (id.includes('node_modules') || !code.includes('ant-design-vue')) return null
    const rewritten = rewriteAntdImportsForScan(code)
    return rewritten === code ? null : rewritten
  },
}

// node_modules 包名 → 分块名的显式归组（Vite 8 / rolldown 的 manualChunks 只收函数，
// 不再接受 `{ name: [pkg...] }` 对象；这里按包名单点，并把原对象形态会随依赖
// 一并带入的内部包（vue 的 @vue/* 运行时）显式列出，语义对齐）。
// 图表运行时（echarts/vue-echarts/zrender）不在此手动归组（B12）：它只在
// AsyncVChart 动态导入时加载，交回 rolldown 自动成懒加载 chunk，避免与
// vendor-vue 互相吞并 @vue 运行时导致首屏仍被静态预加载。
const VENDOR_VUE = new Set([
  'vue',
  'vue-router',
  'pinia',
  'vue-i18n',
  '@vue/runtime-core',
  '@vue/runtime-dom',
  '@vue/reactivity',
  '@vue/shared',
])

function vendorChunkOf(id: string): string | undefined {
  const marker = id.lastIndexOf('node_modules/')
  if (marker === -1) return undefined
  const rest = id.slice(marker + 'node_modules/'.length)
  const pkg = rest.startsWith('@') ? rest.split('/').slice(0, 2).join('/') : rest.split('/')[0]
  if (VENDOR_VUE.has(pkg)) return 'vendor-vue'
  if (pkg.startsWith('@vue-flow/')) return 'vendor-flow'
  return undefined
}

export default defineConfig({
  plugins: [
    antdOnDemandPlugin,
    vue(),
  ],
  resolve: {
    alias: [
      { find: /^@ant-design\/icons-vue$/, replacement: resolve(import.meta.dirname, 'src/icons.ts') },
      { find: /^ant-design-vue\/locale\/(.+)$/, replacement: 'ant-design-vue/es/locale/$1' },
      { find: /^three\/webgpu$/, replacement: resolve(import.meta.dirname, 'src/threeWebgpu.ts') },
      { find: '@', replacement: resolve(import.meta.dirname, 'src') },
    ],
  },
  css: {
    preprocessorOptions: {},
  },
  optimizeDeps: {
    // 默认 `**/*.html` 会把 src-tauri/target 下 Tauri 构建产物也扫进来；开发入口只有 index.html。
    entries: ['index.html'],
    rolldownOptions: {
      plugins: [antdOnDemandScanPlugin],
    },
  },
  server: {
    port: 8100,
    strictPort: true,
    watch: {
      // src-tauri/target 是 Rust 构建产物目录：体积巨大且 exe 被构建器/杀软锁定，
      // Vite 监听会触发 EBUSY 使 dev server 崩溃（2026-09-02 实测），必须排除
      ignored: ['**/src-tauri/target/**'],
    },
    proxy: {
      '/api': {
        target: 'http://localhost:9527',
        changeOrigin: true,
        // 后端 WebSocket 端点挂在 /api/v1/sync/ws/... 下，
        // 必须允许 /api 前缀的请求升级为 WebSocket，否则连接被 HTTP 代理吞掉
        ws: true,
        headers: {
          'Cache-Control': 'no-cache',
          'X-Accel-Buffering': 'no',
        },
      },
      // 3.7-3：原 /ws 代理退役——前端 WS 全部走 /api 前缀（useSessionSync
      // buildUrl → /api/v1/sync/ws/...），/ws 路径全仓零消费方（死配置）。
    },
  },
  build: {
    target: 'es2022',
    outDir: 'dist',
    sourcemap: false,
    cssCodeSplit: false,
    modulePreload: { polyfill: false },
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      output: {
        // `experimentalMinChunkSize` 已从 rolldown 的 output 选项中移除（Vite 8 起
        // 构建器为 rolldown），最小分块交回其默认启发式；manualChunks 只接受函数。
        manualChunks: vendorChunkOf,
      },
    },
  },
})
