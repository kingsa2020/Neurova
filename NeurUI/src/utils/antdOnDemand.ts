/**
 * Ant Design 组件按需注入（B12）。
 *
 * 生产构建期扫描 SFC `<template>` 内实际出现的 `<a-*>` 标签，向 `<script setup>`
 * 注入对应组件级 ES 导入，让 Vue 编译器按局部绑定解析组件，Rollup 只打包路由
 * 实际使用的组件；不再由 `main.ts` 全量 `app.use(Antd)` 预装整套组件。
 *
 * 单测/开发期（Vitest）不走本注入，测试继续使用完整 Antd 插件或显式 stub。
 */

export interface AntdTagImport {
  /** ant-design-vue 的 ES 子模块路径（可 tree-shake，避免根入口全量导入） */
  source: string
  /** 子组件在模块中的具名导出名；缺省使用模块 default 导出 */
  imported?: string
}

/** 模板标签 → 组件模块映射（覆盖仓内全部 `<a-*>` 标签） */
export const ANTD_TAG_IMPORTS: Record<string, AntdTagImport> = {
  'a-alert': { source: 'ant-design-vue/es/alert' },
  'a-auto-complete': { source: 'ant-design-vue/es/auto-complete' },
  'a-badge': { source: 'ant-design-vue/es/badge' },
  'a-breadcrumb': { source: 'ant-design-vue/es/breadcrumb' },
  'a-breadcrumb-item': { source: 'ant-design-vue/es/breadcrumb', imported: 'BreadcrumbItem' },
  'a-button': { source: 'ant-design-vue/es/button' },
  'a-checkbox': { source: 'ant-design-vue/es/checkbox' },
  'a-checkbox-group': { source: 'ant-design-vue/es/checkbox', imported: 'CheckboxGroup' },
  'a-col': { source: 'ant-design-vue/es/col' },
  'a-config-provider': { source: 'ant-design-vue/es/config-provider' },
  'a-date-picker': { source: 'ant-design-vue/es/date-picker' },
  'a-descriptions': { source: 'ant-design-vue/es/descriptions' },
  'a-descriptions-item': { source: 'ant-design-vue/es/descriptions', imported: 'DescriptionsItem' },
  'a-divider': { source: 'ant-design-vue/es/divider' },
  'a-drawer': { source: 'ant-design-vue/es/drawer' },
  'a-dropdown': { source: 'ant-design-vue/es/dropdown' },
  'a-empty': { source: 'ant-design-vue/es/empty' },
  'a-form': { source: 'ant-design-vue/es/form' },
  'a-form-item': { source: 'ant-design-vue/es/form', imported: 'FormItem' },
  'a-input': { source: 'ant-design-vue/es/input' },
  'a-input-number': { source: 'ant-design-vue/es/input-number' },
  'a-input-password': { source: 'ant-design-vue/es/input', imported: 'InputPassword' },
  'a-input-search': { source: 'ant-design-vue/es/input', imported: 'InputSearch' },
  'a-list': { source: 'ant-design-vue/es/list' },
  'a-list-item': { source: 'ant-design-vue/es/list', imported: 'ListItem' },
  'a-list-item-meta': { source: 'ant-design-vue/es/list', imported: 'ListItemMeta' },
  'a-menu': { source: 'ant-design-vue/es/menu' },
  'a-menu-divider': { source: 'ant-design-vue/es/menu', imported: 'MenuDivider' },
  'a-menu-item': { source: 'ant-design-vue/es/menu', imported: 'MenuItem' },
  'a-modal': { source: 'ant-design-vue/es/modal' },
  'a-pagination': { source: 'ant-design-vue/es/pagination' },
  'a-popconfirm': { source: 'ant-design-vue/es/popconfirm' },
  'a-popover': { source: 'ant-design-vue/es/popover' },
  'a-progress': { source: 'ant-design-vue/es/progress' },
  'a-radio': { source: 'ant-design-vue/es/radio' },
  'a-radio-button': { source: 'ant-design-vue/es/radio', imported: 'RadioButton' },
  'a-radio-group': { source: 'ant-design-vue/es/radio', imported: 'RadioGroup' },
  'a-range-picker': { source: 'ant-design-vue/es/date-picker', imported: 'RangePicker' },
  'a-rate': { source: 'ant-design-vue/es/rate' },
  'a-result': { source: 'ant-design-vue/es/result' },
  'a-row': { source: 'ant-design-vue/es/row' },
  'a-segmented': { source: 'ant-design-vue/es/segmented' },
  'a-select': { source: 'ant-design-vue/es/select' },
  'a-select-opt-group': { source: 'ant-design-vue/es/select', imported: 'SelectOptGroup' },
  'a-select-option': { source: 'ant-design-vue/es/select', imported: 'SelectOption' },
  'a-slider': { source: 'ant-design-vue/es/slider' },
  'a-space': { source: 'ant-design-vue/es/space' },
  'a-spin': { source: 'ant-design-vue/es/spin' },
  'a-step': { source: 'ant-design-vue/es/steps', imported: 'Step' },
  'a-steps': { source: 'ant-design-vue/es/steps' },
  'a-switch': { source: 'ant-design-vue/es/switch' },
  'a-tab-pane': { source: 'ant-design-vue/es/tabs', imported: 'TabPane' },
  'a-table': { source: 'ant-design-vue/es/table' },
  'a-table-column': { source: 'ant-design-vue/es/table', imported: 'TableColumn' },
  'a-tabs': { source: 'ant-design-vue/es/tabs' },
  'a-tag': { source: 'ant-design-vue/es/tag' },
  'a-textarea': { source: 'ant-design-vue/es/input', imported: 'Textarea' },
  'a-time-picker': { source: 'ant-design-vue/es/time-picker' },
  'a-timeline': { source: 'ant-design-vue/es/timeline' },
  'a-timeline-item': { source: 'ant-design-vue/es/timeline', imported: 'TimelineItem' },
  'a-tooltip': { source: 'ant-design-vue/es/tooltip' },
  'a-tree': { source: 'ant-design-vue/es/tree' },
  'a-tree-select': { source: 'ant-design-vue/es/tree-select' },
  'a-upload': { source: 'ant-design-vue/es/upload' },
  'a-upload-dragger': { source: 'ant-design-vue/es/upload', imported: 'UploadDragger' },
}

/** 根入口具名导入 → 可 tree-shake 的 ES 子模块（程序式 API） */
const ANTD_ROOT_RUNTIME_IMPORTS: Record<string, AntdTagImport> = {
  message: { source: 'ant-design-vue/es/message' },
  Modal: { source: 'ant-design-vue/es/modal' },
  Form: { source: 'ant-design-vue/es/form' },
  FormItem: { source: 'ant-design-vue/es/form', imported: 'FormItem' },
  Upload: { source: 'ant-design-vue/es/upload' },
  UploadDragger: { source: 'ant-design-vue/es/upload', imported: 'UploadDragger' },
  theme: { source: 'ant-design-vue/es/theme' },
}

/** 根入口类型导入 → 对应 ES 子模块（类型编译期擦除） */
const ANTD_ROOT_TYPE_IMPORTS: Record<string, string> = {
  ConfigProviderProps: 'ant-design-vue/es/config-provider',
  UploadFile: 'ant-design-vue/es/upload',
}

/**
 * 把生产源码里 `import { message, Modal } from 'ant-design-vue'` 改写到 ES 子模块，
 * 避免根入口 `es/index.js` 的 `export * from './components'` 把全量组件拉进依赖图；
 * 支持 `as` 别名与混合 `type` 导入。Vitest 不加载本插件，测试仍按根入口 mock。
 */
export function rewriteAntdImports(code: string): string {
  const withDynamic = code.replace(
    /import\(\s*(['"])ant-design-vue\1\s*\)/g,
    "import('@/antd')",
  )
  const withTypeImports = withDynamic.replace(
    /import\s+type\s*\{([^}]*)\}\s*from\s*(['"])ant-design-vue\2/g,
    (match, inner: string) => {
      const items = inner.split(',').map((part) => part.trim()).filter(Boolean)
      if (items.length === 0) return match
      const lines: string[] = []
      const residuals: string[] = []
      const typeGroups = new Map<string, string[]>()
      for (const item of items) {
        const [orig, alias] = item.split(/\s+as\s+/).map((part) => part.trim())
        const typeSource = ANTD_ROOT_TYPE_IMPORTS[orig]
        if (typeSource) {
          const group = typeGroups.get(typeSource) ?? []
          group.push(alias ? `${orig} as ${alias}` : orig)
          typeGroups.set(typeSource, group)
        } else {
          residuals.push(item)
        }
      }
      for (const [typeSource, names] of typeGroups) {
        lines.push(`import type { ${names.join(', ')} } from '${typeSource}'`)
      }
      if (residuals.length > 0) {
        lines.push(`import type { ${residuals.join(', ')} } from 'ant-design-vue'`)
      }
      return lines.join('\n')
    },
  )
  return withTypeImports.replace(/import\s*\{([^}]*)\}\s*from\s*(['"])ant-design-vue\2/g, (match, inner: string) => {
    const items = inner.split(',').map((part) => part.trim()).filter(Boolean)
    if (items.length === 0) return match
    const lines: string[] = []
    const residuals: string[] = []
    const typeGroups = new Map<string, string[]>()
    for (const item of items) {
      const typeMatch = item.match(/^type\s+(.+)$/)
      if (typeMatch) {
        const clean = typeMatch[1].trim()
        const [orig, alias] = clean.split(/\s+as\s+/).map((part) => part.trim())
        const typeSource = ANTD_ROOT_TYPE_IMPORTS[orig]
        if (typeSource) {
          const group = typeGroups.get(typeSource) ?? []
          group.push(alias ? `${orig} as ${alias}` : orig)
          typeGroups.set(typeSource, group)
        } else {
          residuals.push(item)
        }
        continue
      }
      const [orig, alias] = item.split(/\s+as\s+/).map((part) => part.trim())
      const mapped = ANTD_ROOT_RUNTIME_IMPORTS[orig]
      if (!mapped) {
        residuals.push(item)
        continue
      }
      const localName = alias || orig
      lines.push(
        mapped.imported
          ? `import { ${mapped.imported} as ${localName} } from '${mapped.source}'`
          : `import ${localName} from '${mapped.source}'`,
      )
    }
    for (const [typeSource, names] of typeGroups) {
      lines.push(`import type { ${names.join(', ')} } from '${typeSource}'`)
    }
    if (residuals.length > 0) {
      lines.push(`import { ${residuals.join(', ')} } from 'ant-design-vue'`)
    }
    return lines.join('\n')
  })
}

/**
 * Vite 8 依赖扫描专用改写：除根入口具名/动态导入外，扫描器还会给 TS 脚本追加
 * `import "ant-design-vue"` 副作用导入以保住被擦除的具名导入；把根入口副作用导入
 * 一并剥掉，避免预构建把 `es/index.js`（全量组件与 qrcode）拖回依赖图。
 */
const ANTD_ROOT_SIDE_EFFECT_IMPORT = /(^|\n)\s*import\s*(['"])ant-design-vue\2\s*;?[ \t]*(?=\n|$)/g

export function rewriteAntdImportsForScan(code: string): string {
  return rewriteAntdImports(code).replace(ANTD_ROOT_SIDE_EFFECT_IMPORT, '$1')
}

/** `a-form-item` → `AFormItem`（Vue `<script setup>` 模板绑定解析名） */
function localComponentName(tag: string): string {
  const pascal = tag
    .slice(2)
    .split('-')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join('')
  return `A${pascal}`
}

/**
 * 向单个 SFC 源码注入模板用到的 Ant Design 组件导入。
 *
 * 只处理带 `<script setup>` 的 SFC（当前仓内 180 份全满足）；没有 `a-*` 标签
 * 或标签不在映射表内时原样返回，不改变业务模板与脚本正文。
 */
export function injectAntdImports(code: string): string {
  const templateStart = code.indexOf('<template')
  const templateEnd = code.lastIndexOf('</template>')
  if (templateStart < 0 || templateEnd <= templateStart) return code

  const template = code.slice(templateStart, templateEnd)
  const tags = new Set<string>()
  for (const match of template.matchAll(/<(a-[a-z][a-z0-9-]*)\b/g)) {
    if (ANTD_TAG_IMPORTS[match[1]]) tags.add(match[1])
  }
  if (tags.size === 0) return code

  const scriptOpen = code.match(/<script\s+setup\b[^>]*>/)
  if (!scriptOpen || scriptOpen.index === undefined) {
    throw new Error('antdOnDemand：模板使用了 a-* 组件但缺少 <script setup>，无法注入组件导入')
  }

  const scriptBody = code.slice(scriptOpen.index + scriptOpen[0].length)
  const importLines: string[] = []
  for (const tag of [...tags].sort()) {
    const spec = ANTD_TAG_IMPORTS[tag]
    const localName = localComponentName(tag)
    if (new RegExp(`\\b${localName}\\b`).test(scriptBody)) continue
    importLines.push(
      spec.imported
        ? `import { ${spec.imported} as ${localName} } from '${spec.source}'`
        : `import ${localName} from '${spec.source}'`,
    )
  }
  if (importLines.length === 0) return code

  const insertAt = scriptOpen.index + scriptOpen[0].length
  return `${code.slice(0, insertAt)}\n${importLines.join('\n')}\n${code.slice(insertAt)}`
}
