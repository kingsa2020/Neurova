import { createApp, defineComponent } from 'vue'
import { describe, expect, it } from 'vitest'
import { installAntdCore } from '@/antd'

describe('Ant Design 按需装配（B12）', () => {
  it('核心插件只注入程序式提示面，不再全局注册整套组件', () => {
    const app = createApp(defineComponent({ render: () => null }))

    app.use(installAntdCore)

    expect(app.config.globalProperties.$message).toBeDefined()
    expect(app.config.globalProperties.$confirm).toBeDefined()
    // 组件由 Vite 构建期按模板标签注入局部导入，不再落全局注册表
    expect(app.component('AModal')).toBeUndefined()
    expect(app.component('AButton')).toBeUndefined()
  })
})
