/**
 * NeurovaAgentCard - 智能体名片与任务协议（2026-12-01 HM-B，§8.6 纯逻辑层）
 *
 * 分层：本文件零 @kit 导入（Node 直跑可测）；NeurovaAgentExtensionAbility
 * （AgentExtensionAbility 胶水，API 24+）真机档。
 *
 * 事实源（OpenHarmony 官方文档逐条核验，见实施方案 §8.5/§8.6）：
 * - AgentCard 名片由开发者在 agent_config.json 配置，结构 A2A 同构
 *   （agentId/name/skills/defaultInputModes/defaultOutputModes）；
 * - 宿主（小艺）经 agentManager 发现/连接（系统接口），三方只能当 Server；
 * - onData(proxy, data: string) 收宿主任务，proxy.sendData(string) 回执。
 *
 * 协议：宿主任务 = JSON {"intentName","params"}；回执 = IntentResult JSON。
 * skills 与 HM-A 意图注册表单源（NEUROVA_INTENTS），不造第二份能力清单。
 *
 * 静态名片配置（HM-B，2026-12-01 §8.6）：
 * - 一个 Agent = 一个 AgentExtensionAbility 实例（官方 AgentCard 契约）；
 * - profile 资源 agent_config.json 是 buildAgentCard 的序列化形态（R6：本文件
 *   为事实源），改一处必改另一处；该资源按严格 JSON 解析，**禁止**写注释。
 *   Node 判据（test/node/NeurovaAgentCard.test.ets）钉住严格 JSON 可解析且与
 *   buildAgentCard（去掉宿主注入的 bundleName）同形。
 */

import { NEUROVA_INTENTS } from '../intent/NeurovaIntents';
import type { IntentResult } from '../intent/NeurovaIntents';

/** AgentCard 形状（与官方 AgentCard 文档字段对齐的子集） */
export interface NeurovaAgentSkill {
  name: string;
  description: string;
  inputModes: string[];
  outputModes: string[];
}

/** 生成 AgentCard 配置对象（agent_config.json 内容源） */
export function buildAgentCard(bundleName: string): Record<string, Object> {
  const skills: NeurovaAgentSkill[] = [];
  for (const intent of NEUROVA_INTENTS) {
    skills.push({
      name: intent.intentName,
      description: intent.llmDescription,
      inputModes: ['text/plain', 'application/json'],
      outputModes: ['text/plain', 'application/json'],
    });
  }
  const card: Record<string, Object> = {
    'agentId': 'neurova-agent',
    'name': 'Neurova',
    'description': '智星 AI 助手：问答、记忆存取（问智星/记到智星/查智星记忆）',
    'version': '1.0.0',
    'provider': { 'organization': 'Neurova', 'url': 'https://neurova.top' },
    'defaultInputModes': ['text/plain', 'application/json'],
    'defaultOutputModes': ['text/plain', 'application/json'],
    'skills': skills,
    'bundleName': bundleName,
  };
  return card;
}

/** 宿主任务（onData 收到的 JSON 载荷） */
export interface AgentTask {
  intentName: string;
  params: Record<string, Object>;
}

/**
 * 解析宿主任务：坏 JSON / 缺 intentName 一律判 null（诚实拒绝，不猜）；
 * params 缺省为空对象（意图侧参数校验兜底）。
 */
export function parseAgentTask(data: string): AgentTask | null {
  let parsed: Record<string, Object>;
  try {
    const value: Object = JSON.parse(data);
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
      return null;
    }
    parsed = value as Record<string, Object>;
  } catch (_e) {
    return null;
  }
  const intentName = parsed['intentName'];
  if (intentName === undefined || intentName === null || String(intentName).length === 0) {
    return null;
  }
  let params: Record<string, Object> = {};
  const rawParams = parsed['params'];
  if (rawParams !== undefined && rawParams !== null && typeof rawParams === 'object' && !Array.isArray(rawParams)) {
    params = rawParams as Record<string, Object>;
  }
  return { intentName: String(intentName), params };
}

/** 回执：IntentResult → JSON 字符串（proxy.sendData 直发） */
export function buildAgentReply(result: IntentResult): string {
  return JSON.stringify(result);
}