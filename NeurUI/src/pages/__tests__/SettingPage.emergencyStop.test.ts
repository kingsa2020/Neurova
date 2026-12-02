/**
 * SettingPage — 安全选项卡「桌面紧急停止」卡
 *
 * 验收：
 * - 管理员可见卡（标题/提示/停止与恢复按钮）；
 * - 停止必须两步：首次点击只进入确认态，不调 API；确认后才调
 *   desktopEmergencyStop，并把结果以 message 反馈；
 * - 恢复按钮直接调 desktopEmergencyResume；
 * - 非管理员整页被 admin gate 挡住（卡不渲染）——沿用 SettingPage 既有门。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'

const getSettings = vi.fn()
const updateSettings = vi.fn().mockResolvedValue({})
const emergencyStop = vi.fn()
const emergencyResume = vi.fn()
const messageSuccess = vi.fn()
const messageError = vi.fn()

vi.mock('@/api/modules/settings', () => ({
  getSettings: (...a: unknown[]) => getSettings(...a),
  updateSettings: (...a: unknown[]) => updateSettings(...a),
  clearCache: vi.fn().mockResolvedValue({}),
  getGovernanceSettings: vi.fn().mockRejectedValue(new Error('skip')),
  updateGovernanceSettings: vi.fn().mockResolvedValue({}),
  getAgentLimits: vi.fn().mockRejectedValue(new Error('skip')),
  updateAgentLimits: vi.fn().mockResolvedValue({}),
  getToolOffloadSettings: vi.fn().mockRejectedValue(new Error('skip')),
  updateToolOffloadSettings: vi.fn().mockResolvedValue({}),
  getLlmRetrySettings: vi.fn().mockRejectedValue(new Error('skip')),
  updateLlmRetrySettings: vi.fn().mockResolvedValue({}),
  listSSHCredentials: vi.fn().mockResolvedValue({ data: { hosts: [] } }),
  upsertSSHCredential: vi.fn().mockResolvedValue({}),
  deleteSSHCredential: vi.fn().mockResolvedValue({}),
  getRdpCredential: vi.fn().mockResolvedValue({ data: { configured: false, host: '', port: 8765, token_set: false } }),
  upsertRdpCredential: vi.fn().mockResolvedValue({}),
  deleteRdpCredential: vi.fn().mockResolvedValue({}),
}))
vi.mock('@/api/modules/computer', () => ({
  desktopEmergencyStop: (...a: unknown[]) => emergencyStop(...a),
  desktopEmergencyResume: (...a: unknown[]) => emergencyResume(...a),
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { username: 'admin', role: 'admin' } }) }))
vi.mock('@/stores/app', () => ({ useAppStore: () => ({ isDark: true, toggleTheme: vi.fn(), setLocale: vi.fn() }) }))
vi.mock('@/i18n', () => ({
  supportedLocales: [{ code: 'zh-CN', flag: '🇨🇳', name: '简体中文' }],
  uiCodeForLanguageTag: (tag: string | null) => (tag === 'zh' ? 'zh-CN' : null),
}))
vi.mock('@/api/modules/language', () => ({
  LANGUAGE_SOURCE: { user: 'user', outOfBox: 'out_of_box', builtin: 'builtin' },
  getOutOfBoxLanguageDefault: vi.fn().mockRejectedValue(new Error('skip')),
  setOutOfBoxLanguageDefault: vi.fn().mockResolvedValue({ data: null }),
}))
vi.mock('ant-design-vue', () => ({
  message: {
    success: (...a: unknown[]) => messageSuccess(...a),
    error: (...a: unknown[]) => messageError(...a),
    warning: vi.fn(),
  },
}))

import SettingPage from '../SettingPage.vue'

const messages = {
  system: { settings: '系统设置' },
  common: {
    globalSettingHint: '全局设置', adminOnlyHint: '仅管理员', required: '必填', save: '保存',
    success: '成功', error: '失败', delete: '删除', close: '关闭', confirm: '确认', cancel: '取消',
  },
  settings: {
    general: '常规', generalSettings: '常规设置', appName: '应用名', llm: '模型', llmSettings: '模型设置',
    security: '安全', securitySettings: '安全设置', jwtSecret: 'JWT', jwtExpiry: '过期', minPasswordLength: '长度', requireSpecial: '特殊',
    storage: '存储', storageSettings: '存储设置', mediaStoragePath: '路径', maxUploadSize: '上限', cacheTtl: 'TTL', refreshCache: '清缓存',
    advanced: '高级', advancedSettings: '高级设置', debugMode: '调试', logLevel: '级别', debug: 'd', info: 'i', warning: 'w', error: 'e', enableTelemetry: '遥测',
    maxOutputTokens: '输出', maxOutputTokensHint: 'h', desktopRuntimeMode: '运行', desktopRuntimeModeHint: 'h',
    runtimeFull: '完全', runtimeSandbox: '沙箱', runtimeReview: '审核', runtimeAuto: '自动',
    desktopProviderTitle: '桌面沙箱提供方', desktopProviderHint: '提供方提示',
    desktopProviderNone: '未配置', desktopProviderSandbox: 'Windows 沙箱', desktopProviderRdp: 'RDP 直连',
    desktopEmergencyTitle: '桌面紧急停止',
    desktopEmergencyHint: '仅管理员：暂停本租户全部 Agent 的桌面变更。',
    desktopEmergencyStop: '停止本租户桌面控制',
    desktopEmergencyResume: '恢复 Agent 桌面控制',
    desktopEmergencyConfirm: '确认暂停本租户全部 Agent 的桌面变更？',
    desktopEmergencyStopped: '已停止本租户 Agent 桌面控制',
    desktopEmergencyResumed: '已恢复 Agent 桌面控制',
    sshHostsTitle: 'SSH 远程主机', sshHostsHint: 'h', sshHostsEmpty: '无主机', sshHost: '主机', sshUser: '用户', sshPort: '端口',
    sshAuthType: '认证', sshAuthPassword: '密码', sshAuthKey: '私钥', sshAuthAgent: '系统', sshPrivateKey: '私钥', sshPassword: '密码',
    sshAddHost: '添加主机', sshHostRequired: '请填写主机', sshCredentialRequired: '请填写凭据',
    rdpCredentialsTitle: 'RDP', rdpCredentialsHint: 'h', rdpHost: 'h', rdpPort: 'h', rdpToken: 'h',
    rdpSave: 'h', rdpConfigured: '已配置', rdpNotConfigured: '未配置', rdpClear: 'h',
    rdpHostRequired: 'h', rdpTokenRequired: 'h', rdpAlreadySet: 'h',
    negativeScreen: '负一屏', governanceTitle: '治理', governanceHint: 'h', governanceRsiPhase: 'RSI',
    agentLimitsTitle: '限制', agentLimitsHint: 'h', agentTokenBudget: 'b', agentTokenBudgetHint: 'h', agentMaxRounds: 'r', agentMaxRoundsHint: 'h',
    governancePhase0: '0', governancePhase1: '1', governancePhase2: '2', governancePhase3: '3', governancePhase4: '4', governanceConversationRules: '规则',
    notLoadedSaveBlocked: 'h',
  },
  model: { providers: 'p', active: 'a' },
  agent: { temperature: 't', maxTokens: 'm' },
  theme: { language: 'l', appearance: 'a', dark: 'd', light: 'l' },
  computer: { click: '点击' },
  computerPanel: { title: '面板', empty: '空', clickHint: 'h', actionsTitle: '动作' },
}

const stubs = {
  GlassCard: { props: ['title'], template: '<div class="gc"><h3>{{ title }}</h3><slot /><slot name="footer" /></div>' },
  GlassButton: { props: ['variant', 'size', 'loading'], emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' },
  UiIcon: { template: '<i />' },
  NegativeScreenSettings: { template: '<div />' },
  'a-tabs': { template: '<div><slot /></div>' },
  'a-tab-pane': { props: ['tab'], template: '<div><slot /></div>' },
  'a-form': { template: '<form><slot /></form>' },
  'a-form-item': { props: ['label'], template: '<div class="fi" :data-label="label"><slot /></div>' },
  'a-input': { props: ['value'], template: '<input />' },
  'a-input-password': { props: ['value'], template: '<input type="password" />' },
  'a-textarea': { props: ['value'], template: '<textarea />' },
  'a-input-number': { props: ['value'], template: '<input class="num" />' },
  'a-select': { props: ['value'], template: '<select><slot /></select>' },
  'a-select-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
  'a-switch': { template: '<button />' },
  'a-slider': { template: '<input type="range" />' },
  'a-tag': { template: '<span class="tag"><slot /></span>' },
  'a-spin': { template: '<div><slot /></div>' },
  'a-badge': { template: '<span><slot /></span>' },
}

function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': messages } })
  setActivePinia(createPinia())
  return mount(SettingPage, { global: { plugins: [i18n], stubs } })
}

function buttonByText(wrapper: ReturnType<typeof mountPage>, text: string) {
  return wrapper.findAll('button').find((b) => b.text().includes(text))
}

describe('SettingPage — 桌面紧急停止卡', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    emergencyStop.mockResolvedValue({ data: { paused: true, scope: 'tenant' } })
    emergencyResume.mockResolvedValue({ data: { paused: false, resumed: true } })
    getSettings.mockResolvedValue({ settings: { advanced: {} } })
  })

  it('渲染标题、提示与两个按钮', async () => {
    const wrapper = mountPage()
    await flushPromises()
    expect(wrapper.text()).toContain('桌面紧急停止')
    expect(wrapper.text()).toContain('仅管理员')
    expect(buttonByText(wrapper, '停止本租户桌面控制')).toBeTruthy()
    expect(buttonByText(wrapper, '恢复 Agent 桌面控制')).toBeTruthy()
  })

  it('首次点击只进入确认态，不调 API；确认后才停止', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await buttonByText(wrapper, '停止本租户桌面控制')!.trigger('click')
    expect(emergencyStop).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('确认暂停本租户全部 Agent 的桌面变更？')

    await buttonByText(wrapper, '确认')!.trigger('click')
    await flushPromises()
    expect(emergencyStop).toHaveBeenCalledTimes(1)
    expect(messageSuccess).toHaveBeenCalledWith('已停止本租户 Agent 桌面控制')
    expect(wrapper.text()).not.toContain('确认暂停本租户全部 Agent 的桌面变更？')
  })

  it('取消确认不调 API', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await buttonByText(wrapper, '停止本租户桌面控制')!.trigger('click')
    await buttonByText(wrapper, '取消')!.trigger('click')
    expect(emergencyStop).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('确认暂停本租户全部 Agent 的桌面变更？')
  })

  it('恢复按钮调 desktopEmergencyResume 并反馈', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await buttonByText(wrapper, '恢复 Agent 桌面控制')!.trigger('click')
    await flushPromises()
    expect(emergencyResume).toHaveBeenCalledTimes(1)
    expect(messageSuccess).toHaveBeenCalledWith('已恢复 Agent 桌面控制')
  })
})
