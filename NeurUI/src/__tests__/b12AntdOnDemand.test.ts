import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'
import {
  ANTD_TAG_IMPORTS,
  injectAntdImports,
  rewriteAntdImports,
  rewriteAntdImportsForScan,
} from '@/utils/antdOnDemand'

const SRC_ROOT = join(process.cwd(), 'src')

function walkVueFiles(dir: string): string[] {
  const out: string[] = []
  for (const name of readdirSync(dir)) {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) {
      out.push(...walkVueFiles(full))
    } else if (name.endsWith('.vue')) {
      out.push(full)
    }
  }
  return out
}

function templateTags(code: string): string[] {
  const start = code.indexOf('<template')
  const end = code.lastIndexOf('</template>')
  if (start < 0 || end < 0) return []
  const template = code.slice(start, end)
  return [...template.matchAll(/<(a-[a-z][a-z0-9-]*)\b/g)].map((m) => m[1])
}

describe('B12 antd 按需装配', () => {
  it('按模板用到的 a-* 标签注入组件级 ES 导入', () => {
    const source = `<template>
  <a-button @click="go">ok</a-button>
  <a-form-item label="名称"><a-input v-model:value="name" /></a-form-item>
  <a-config-provider :theme="theme" />
</template>
<script setup lang="ts">
const go = () => {}
const name = ''
const theme = {}
</script>`

    const out = injectAntdImports(source)

    expect(out).toContain("import AButton from 'ant-design-vue/es/button'")
    expect(out).toContain("import { FormItem as AFormItem } from 'ant-design-vue/es/form'")
    expect(out).toContain("import AInput from 'ant-design-vue/es/input'")
    expect(out).toContain("import AConfigProvider from 'ant-design-vue/es/config-provider'")
    // 注入位置必须在 script setup 开头之后、业务语句之前
    expect(out.indexOf("import AButton from 'ant-design-vue/es/button'")).toBeLessThan(
      out.indexOf('const go = () => {}'),
    )
    // 模板与业务脚本保持原样
    expect(out).toContain('<a-button @click="go">ok</a-button>')
  })

  it('不修改没有 a-* 模板标签的 SFC，也不重复注入已有导入', () => {
    const plain = `<template><div>plain</div></template>\n<script setup lang="ts">\nconst x = 1\n</script>`
    expect(injectAntdImports(plain)).toBe(plain)

    const already = `<template><a-button /></template>
<script setup lang="ts">
import AButton from 'ant-design-vue/es/button'
</script>`
    const out = injectAntdImports(already)
    expect(out.match(/from 'ant-design-vue\/es\/button'/g)?.length).toBe(1)
  })

  it('仓内所有模板用到的 a-* 标签都在映射表内', () => {
    const unknown = new Set<string>()
    for (const file of walkVueFiles(SRC_ROOT)) {
      const code = readFileSync(file, 'utf-8')
      for (const tag of templateTags(code)) {
        if (!ANTD_TAG_IMPORTS[tag]) unknown.add(`${relative(SRC_ROOT, file)}: ${tag}`)
      }
    }
    expect([...unknown]).toEqual([])
  })

  it('每个使用 a-* 的 SFC 都能注入全部标签对应的局部组件名', () => {
    const missing: string[] = []
    for (const file of walkVueFiles(SRC_ROOT)) {
      const code = readFileSync(file, 'utf-8')
      const tags = [...new Set(templateTags(code))]
      if (tags.length === 0) continue
      const out = injectAntdImports(code)
      const script = out.slice(out.indexOf('<script setup'))
      for (const tag of tags) {
        const localName = 'A' + tag.slice(2).split('-')
          .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
          .join('')
        if (!new RegExp(`\\b${localName}\\b`).test(script)) {
          missing.push(`${relative(SRC_ROOT, file)}: ${tag} → ${localName}`)
        }
      }
    }
    expect(missing).toEqual([])
  })

  it('根入口具名导入改写到 ES 子模块，保留别名与混合 type 导入', () => {
    const source = `import { message, Modal } from 'ant-design-vue'
import { message as uiMessage } from 'ant-design-vue'
import { theme as antdThemeAlgo, type ConfigProviderProps } from 'ant-design-vue'
import type { UploadFile } from 'ant-design-vue'
const later = () => import('ant-design-vue').then(({ Modal }) => Modal)`

    const out = rewriteAntdImports(source)

    expect(out).toContain("import message from 'ant-design-vue/es/message'")
    expect(out).toContain("import Modal from 'ant-design-vue/es/modal'")
    expect(out).toContain("import uiMessage from 'ant-design-vue/es/message'")
    expect(out).toContain("import antdThemeAlgo from 'ant-design-vue/es/theme'")
    expect(out).toContain("import type { ConfigProviderProps } from 'ant-design-vue/es/config-provider'")
    expect(out).toContain("import type { UploadFile } from 'ant-design-vue/es/upload'")
    expect(out).toContain("import('@/antd')")
    expect(out).not.toContain("import('ant-design-vue')")
  })

  it('开发依赖扫描剥离根入口副作用导入，只扫 index.html', () => {
    // 依赖扫描读取 SFC 原始 `import { message } from 'ant-design-vue'` 并追加
    // `import "ant-design-vue"`（不走常规 transform）：必须把根入口改写到 ES 子模块
    // 并剥掉副作用导入，避免 `es/index.js` 把 qrcode 等全量组件拖进开发期预构建。
    const code = rewriteAntdImportsForScan(`import { message } from 'ant-design-vue'
import "ant-design-vue"
const later = () => import('ant-design-vue')`)
    expect(code).toContain("import message from 'ant-design-vue/es/message'")
    expect(code).toContain("import('@/antd')")
    expect(code).not.toMatch(/from ['"]ant-design-vue['"]/)
    expect(code).not.toMatch(/import\s+['"]ant-design-vue['"]/)

    const config = readFileSync(join(process.cwd(), 'vite.config.ts'), 'utf-8')
    expect(config).toContain("entries: ['index.html']")
    expect(config).toContain('neurova:antd-on-demand-scan')
    expect(config).toContain('rewriteAntdImportsForScan')
  })

  it('生产入口不再全量 app.use(Antd)，antd.ts 不再静态引入全量组件', () => {
    const main = readFileSync(join(SRC_ROOT, 'main.ts'), 'utf-8')
    expect(main).not.toMatch(/import\s+Antd\s+from\s+['"]ant-design-vue['"]/)
    expect(main).not.toMatch(/^\s*app\.use\(Antd\)/m)

    const antd = readFileSync(join(SRC_ROOT, 'antd.ts'), 'utf-8')
    expect(antd).not.toMatch(
      /^import\s+.*from\s+['"]ant-design-vue\/es\/(alert|button|table|form|select|upload|date-picker)['"]/m,
    )
    expect(antd).not.toContain('const components = [')
  })
})
