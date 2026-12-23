/**
 * F-29 i18n 硬编码收口守卫：
 * - composables/useStreamTTS 的播报文案随 locale 切换；
 * - ContextUsageIndicator 紧凑数字由 Intl 按 locale 格式化（不写死 亿/万/K）；
 * - channelFields 所有字段标签走 i18n key（t=k 时 label 必须仍是 key）；
 * - Studio 选项默认值不再携带中文，标签走 locale；
 * - AgentComputerPage / CanvasDesignerPage 不再写死文案或中文协议值。
 */
import { describe, expect, it, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import i18n from '@/i18n'
import zhCN from '@/i18n/locales/zh-CN'
import enUS from '@/i18n/locales/en-US'
import { buildCommonFields, buildChannelFieldsMap } from '@/config/channelFields'
import {
  prepareSpeechText,
  requireNonEmptyAudioBlob,
  toolAnnouncementText,
} from '@/composables/useStreamTTS'
import ContextUsageIndicator from '@/components/chat/ContextUsageIndicator.vue'

type FlatMessages = Record<string, unknown>

function flatten(obj: FlatMessages, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      Object.assign(out, flatten(v as FlatMessages, key))
    } else {
      out[key] = String(v)
    }
  }
  return out
}

const zhFlat = flatten(zhCN as FlatMessages)

describe('F-29 useStreamTTS locale switching', () => {
  beforeEach(() => {
    ;(i18n.global.locale as unknown as { value: string }).value = 'zh-CN'
  })
  afterEach(() => {
    ;(i18n.global.locale as unknown as { value: string }).value = 'zh-CN'
  })

  it('en-US 下代码/图片/视频/网址播报提示切换为英文', () => {
    ;(i18n.global.locale as unknown as { value: string }).value = 'en-US'
    expect(prepareSpeechText('看 `x`')).toContain('The following is code.')
    expect(prepareSpeechText('![diagram](https://x.com/a.png)')).toContain('The following is an image: diagram.')
    expect(prepareSpeechText('![](https://x.com/b.png)')).toContain('The following is an image.')
    expect(prepareSpeechText('https://cdn.x.com/demo.mp4')).toContain('The following is a video.')
    expect(prepareSpeechText('https://x.com/doc')).toContain('The following is a link.')
  })

  it('en-US 下工具播报与空音频错误改用英文', () => {
    ;(i18n.global.locale as unknown as { value: string }).value = 'en-US'
    expect(toolAnnouncementText('computer_shell')).toBe('Running command, please wait')
    expect(toolAnnouncementText('web_search')).toBe('Using tool, please wait')
    expect(() => requireNonEmptyAudioBlob(new Blob([]))).toThrow(/empty audio/i)
  })

  it('zh-CN 下保留既有中文播报契约', () => {
    expect(prepareSpeechText('看 `x`')).toContain('以下是代码。')
    expect(toolAnnouncementText('computer_shell')).toBe('正在执行命令，请稍等')
  })
})

describe('F-29 ContextUsageIndicator 数字单位按 locale', () => {
  it('en-US 使用 Intl 紧凑单位（124K），不再固定中文万/亿', () => {
    const enI18n = createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': enUS } })
    const wrapper = mount(ContextUsageIndicator, {
      props: {
        usage: { prompt: 124000, completion: 0, total: 124000 },
        contextWindow: 1_000_000,
      },
      global: { plugins: [enI18n] },
    })
    expect(wrapper.find('.nr-ctx-usage-text').text()).toBe('124K')
  })
})

describe('F-29 channelFields 标签全部走 i18n', () => {
  const t = (k: string) => k

  it('公共字段与全部渠道字段标签都解析为 locale key 且 key 在 zh-CN 中存在', () => {
    const allFields = [...buildCommonFields(t), ...Object.values(buildChannelFieldsMap(t)).flat()]
    const bad: string[] = []
    for (const field of allFields) {
      if (!/^[a-z][A-Za-z0-9]*\.[A-Za-z0-9]+$/.test(field.label)) {
        bad.push(`${field.key} label=${field.label}`)
      } else if (!(field.label in zhFlat)) {
        bad.push(`${field.key} 缺少 locale key=${field.label}`)
      }
      for (const opt of field.options ?? []) {
        if (!(opt.label in zhFlat)) bad.push(`${field.key} option 缺少 locale key=${opt.label}`)
      }
    }
    expect(bad).toEqual([])
  })
})

describe('F-29 AgentComputer / CanvasDesigner 文案与协议值', () => {
  it('AgentComputerPage 坐标提示走 i18n key', () => {
    const src = readFileSync(join(process.cwd(), 'src/pages/AgentComputerPage.vue'), 'utf-8')
    expect(src).toContain("t('computer.clickCoords'")
    expect(src).not.toContain('Click: (')
  })

  it('CanvasDesignerPage 不再硬编码中文定向/目标协议值', () => {
    const src = readFileSync(
      join(process.cwd(), 'src/modules/collaboration/CanvasDesignerPage.vue'),
      'utf-8',
    )
    for (const zh of ['自动定向', '手动定向', '人群定向', '关键词定向', '转化', '点击', '曝光', '加购']) {
      expect(src).not.toContain(`'${zh}'`)
    }
  })
})
