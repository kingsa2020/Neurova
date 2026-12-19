/**
 * 首屏图表懒加载入口（B12 残余）。
 *
 * ECharts 运行库与 vue-echarts 只在真正渲染 VChart 的页面按需加载，
 * 不再由 main.ts 静态带入首屏入口 chunk。
 */
import { defineAsyncComponent } from 'vue'

export default defineAsyncComponent(() => import('./chartRuntime'))
