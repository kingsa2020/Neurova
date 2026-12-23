/**
 * 渠道配置共享定义（2026-09-13 agent 隔离 Phase C）
 *
 * 从 ChannelIntegrationPage 抽出：字段表（公共 + 各平台独有）、卡片目录、
 * 插件渠道 schema 转换——供系统渠道管理页与 Agent 渠道页共用，
 * 两页字段语义单一来源（agent 维度下同一平台各 agent 各配各的）。
 */

export interface FieldSchema {
  key: string
  label: string
  type: 'text' | 'password' | 'number' | 'toggle' | 'select'
  required?: boolean
  placeholder?: string
  defaultValue?: unknown
  options?: { value: string; label: string }[]
  inputType?: string
}

export interface ChannelCatalogItem {
  name: string
  icon: string
  iconSrc?: string
  type: string
  enabled: boolean
  color: string
  channelKey: string
  backendType: string
  connected: boolean
  status?: 'connected' | 'disconnected' | 'not_supported'
  transportConnected?: boolean
  inboundReason?: string
}

type T = (key: string) => string

/** 公共配置字段（所有渠道一致，存 extra） */
export function buildCommonFields(t: T): FieldSchema[] {
  return [
    { key: 'bot_prefix', label: t('channel.botPrefixLabel'), type: 'text', placeholder: '@bot', defaultValue: '@bot' },
    { key: 'show_tool_messages', label: t('nav.showToolMessages'), type: 'toggle', defaultValue: false },
    { key: 'show_thinking', label: t('nav.showThinking'), type: 'toggle', defaultValue: false },
    { key: 'stream_mode', label: t('nav.streamMode'), type: 'toggle', defaultValue: true },
    { key: 'private_chat_strategy', label: t('nav.privateChatStrategy'), type: 'select', defaultValue: 'open', options: [
      { value: 'open', label: t('nav.open') }, { value: 'closed', label: t('nav.closed') }, { value: 'whitelist', label: t('nav.whitelist') },
    ] },
    { key: 'group_chat_strategy', label: t('nav.groupChatStrategy'), type: 'select', defaultValue: 'open', options: [
      { value: 'open', label: t('nav.open') }, { value: 'closed', label: t('nav.closed') }, { value: 'whitelist', label: t('nav.whitelist') },
    ] },
    { key: 'require_mention', label: t('nav.requireMention'), type: 'toggle', defaultValue: false },
  ]
}

/** 公共字段 keys（save 时同样进 extra——修复原"公共字段被静默丢弃"缺陷） */
export const COMMON_FIELD_KEYS = [
  'bot_prefix', 'show_tool_messages', 'show_thinking', 'stream_mode',
  'private_chat_strategy', 'group_chat_strategy', 'require_mention',
]

/** 各平台独有字段表（key=channelKey；imessage 后端适配器未实现故无表） */
export function buildChannelFieldsMap(t: T): Record<string, FieldSchema[]> {
  return {
    xiaoyi: [
      { key: 'access_key', label: t('channel.fieldAccessKey'), type: 'text', required: true },
      { key: 'secret_key', label: t('channel.fieldSecretKey'), type: 'password', required: true },
      { key: 'agent_id', label: t('channel.fieldAgentId'), type: 'text', required: true },
      { key: 'ws_url', label: t('channel.fieldWebSocketUrl'), type: 'text', placeholder: 'wss://hag.cloud.huawei.com/openclaw/v1/ws/link' },
    ],
    dingtalk: [
      // 键对齐官方语义：钉钉 Client ID == AppKey（后端 _promote_qp_credentials 双键兼容）
      { key: 'app_id', label: t('channel.fieldClientId'), type: 'text', required: true, placeholder: t('nav.dingtalkAppKey') },
      { key: 'app_secret', label: t('channel.fieldClientSecret'), type: 'password', required: true, placeholder: t('nav.dingtalkAppSecret') },
      { key: 'use_stream', label: t('nav.streamMode'), type: 'toggle', defaultValue: true },
      { key: 'message_type', label: t('channel.fieldMessageType'), type: 'select', defaultValue: 'text', options: [
        { value: 'text', label: t('channel.fieldText') }, { value: 'markdown', label: t('channel.fieldMarkdown') },
      ] },
      { key: 'robot_code', label: t('channel.fieldRobotCode'), type: 'text', placeholder: t('channel.defaultSameAsClientId') },
      { key: 'endpoint', label: t('channel.fieldApiEndpoint'), type: 'text', placeholder: 'https://api.dingtalk.com' },
      { key: 'share_session_in_group', label: t('nav.groupShareSession'), type: 'toggle', defaultValue: true },
    ],
    feishu: [
      { key: 'app_id', label: t('channel.fieldAppId'), type: 'text', required: true },
      { key: 'app_secret', label: t('channel.fieldAppSecret'), type: 'password', required: true },
      { key: 'encrypt_key', label: t('channel.fieldEncryptKey'), type: 'password' },
      { key: 'verification_token', label: t('channel.fieldVerificationToken'), type: 'password' },
      { key: 'domain', label: t('nav.region'), type: 'select', defaultValue: 'feishu', options: [
        { value: 'feishu', label: t('nav.feishuChina') }, { value: 'lark', label: t('nav.larkInternational') },
      ] },
      { key: 'share_session_in_group', label: t('nav.groupShareSession'), type: 'toggle', defaultValue: true },
    ],
    discord: [
      { key: 'bot_token', label: t('channel.fieldBotToken'), type: 'password', required: true },
      { key: 'http_proxy', label: t('channel.fieldHttpProxy'), type: 'text', placeholder: 'http://127.0.0.1:7890' },
      { key: 'http_proxy_auth', label: t('channel.fieldHttpProxyAuth'), type: 'text', placeholder: 'user:pass' },
      { key: 'receive_bot_messages', label: t('nav.receiveBotMessages'), type: 'toggle', defaultValue: false },
    ],
    telegram: [
      { key: 'bot_token', label: t('channel.fieldBotToken'), type: 'password', required: true, placeholder: '123456:ABC-DEF...' },
      { key: 'http_proxy', label: t('channel.fieldHttpProxy'), type: 'text', placeholder: 'http://127.0.0.1:7890' },
      { key: 'http_proxy_auth', label: t('channel.fieldHttpProxyAuth'), type: 'text' },
      { key: 'show_typing', label: t('channel.fieldShowTyping'), type: 'toggle', defaultValue: true },
      { key: 'share_session_in_group', label: t('nav.groupShareSession'), type: 'toggle', defaultValue: true },
    ],
    qq: [
      { key: 'app_id', label: t('channel.fieldAppId'), type: 'text', required: true },
      { key: 'client_secret', label: t('channel.fieldClientSecret'), type: 'password', required: true },
    ],
    wechat: [
      // iLink 语义：bot_token 由扫码授权取得并自动回填，不要求手填；
      // 端到端收发由 wechat_ilink.WechatILinkAdapter 真实协议接管
      { key: 'bot_token', label: t('channel.fieldBotToken'), type: 'password' },
      { key: 'base_url', label: t('channel.fieldIlinkBaseUrl'), type: 'text', placeholder: 'https://ilinkai.weixin.qq.com' },
      { key: 'token_file', label: t('nav.tokenFile'), type: 'text', placeholder: '~/.Neurova/weixin_bot_token' },
      { key: 'media_directory', label: t('nav.mediaDirectory'), type: 'text', placeholder: './media' },
    ],
    wecom: [
      // mode=aibot：智能机器人 WebSocket 长连接（BotID+Secret，无需公网回调，官方 101039）
      // mode=enterprise：企业自建应用（corpid+agentid+HTTP 回调）
      { key: 'mode', label: t('channel.wecomMode'), type: 'select', defaultValue: 'aibot', options: [
        { value: 'aibot', label: t('channel.wecomModeAibot') }, { value: 'enterprise', label: t('channel.wecomModeEnterprise') },
      ] },
      { key: 'app_id', label: t('channel.fieldBotIdCorpId'), type: 'text', required: true },
      { key: 'app_secret', label: t('channel.fieldSecret'), type: 'password', required: true },
      { key: 'agentid', label: t('channel.fieldAgentIdEnterprise'), type: 'text' },
      { key: 'ws_url', label: t('channel.fieldWebSocketUrl'), type: 'text', placeholder: 'wss://openws.work.weixin.qq.com' },
      { key: 'media_directory', label: t('nav.mediaDirectory'), type: 'text', placeholder: './media' },
      { key: 'share_session_in_group', label: t('nav.groupShareSession'), type: 'toggle', defaultValue: true },
    ],
    yuanbao: [
      { key: 'app_id', label: t('channel.fieldAppId'), type: 'text', required: true },
      { key: 'app_secret', label: t('channel.fieldAppSecret'), type: 'password', required: true },
      { key: 'api_domain', label: t('channel.fieldApiDomain'), type: 'text', placeholder: 'https://api.yuanbao.com' },
      { key: 'media_directory', label: t('nav.mediaDirectory'), type: 'text', placeholder: './media' },
    ],
    matrix: [
      { key: 'homeserver_url', label: t('channel.fieldHomeserverUrl'), type: 'text', required: true, placeholder: 'https://matrix.org' },
      { key: 'user_id', label: t('channel.fieldUserId'), type: 'text', required: true, placeholder: '@bot:matrix.org' },
      { key: 'access_token', label: t('channel.fieldAccessToken'), type: 'password', required: true },
      { key: 'device_name', label: t('channel.fieldDeviceName'), type: 'text', placeholder: 'Neurova' },
      { key: 'disable_dm', label: t('nav.disableDm'), type: 'toggle', defaultValue: false },
      { key: 'disable_group', label: t('nav.disableGroup'), type: 'toggle', defaultValue: false },
    ],
    sip: [
      { key: 'sip_mode', label: t('channel.fieldSipMode'), type: 'select', defaultValue: 'dev', options: [
        { value: 'dev', label: t('channel.fieldDevelopmentPyvoip') }, { value: 'production', label: t('channel.fieldProductionLivekit') },
      ] },
      { key: 'sip_server', label: t('channel.fieldSipServer'), type: 'text' },
      { key: 'sip_username', label: t('channel.fieldSipUsername'), type: 'text', required: true },
      { key: 'sip_password', label: t('channel.fieldSipPassword'), type: 'password', required: true },
      { key: 'sip_port', label: t('channel.fieldSipPort'), type: 'number', defaultValue: 5061 },
      { key: 'transport_protocol', label: t('channel.fieldTransportProtocol'), type: 'select', defaultValue: 'UDP', options: [
        { value: 'UDP', label: t('channel.fieldUdp') }, { value: 'TCP', label: t('channel.fieldTcp') }, { value: 'TLS', label: t('channel.fieldTls') },
      ] },
      { key: 'dashscope_api_key', label: t('channel.fieldDashscopeApiKey'), type: 'password' },
      { key: 'tts_provider', label: t('channel.fieldTtsProvider'), type: 'text' },
      { key: 'tts_language', label: t('channel.fieldTtsLanguage'), type: 'text', placeholder: 'zh-CN' },
      { key: 'stt_provider', label: t('channel.fieldSttProvider'), type: 'text' },
    ],
    mattermost: [
      { key: 'mattermost_url', label: t('channel.fieldMattermostUrl'), type: 'text', required: true, placeholder: 'https://mattermost.example.com' },
      { key: 'bot_token', label: t('channel.fieldBotToken'), type: 'password', required: true },
      { key: 'media_directory', label: t('ui.mediaFileDir'), type: 'text', placeholder: './media' },
      { key: 'show_typing', label: t('channel.fieldShowTyping'), type: 'toggle', defaultValue: true },
      { key: 'thread_follow_without_mention', label: t('channel.fieldThreadFollowWithoutMention'), type: 'toggle', defaultValue: false },
    ],
    mqtt: [
      { key: 'host', label: t('channel.fieldMqttHost'), type: 'text', defaultValue: '127.0.0.1' },
      { key: 'port', label: t('channel.fieldPort'), type: 'number', defaultValue: 1883 },
      { key: 'username', label: t('channel.fieldUsername'), type: 'text' },
      { key: 'password', label: t('channel.fieldPassword'), type: 'password' },
      { key: 'subscribe_topic', label: t('channel.fieldSubscribeTopic'), type: 'text', placeholder: 'server/+/up' },
    ],
    twilio: [
      { key: 'app_id', label: t('channel.fieldAccountSid'), type: 'text', required: true },
      { key: 'app_secret', label: t('channel.fieldAuthToken'), type: 'password', required: true },
      { key: 'from_number', label: t('channel.fieldPhoneNumber'), type: 'text', required: true, placeholder: '+1234567890' },
    ],
    onebot: [
      { key: 'access_token', label: t('channel.fieldAccessToken'), type: 'password', required: true },
      { key: 'http_api_url', label: t('channel.fieldHttpApiUrl'), type: 'text', defaultValue: 'http://127.0.0.1:3000' },
      { key: 'ws_api_url', label: t('channel.fieldWsApiUrl'), type: 'text', defaultValue: 'ws://127.0.0.1:3001' },
      { key: 'media_directory', label: t('nav.mediaDirectory'), type: 'text', placeholder: './media' },
    ],
  }
}

/** 渠道卡片目录（两页共用；enabled/connected 由加载后按 agent 视图回填） */
export function buildChannelCatalog(t: T): ChannelCatalogItem[] {
  return [
    { name: 'Console', icon: '🖥', type: 'builtin', enabled: true, color: '#6366f1', channelKey: 'console', backendType: 'api', connected: false },
    { name: t('ui.chXiaoyi'), icon: '', iconSrc: 'https://gw.alicdn.com/imgextra/i1/O1CN01EPS9Z81OKhIEcwpCd_!!6000000001687-2-tps-476-476.png', type: 'builtin', enabled: false, color: '#ec4899', channelKey: 'xiaoyi', backendType: 'xiaoyi', connected: false },
    { name: t('ui.chDingtalk'), icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i1/O1CN01w5mzV01tFtE37wkJI_!!6000000005873-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#2563eb', channelKey: 'dingtalk', backendType: 'dingtalk', connected: false },
    { name: t('ui.chFeishu'), icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i4/O1CN01wCpTM41LOPeyP7wKc_!!6000000001289-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#7c3aed', channelKey: 'feishu', backendType: 'feishu', connected: false },
    { name: 'Discord', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i2/O1CN01OsQiMO1ZYrJXp3TmX_!!6000000003207-2-tps-42-48.png', type: 'builtin', enabled: false, color: '#5865f2', channelKey: 'discord', backendType: 'discord', connected: false },
    { name: 'Telegram', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i4/O1CN013VVoKf1jsgcNn40KA_!!6000000004604-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#0088cc', channelKey: 'telegram', backendType: 'telegram', connected: false },
    { name: 'QQ', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i3/O1CN01ApVkC91JeKBkQfgj9_!!6000000001053-2-tps-41-48.png', type: 'builtin', enabled: false, color: '#e62117', channelKey: 'qq', backendType: 'qq', connected: false },
    { name: t('ui.chWechat'), icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i2/O1CN01ikAjLG1jhh721iEUc_!!6000000004580-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#07c160', channelKey: 'wechat', backendType: 'wechat', connected: false },
    { name: t('ui.chWecom'), icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i2/O1CN01oWpOyx1TPnmnrzxlq_!!6000000002375-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#3370ff', channelKey: 'wecom', backendType: 'wecom', connected: false },
    { name: t('ui.chYuanbao'), icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i4/O1CN0164yBmJ1a2AftSglge_!!6000000003271-2-tps-225-225.png', type: 'builtin', enabled: false, color: '#f59e0b', channelKey: 'yuanbao', backendType: 'yuanbao', connected: false },
    { name: 'Matrix', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i3/O1CN01YfEzZu1DWdqgAdqtu_!!6000000000224-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#0dbd8b', channelKey: 'matrix', backendType: 'matrix', connected: false },
    { name: 'SIP', icon: '', iconSrc: 'https://gw.alicdn.com/imgextra/i1/O1CN016SJ9AO1SpA6L3j0KH_!!6000000002295-2-tps-400-400.png', type: 'builtin', enabled: false, color: '#64748b', channelKey: 'sip', backendType: 'sip', connected: false },
    { name: 'Mattermost', icon: '', iconSrc: 'https://gw.alicdn.com/imgextra/i2/O1CN01A2bvSh1eVig4fDBEF_!!6000000003877-2-tps-400-400.png', type: 'builtin', enabled: false, color: '#0058cc', channelKey: 'mattermost', backendType: 'mattermost', connected: false },
    { name: 'MQTT', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i4/O1CN014ALZcD1iBnv2GeYdE_!!6000000004375-2-tps-64-64.png', type: 'builtin', enabled: false, color: '#667f80', channelKey: 'mqtt', backendType: 'mqtt', connected: false },
    { name: 'Twilio', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i2/O1CN01nwY8ZK1eY0etBKDWb_!!6000000003882-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#f22f46', channelKey: 'twilio', backendType: 'voice', connected: false },
    { name: 'OneBot', icon: '', iconSrc: 'https://gw.alicdn.com/imgextra/i3/O1CN01xqM0EN1oKrRiAFX3K_!!6000000005207-2-tps-400-400.png', type: 'builtin', enabled: false, color: '#10b981', channelKey: 'onebot', backendType: 'qqbot', connected: false },
    { name: 'iMessage', icon: '', iconSrc: 'https://img.alicdn.com/imgextra/i4/O1CN01QtLiI31uAgL02USNH_!!6000000005997-2-tps-48-48.png', type: 'builtin', enabled: false, color: '#34aadc', channelKey: 'imessage', backendType: 'imessage', connected: false },
  ]
}

/** 插件渠道动态 schema → 页面字段形态（secret→password、bool→toggle、int→number） */
export function pluginSchemaToFields(
  fields: { key: string; label?: string; type: string; required?: boolean; default?: unknown; placeholder?: string }[],
): FieldSchema[] {
  return fields.map((f) => ({
    key: f.key,
    label: f.label || f.key,
    type: f.type === 'secret' ? 'password' : f.type === 'bool' ? 'toggle' : f.type === 'int' ? 'number' : (f.type as FieldSchema['type']),
    required: f.required,
    defaultValue: f.default,
    placeholder: f.placeholder,
  }))
}

// ---------------------------------------------------------------------------
// 扫码授权渠道元数据（对齐后端 neurova/channels/qrcode_auth.QRCODE_AUTH_HANDLERS）
// wecom 暂不接线：NV wecom=企业应用
// (corpid/agentid)，不同协议（假映射=表面抹除），登记为协议移植后续项。
// ---------------------------------------------------------------------------

export interface QrcodeChannelMeta {
  /** 后端 handler 键 */
  channel: string
  /** 判定成功的 status（多数 success；wechat iLink 为 confirmed） */
  successStatus: string
  /** 成功时须非空的凭据键 */
  successCredentialKey: string
  pollInterval?: number
  pollTimeout?: number
  maxPollCount?: number
  /** 凭据键 → 表单字段键（自动回填映射） */
  credentialToForm: Record<string, string>
  /** 表单字段 → 二维码 API query 参数（如 feishu domain / wechat base_url） */
  paramsFromForm?: string[]
}

export const QRCODE_CHANNELS: Record<string, QrcodeChannelMeta> = {
  dingtalk: {
    channel: 'dingtalk', successStatus: 'success', successCredentialKey: 'client_id', pollInterval: 5000,
    credentialToForm: { client_id: 'app_id', client_secret: 'app_secret' },
  },
  feishu: {
    channel: 'feishu', successStatus: 'success', successCredentialKey: 'app_id', pollInterval: 2000,
    credentialToForm: { app_id: 'app_id', app_secret: 'app_secret' },
    paramsFromForm: ['domain'],
  },
  qq: {
    channel: 'qq', successStatus: 'success', successCredentialKey: 'app_id', pollInterval: 2000,
    pollTimeout: 300000, maxPollCount: 180,
    credentialToForm: { app_id: 'app_id', client_secret: 'client_secret' },
  },
  wechat: {
    channel: 'wechat', successStatus: 'confirmed', successCredentialKey: 'bot_token', pollInterval: 2000,
    credentialToForm: { bot_token: 'bot_token', base_url: 'base_url' },
    paramsFromForm: ['base_url'],
  },
  wecom: {
    // 智能机器人扫码授权：回 bot_id/secret → 填 Bot ID(app_id)/Secret(app_secret)
    channel: 'wecom', successStatus: 'success', successCredentialKey: 'bot_id', pollInterval: 3000,
    credentialToForm: { bot_id: 'app_id', secret: 'app_secret' },
  },
}
