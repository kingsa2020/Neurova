/**
 * 创作专区题材/画幅选项单一来源。
 *
 * 协议值用稳定英文 token（新建项目写入这些值，后端按字符串保存）；展示文案
 * 通过 locale key 翻译。历史数据里的中文值不在已知 token 表内时原样回显，
 * 避免迁移前项目显示空白。
 */
export interface StudioOption {
  value: string
  label: string
}

type Translate = (key: string) => string

const GENRE_OPTIONS: ReadonlyArray<readonly [value: string, key: string]> = [
  ['urban-revenge', 'studio.genreUrbanRevenge'],
  ['sweet-romance', 'studio.genreSweetRomance'],
  ['suspense-thriller', 'studio.genreSuspenseThriller'],
  ['costume-power', 'studio.genreCostumePower'],
  ['war-god-returns', 'studio.genreWarGodReturns'],
]

const ASPECT_OPTIONS: ReadonlyArray<readonly [value: string, key: string]> = [
  ['9:16', 'studio.aspectPortrait'],
  ['16:9', 'studio.aspectLandscape'],
  ['1:1', 'studio.aspectSquare'],
]

const GENRE_KEYS = new Map(GENRE_OPTIONS.map(([value, key]) => [value, key]))
const ASPECT_KEYS = new Map(ASPECT_OPTIONS.map(([value, key]) => [value, key]))

export const STUDIO_GENRE_DEFAULT = GENRE_OPTIONS[0][0]
export const STUDIO_ASPECT_DEFAULT = ASPECT_OPTIONS[0][0]

export function buildStudioGenreOptions(t: Translate): StudioOption[] {
  return GENRE_OPTIONS.map(([value, key]) => ({ value, label: t(key) }))
}

export function buildStudioAspectOptions(t: Translate): StudioOption[] {
  return ASPECT_OPTIONS.map(([value, key]) => ({ value, label: t(key) }))
}

export function studioGenreLabel(t: Translate, value: string): string {
  const key = GENRE_KEYS.get(value)
  return key ? t(key) : value
}

export function studioAspectLabel(t: Translate, value: string): string {
  const key = ASPECT_KEYS.get(value)
  return key ? t(key) : value
}
