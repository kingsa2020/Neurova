/**
 * NeurovaAgentCard 判据（Node 直跑）——HM-B §8.6 智能体注册先行
 *
 * - AgentCard 名片生成：skills 从意图注册表派生（单源，与 HM-A 对齐）；
 * - 宿主数据协议：onData 收 JSON 任务（intentName+params）→ 解析校验；
 * - 回执协议：IntentResult → JSON 字符串（proxy.sendData 直发）。
 *
 * 被测：NeurovaAgentCard（纯逻辑无 Kit 依赖）；
 * NeurovaAgentExtensionAbility（AgentExtensionAbility 胶水）真机档。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import {
  buildAgentCard,
  parseAgentTask,
  buildAgentReply,
} from '../../entry/src/main/ets/libs/agent/NeurovaAgentCard';
import { check, source } from './Harness';

source('HM-B（2026-12-01 §8.6）：被小艺编排的智能体 Provider——名片+任务协议');

// 场景一：AgentCard 名片生成（skills 与意图注册表单源）
const card = buildAgentCard('top.neurova.mobile');
check('名片：agentId 非空', card['agentId'] !== undefined && String(card['agentId']).length > 0);
check('名片：name=Neurova', card['name'] === 'Neurova');
check('名片：bundleName 记录宿主', card['bundleName'] === 'top.neurova.mobile');
const skills = card['skills'] as Array<Record<string, Object>>;
check('名片：skills 与意图注册表单源（3 技能）', skills.length === 3);
check('名片：技能含 AskNeurova',
  skills.some((s) => s['name'] === 'AskNeurova'));
check('名片：技能带输入输出模式',
  skills.every((s) => s['inputModes'] !== undefined && s['outputModes'] !== undefined));

// 场景一b：静态名片配置与 buildAgentCard 单源同形（严格 JSON，不得含注释）
const configPath = '../../entry/src/main/resources/base/profile/agent_config.json';
const configRaw = readFileSync(fileURLToPath(new URL(configPath, import.meta.url)), 'utf8');
let configCard: Record<string, Object> | null = null;
let configError = '';
try {
  configCard = JSON.parse(configRaw) as Record<string, Object>;
} catch (e) {
  configError = (e as Error).message;
}
check('名片配置：agent_config.json 是严格合法 JSON（无注释）', configCard !== null, configError);
if (configCard !== null) {
  const expectedCard = buildAgentCard('');
  delete expectedCard['bundleName'];
  check('名片配置：agent_config.json 与 buildAgentCard 单源同形',
    JSON.stringify(configCard) === JSON.stringify(expectedCard),
    `actual=${JSON.stringify(configCard)} expected=${JSON.stringify(expectedCard)}`);
}

// 场景二：任务协议解析（onData 收到的 JSON 字符串）
const task = parseAgentTask('{"intentName":"AskNeurova","params":{"question":"你好"}}');
check('协议：合法任务解析出 intentName', task !== null && task.intentName === 'AskNeurova');
check('协议：params 透传',
  task !== null && String((task.params as Record<string, Object>)['question']) === '你好');
check('协议：坏 JSON 判 null', parseAgentTask('not-json') === null);
check('协议：缺 intentName 判 null', parseAgentTask('{"params":{}}') === null);
check('协议：params 缺省为空对象',
  parseAgentTask('{"intentName":"AskNeurova"}') !== null &&
  Object.keys(parseAgentTask('{"intentName":"AskNeurova"}')!.params).length === 0);

// 场景三：回执协议（IntentResult → JSON 字符串）
const reply = buildAgentReply({
  intentName: 'AskNeurova',
  status: 'ok',
  answer: '今天的安排如下',
});
const roundTrip = JSON.parse(reply) as Record<string, Object>;
check('回执：JSON 可往返', roundTrip['intentName'] === 'AskNeurova' && roundTrip['status'] === 'ok');
check('回执：answer 保留', roundTrip['answer'] === '今天的安排如下');

console.log('HM-B 智能体协议判据执行完毕');