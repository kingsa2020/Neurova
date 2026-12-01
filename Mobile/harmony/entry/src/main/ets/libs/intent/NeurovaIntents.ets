/**
 * Neurova 意图注册表（2026-12-01 HM-A，§8.5 鸿蒙生态接入小艺的先行卡）。
 *
 * 分层：纯逻辑（意图元数据/参数校验/关键字匹配）Node 直跑可测；
 * 装饰器声明与执行器在 EntryAbility（@kit.AbilityKit 框架胶水，真机档）。
 *
 * 三意图（对齐实施方案 §8.5）：问智星（对话问答）/ 记到智星（记忆写入）/
 * 查智星记忆（记忆检索）——小艺结构化调起时直达后端，不经任何 UI 交互。
 *
 * 纪律：
 * - 意图执行依赖登录态——未登录时诚实返回结构化拒绝（intent_unauthenticated），
 *   不静默成功；
 * - 对话问答复用后端 /v1/chat（非流式形态），记/查走 /v1/memory/*；
 * - 注册表封闭：意图名与关键字在此单源，装饰器与文档读同一份。
 */

/** 意图登记表（单源：装饰器/文档/校验共用） */
export interface NeurovaIntentMeta {
  intentName: string;
  domain: string;
  intentVersion: string;
  displayName: string;
  displayDescription: string;
  llmDescription: string;
  keywords: string[];
  /** 参数 schema（JSON Schema 子集，约束 LLM 填参） */
  parameters: Record<string, Object>;
}

export const NEUROVA_INTENTS: NeurovaIntentMeta[] = [
  {
    intentName: 'AskNeurova',
    domain: 'NeurovaDomain',
    intentVersion: '1.0.0',
    displayName: '问智星',
    displayDescription: '向智星 AI 助手提问并获取回答',
    llmDescription: '用户想问智星一个问题时使用：把问题文本传入，返回智星的回答',
    keywords: ['问智星', '问问智星', '智星回答', 'AskNeurova'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': {
        'question': { 'type': 'string', 'description': '用户的问题' },
      },
      'required': ['question'],
    },
  },
  {
    intentName: 'SaveToNeurova',
    domain: 'NeurovaDomain',
    intentVersion: '1.0.0',
    displayName: '记到智星',
    displayDescription: '把一条信息存入智星记忆',
    llmDescription: '用户想让智星记住某条信息时使用：把内容文本传入，返回保存结果',
    keywords: ['记到智星', '让智星记住', '智星记一下', 'SaveToNeurova'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': {
        'content': { 'type': 'string', 'description': '要记住的内容' },
      },
      'required': ['content'],
    },
  },
  {
    intentName: 'SearchNeurovaMemory',
    domain: 'NeurovaDomain',
    intentVersion: '1.0.0',
    displayName: '查智星记忆',
    displayDescription: '在智星记忆中检索信息',
    llmDescription: '用户想查智星记得什么时使用：把检索词传入，返回相关记忆列表',
    keywords: ['查智星记忆', '智星记得', '查记忆', 'SearchNeurovaMemory'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': {
        'query': { 'type': 'string', 'description': '检索词' },
      },
      'required': ['query'],
    },
  },
];

/** 按意图名取元数据；未注册返回 null（诚实拒绝，不猜） */
export function intentMeta(intentName: string): NeurovaIntentMeta | null {
  for (const meta of NEUROVA_INTENTS) {
    if (meta.intentName === intentName) {
      return meta;
    }
  }
  return null;
}

/**
 * 参数校验：按注册的 parameters.required 检查必填字段；
 * 必填缺失返回 missing_param（诚实失败面），全过返回 null。
 */
export function validateIntentParams(intentName: string, params: Record<string, Object>): string | null {
  const meta = intentMeta(intentName);
  if (meta === null) {
    return 'unknown_intent';
  }
  const schema = meta.parameters as Record<string, Object>;
  const required = schema['required'] as string[];
  if (required === undefined) {
    return null;
  }
  for (const field of required) {
    const value = params[field];
    if (value === undefined || value === null || String(value).length === 0) {
      return `missing_param:${field}`;
    }
  }
  return null;
}

/** 关键字匹配（意图发现入口：用户话语命中的意图名，用于路由与文档对账） */
export function matchIntentByKeyword(utterance: string): string | null {
  const text = utterance.toLowerCase();
  for (const meta of NEUROVA_INTENTS) {
    for (const keyword of meta.keywords) {
      if (text.indexOf(keyword.toLowerCase()) >= 0) {
        return meta.intentName;
      }
    }
  }
  return null;
}

/** 意图执行结果的统一回执（结构化，小艺可读） */
export interface IntentResult {
  intentName: string;
  status: 'ok' | 'error';
  answer: string;
  data?: Record<string, Object>;
}

/** 未登录统一拒绝回执 */
export function unauthenticatedResult(intentName: string): IntentResult {
  return {
    intentName,
    status: 'error',
    answer: '请先在 Neurova 应用中登录后再使用此意图',
  };
}