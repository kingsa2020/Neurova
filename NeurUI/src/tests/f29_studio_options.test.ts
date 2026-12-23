/**
 * F-29 Studio 选项/默认值守卫（独立文件，便于红灯阶段与主守卫分开取证）。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import enUS from '@/i18n/locales/en-US'
import {
  STUDIO_GENRE_DEFAULT,
  STUDIO_ASPECT_DEFAULT,
  buildStudioGenreOptions,
  buildStudioAspectOptions,
  studioGenreLabel,
  studioAspectLabel,
} from '@/config/studioOptions'

describe('F-29 Studio 选项/默认值不硬编码中文', () => {
  it('选项值与默认值使用稳定 token，标签按 locale 翻译', () => {
    expect(STUDIO_GENRE_DEFAULT).toBe('urban-revenge')
    expect(STUDIO_ASPECT_DEFAULT).toBe('9:16')
    const genreOptions = buildStudioGenreOptions((k) => k)
    expect(genreOptions.every((o) => /^studio\./.test(o.label))).toBe(true)
    expect(genreOptions.map((o) => o.value)).not.toContain('都市逆袭')
    const aspectOptions = buildStudioAspectOptions((k) => k)
    expect(aspectOptions.every((o) => /^studio\./.test(o.label))).toBe(true)
    expect(aspectOptions.map((o) => o.value)).not.toContain('9:16 竖屏')
    const enT = (k: string) => String((enUS as Record<string, any>).studio?.[k])
    expect(studioGenreLabel(enT, 'war-god-returns')).not.toMatch(/[\u4e00-\u9fff]/)
    expect(studioAspectLabel(enT, '9:16')).not.toMatch(/[\u4e00-\u9fff]/)
  })

  it('StudioPage 源码不再携带中文题材/画幅默认值', () => {
    const src = readFileSync(join(process.cwd(), 'src/pages/aigc/StudioPage.vue'), 'utf-8')
    expect(src).not.toContain('都市逆袭')
    expect(src).not.toContain('9:16 竖屏')
    expect(src).not.toContain('战神归来')
  })
})
