/**
 * 图表运行时（B12 残余）：只在 AsyncVChart 首次渲染时按需加载。
 *
 * 采用静态具名导入而非动态命名空间导入，保证 ECharts 只打包实际用到的
 * 图表/组件；`vue-echarts` 与 ECharts 由 Vite 自动归入懒加载 chunk。
 */
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart, BarChart, PieChart, HeatmapChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
} from 'echarts/components'
import VChart from 'vue-echarts'

use([
  CanvasRenderer,
  LineChart,
  BarChart,
  PieChart,
  HeatmapChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
])

export default VChart
