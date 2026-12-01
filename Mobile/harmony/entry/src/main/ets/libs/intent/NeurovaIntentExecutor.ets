/**
 * Neurova 意图执行器（2026-12-01 HM-A，§8.5；框架胶水，真机档）。
 *
 * 纯逻辑（注册表/参数校验/关键字路由）在 NeurovaIntents.ets（Node 已测）；
 * 本文件把三意图接到后端真链路：
 * - AskNeurova   → POST /v1/chat（非流式形态，HttpClient 直发）
 * - SaveToNeurova → MemoryApi.create（既有记忆 API）
 * - SearchNeurovaMemory → MemoryApi.list（本地关键词过滤）
 *
 * 未登录（access_token 空）走统一拒绝回执（结构化失败），不静默成功。
 * 执行结果结构化回传（小艺可读），失败如实带错误码。
 */
import { InsightIntentFunction, InsightIntentFunctionMethod } from '@kit.AbilityKit';
import { HttpClient } from '../api/HttpClient';
import { MemoryApi } from '../api/modules/MemoryApi';
import { AuthStore } from '../state/stores/AuthStore';
import {
  intentMeta,
  validateIntentParams,
  unauthenticatedResult,
  IntentResult,
} from './NeurovaIntents';

/** 问智星：POST /v1/chat 非流式形态 */
async function askNeurova(question: string): Promise<IntentResult> {
  if (new AuthStore().accessToken.length === 0) {
    return unauthenticatedResult('AskNeurova');
  }
  const client = HttpClient.getInstance();
  const res = await client.post<Record<string, Object>>('/chat', { 'message': question, 'stream': false });
  if (res.code !== 0 || !res.data) {
    return {
      intentName: 'AskNeurova',
      status: 'error',
      answer: res.message && res.message.length > 0 ? res.message : '提问失败',
    };
  }
  const answer = String((res.data as Record<string, Object>)['answer'] ?? '');
  return { intentName: 'AskNeurova', status: 'ok', answer };
}

/** 记到智星：MemoryApi.create */
async function saveToNeurova(content: string): Promise<IntentResult> {
  if (new AuthStore().accessToken.length === 0) {
    return unauthenticatedResult('SaveToNeurova');
  }
  const memoryApi = new MemoryApi(HttpClient.getInstance());
  const res = await memoryApi.create({ content });
  if (res.code !== 0 || !res.data) {
    return {
      intentName: 'SaveToNeurova',
      status: 'error',
      answer: res.message && res.message.length > 0 ? res.message : '保存失败',
    };
  }
  return { intentName: 'SaveToNeurova', status: 'ok', answer: '已记住', data: { memoryId: res.data.id } };
}

/** 查智星记忆：MemoryApi.list + 本地关键词过滤 */
async function searchNeurovaMemory(query: string): Promise<IntentResult> {
  if (new AuthStore().accessToken.length === 0) {
    return unauthenticatedResult('SearchNeurovaMemory');
  }
  const memoryApi = new MemoryApi(HttpClient.getInstance());
  const res = await memoryApi.list({ page: 1, size: 20 });
  if (res.code !== 0 || !res.data) {
    return {
      intentName: 'SearchNeurovaMemory',
      status: 'error',
      answer: res.message && res.message.length > 0 ? res.message : '检索失败',
    };
  }
  const keyword = query.toLowerCase();
  const hits = (res.data.items as Array<Record<string, Object>>).filter((item) => {
    const text = String(item['content'] ?? '');
    return text.toLowerCase().indexOf(keyword) >= 0;
  });
  const answers: string[] = [];
  for (const hit of hits.slice(0, 5)) {
    answers.push(String(hit['content'] ?? ''));
  }
  return {
    intentName: 'SearchNeurovaMemory',
    status: 'ok',
    answer: answers.length > 0 ? answers.join('\n') : '没有找到相关记忆',
    data: { hits: hits.length },
  };
}

/**
 * 意图分发（与装饰器解耦的一层）：校验 → 分发。
 * 装饰器方法直接调这里，路由单测也打这里。
 */
export async function dispatchIntent(intentName: string, params: Record<string, Object>): Promise<IntentResult> {
  const meta = intentMeta(intentName);
  if (meta === null) {
    return { intentName, status: 'error', answer: '未知意图' };
  }
  const invalid = validateIntentParams(intentName, params);
  if (invalid !== null) {
    return { intentName, status: 'error', answer: `参数错误：${invalid}` };
  }
  if (intentName === 'AskNeurova') {
    return askNeurova(String(params['question'] ?? ''));
  }
  if (intentName === 'SaveToNeurova') {
    return saveToNeurova(String(params['content'] ?? ''));
  }
  return searchNeurovaMemory(String(params['query'] ?? ''));
}

/**
 * 意图装饰器声明（@kit.AbilityKit，API 20+）：
 * 小艺/系统入口经意图框架发现并结构化调起 Neurova——不经任何 UI 交互。
 */
@InsightIntentFunction({ intentVersion: '1.0.0', domain: 'NeurovaDomain' })
export class NeurovaIntentService {

  @InsightIntentFunctionMethod({
    intentName: 'AskNeurova',
    displayName: '问智星',
    displayDescription: '向智星 AI 助手提问并获取回答',
    llmDescription: '用户想问智星一个问题时使用：把问题文本传入，返回智星的回答',
    keywords: ['问智星', '问问智星', '智星回答', 'AskNeurova'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': { 'question': { 'type': 'string', 'description': '用户的问题' } },
      'required': ['question'],
    } as Record<string, Object>,
  })
  static async askNeurova(params: Record<string, Object>): Promise<IntentResult> {
    return dispatchIntent('AskNeurova', params);
  }

  @InsightIntentFunctionMethod({
    intentName: 'SaveToNeurova',
    displayName: '记到智星',
    displayDescription: '把一条信息存入智星记忆',
    llmDescription: '用户想让智星记住某条信息时使用：把内容文本传入，返回保存结果',
    keywords: ['记到智星', '让智星记住', '智星记一下', 'SaveToNeurova'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': { 'content': { 'type': 'string', 'description': '要记住的内容' } },
      'required': ['content'],
    } as Record<string, Object>,
  })
  static async saveToNeurova(params: Record<string, Object>): Promise<IntentResult> {
    return dispatchIntent('SaveToNeurova', params);
  }

  @InsightIntentFunctionMethod({
    intentName: 'SearchNeurovaMemory',
    displayName: '查智星记忆',
    displayDescription: '在智星记忆中检索信息',
    llmDescription: '用户想查智星记得什么时使用：把检索词传入，返回相关记忆列表',
    keywords: ['查智星记忆', '智星记得', '查记忆', 'SearchNeurovaMemory'],
    parameters: {
      'schema': 'http://json-schema.org/draft-07/schema#',
      'type': 'object',
      'properties': { 'query': { 'type': 'string', 'description': '检索词' } },
      'required': ['query'],
    } as Record<string, Object>,
  })
  static async searchNeurovaMemory(params: Record<string, Object>): Promise<IntentResult> {
    return dispatchIntent('SearchNeurovaMemory', params);
  }
}