import { createApp } from 'vue'
import { createPinia } from 'pinia'
import 'ant-design-vue/dist/reset.css'
import App from './App.vue'
import AsyncVChart from './components/AsyncVChart'
import { installAntdCore } from './antd'
import { captureAppError } from '@/utils/errorReporter'
import router from './router'
import i18n from './i18n'
import 'katex/dist/katex.min.css'
import './styles/global.css'

// VChart 走异步组件（B12）：ECharts 与 vue-echarts 只在渲染图表的页面按需
// 加载，首屏入口不再携带 vendor-charts 体积。
// Ant Design 组件由 Vite 构建期按 SFC 模板标签注入组件级导入（B12），
// 这里只装配 message/Modal 程序式核心面，不再全量 app.use(Antd)。

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
app.use(i18n)
app.use(installAntdCore)
app.component('VChart', AsyncVChart)

// Vue 组件渲染错误 → 错误日志上报链路（官网收报端点）
app.config.errorHandler = (err: unknown, _instance, info) => {
  const e = err as Error
  captureAppError('vue', 'vue-error', e?.message ?? String(err), e?.stack, { info: String(info ?? '') })
}

app.mount('#app')
