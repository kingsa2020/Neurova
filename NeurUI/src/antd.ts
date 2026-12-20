import type { App } from 'vue'
import message from 'ant-design-vue/es/message'
import Modal from 'ant-design-vue/es/modal'

/**
 * Ant Design 轻量核心面（B12）。
 *
 * 全量组件不再走 `app.use(Antd)` 静态注册：Vite 构建期由
 * `src/utils/antdOnDemand.ts` 按 SFC 模板标签注入组件级 ES 导入，并把页面里的
 * `ant-design-vue` 根入口具名导入改写到 ES 子模块（组件只在路由/页面实际使用
 * 时进入对应 chunk）。这里只保留业务显式导入的程序式接口 `message` 与 `Modal`。
 */

export { message, Modal }
export { default as theme } from 'ant-design-vue/es/theme'
export type { ConfigProviderProps } from 'ant-design-vue/es/config-provider'
export type { UploadFile } from 'ant-design-vue/es/upload'

export const installAntdCore = {
  install(app: App) {
    app.config.globalProperties.$message = message
    app.config.globalProperties.$confirm = Modal.confirm
    app.config.globalProperties.$info = Modal.info
    app.config.globalProperties.$success = Modal.success
    app.config.globalProperties.$error = Modal.error
    app.config.globalProperties.$warning = Modal.warning
    app.config.globalProperties.$destroyAll = Modal.destroyAll
    return app
  },
}

export default installAntdCore
