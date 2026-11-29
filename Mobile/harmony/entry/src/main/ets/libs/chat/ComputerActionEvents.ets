/**
 * computer_action 帧解析（HM0，加固批）——桌面操作事件链白名单补缺。
 *
 * 背景：移动 WS 派生的 `computer_action` 帧（PC 端 `_emit_computer_event` 单源
 * 广播）此前不在 WebSocketAdapter.typeToEvent 白名单内，落 default 被"未识别"
 * 静默丢弃——安卓侧已全链路解析成卡，两端能力不对齐（加固方案 §5.0 前置断点）。
 *
 * 本模块收敛解析逻辑（ViewHelper 纯函数、可测），对齐安卓
 * `ToolActionEvents.payloadOf` 的容错三形口径：
 * - `payload` / `data` 包裹键；
 * - 帧本体即载荷（含 `tool` / `needs_host_confirmation` / `needs_credential`）。
 *
 * 消费面（HM0 闭环）：needs_host_confirmation 复用 ActionCardModels 的
 * parseHostConfirmationCard 成 U1 主机确认卡（与 chat:tool_result 路径同卡同源，
 * 避免第二份卡模型）；needs_credential 记 host 供凭据卡批（HM3）消费；
 * 动作流展示卡（摘要/截图）属 HM1 批。
 */
import { HostConfirmationCard, parseHostConfirmationCard } from './ActionCardModels';

/** executed 三值诚实态：后端载荷 `executed` 可能是 boolean 或 "unknown" 字符串 */
export type ExecutedState = 'executed' | 'not_executed' | 'unknown' | '';

/** computer_action 帧解析后的 view-model（UI/卡面只消费这一形状） */
export interface ComputerActionView {
  tool: string;
  success: boolean;
  executed: ExecutedState;
  /** A1：副作用可能已发生（后端显式声明三值——false 也是"确认无副作用"事实） */
  sideEffectPossible: boolean | null;
  /** A2：操作幂等缓存命中（真实执行体未跑） */
  cached: boolean;
  summary: string;
  error: string;
  /** base64 截图（截图类动作携带；HM1 动作卡渲染用） */
  screenshot: string;
  /** U1 主机确认卡（needs_host_confirmation=true 时非 null） */
  hostConfirm: HostConfirmationCard | null;
  /** 凭据请求（needs_credential=true 时非空，HM3 消费） */
  credentialHost: string;
  /** C1-2：暂停位生效中（声明三值；desktop_control 帧恒带布尔） */
  paused: boolean | null;
  /** C1-2：当前控制者（'' = agent / 'user' / 'manual:<uid>'） */
  controller: string;
}

function asString(v: Object | undefined): string {
  return typeof v === 'string' ? v as string : '';
}

function asBool(v: Object | undefined): boolean {
  return v === true;
}

/**
 * computer_action 帧的载荷取法（容错三形，对齐安卓 payloadOf 口径）：
 * `payload` / `data` 包裹键优先，帧本体含桌面动作标志位时即载荷；
 * 都不匹配返回 null（不是桌面动作帧，调用方按普通事件处理）。
 */
export function payloadOf(frame: Record<string, Object>): Record<string, Object> | null {
  // 解包后必须含桌面动作标志位——防止 chat:chunk 等 data 包裹帧误入
  // （安卓 payloadOf 由调用方保证帧类型，这里把判定收进函数内更防呆）
  if (hasActionMarker(frame['payload'] as Object) || frame['tool'] !== undefined ||
    frame['needs_host_confirmation'] !== undefined || frame['needs_credential'] !== undefined) {
    const wrapped = frame['payload'];
    if (wrapped !== undefined && wrapped instanceof Object && !(wrapped instanceof Array)) {
      return wrapped as Record<string, Object>;
    }
    if (frame['tool'] !== undefined || frame['needs_host_confirmation'] !== undefined ||
      frame['needs_credential'] !== undefined) {
      return frame;
    }
  }
  if (hasActionMarker(frame['data'] as Object)) {
    return frame['data'] as Record<string, Object>;
  }
  return null;
}

function hasActionMarker(v: Object | undefined): boolean {
  if (v === undefined || !(v instanceof Object) || v instanceof Array) {
    return false;
  }
  const rec = v as Record<string, Object>;
  return rec['tool'] !== undefined || rec['needs_host_confirmation'] !== undefined ||
    rec['needs_credential'] !== undefined;
}

/** executed 原始值（boolean 或 "unknown"）→ 诚实三态字符串化 */
function parseExecuted(v: Object | undefined): ExecutedState {
  if (v === true) {
    return 'executed';
  }
  if (v === false) {
    return 'not_executed';
  }
  if (typeof v === 'string' && (v as string) === 'unknown') {
    return 'unknown';
  }
  return '';
}

/**
 * computer_action 帧 → view-model。
 * 非 U1 卡帧（needs_host_confirmation 非 true）hostConfirm 为 null——
 * 由调用方决定哪些字段进 UI（HM0 只消费主机确认卡与凭据 host）。
 */
export function parseComputerAction(sessionId: string, frame: Record<string, Object>): ComputerActionView | null {
  const payload = payloadOf(frame);
  if (payload === null) {
    return null;
  }
  const tool = asString(payload['tool']);
  if (tool === '') {
    return null;
  }
  const seRaw = payload['side_effect_possible'];
  const view: ComputerActionView = {
    tool: tool,
    success: payload['success'] !== false,
    executed: parseExecuted(payload['executed']),
    // 声明了才带值（false 也是"确认无副作用"的事实）；缺位 null
    sideEffectPossible: typeof seRaw === 'boolean' ? (seRaw as boolean) : null,
    cached: asBool(payload['cached']),
    summary: asString(payload['summary']),
    error: asString(payload['error']),
    screenshot: asString(payload['screenshot']),
    hostConfirm: parseHostConfirmationCard(payload),
    credentialHost: payload['needs_credential'] === true ? asString(payload['host']) : '',
    paused: typeof payload['paused'] === 'boolean' ? (payload['paused'] as boolean) : null,
    controller: asString(payload['controller']),
  };
  return view;
}
