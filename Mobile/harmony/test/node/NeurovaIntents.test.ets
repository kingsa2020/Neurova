/**
 * Neurova 意图注册表判据（Node 直跑）——HM-A §8.5 鸿蒙意图声明先行卡
 *
 * - 三意图注册（问智星/记到智星/查智星记忆）元数据封闭；
 * - 参数校验：缺必填 missing_param:field、未知意图 unknown_intent；
 * - 关键字匹配：用户话语命中意图路由；
 * - 未登录统一拒绝回执（结构化，不静默成功）。
 */

import {
  NEUROVA_INTENTS,
  intentMeta,
  validateIntentParams,
  matchIntentByKeyword,
  unauthenticatedResult,
} from '../../entry/src/main/ets/libs/intent/NeurovaIntents';
import { check, source } from './Harness';

source('HM-A（2026-12-01 §8.5）：鸿蒙意图声明——三意图注册+参数校验+关键字路由');

// 场景一：注册表封闭（三意图 + 关键字非空）
check('注册表：意图数 = 3', NEUROVA_INTENTS.length === 3);
check('注册表：AskNeurova 在列', intentMeta('AskNeurova') !== null);
check('注册表：SaveToNeurova 在列', intentMeta('SaveToNeurova') !== null);
check('注册表：SearchNeurovaMemory 在列', intentMeta('SearchNeurovaMemory') !== null);
check('注册表：未注册意图返回 null', intentMeta('Teleport') === null);
check('注册表：问智星关键字非空',
  intentMeta('AskNeurova') !== null && (intentMeta('AskNeurova') as any).keywords.length > 0);

// 场景二：参数校验——必填缺失
check('校验：AskNeurova 缺 question 拒绝',
  validateIntentParams('AskNeurova', {}) === 'missing_param:question');
check('校验：SaveToNeurova 缺 content 拒绝',
  validateIntentParams('SaveToNeurova', {}) === 'missing_param:content');
check('校验：SearchNeurovaMemory 缺 query 拒绝',
  validateIntentParams('SearchNeurovaMemory', {}) === 'missing_param:query');
check('校验：空字符串必填同样拒绝',
  validateIntentParams('AskNeurova', { question: '' }) === 'missing_param:question');

// 场景三：参数校验——合法与未知意图
check('校验：合法参数通过',
  validateIntentParams('AskNeurova', { question: '今天天气如何' }) === null);
check('校验：未知意图拒绝',
  validateIntentParams('Teleport', { x: 1 }) === 'unknown_intent');

// 场景四：关键字路由
check('路由：问智星命中 AskNeurova', matchIntentByKeyword('帮我问智星一个问题') === 'AskNeurova');
check('路由：记到智星命中 SaveToNeurova', matchIntentByKeyword('把这个记到智星') === 'SaveToNeurova');
check('路由：查记忆命中 SearchNeurovaMemory', matchIntentByKeyword('帮我查智星记忆') === 'SearchNeurovaMemory');
check('路由：无关话语不命中', matchIntentByKeyword('今天天气不错') === null);

// 场景五：未登录统一拒绝
const denied = unauthenticatedResult('AskNeurova');
check('未登录：结构化拒绝', denied.status === 'error' && denied.answer.length > 0);
check('未登录：回执标识意图名', denied.intentName === 'AskNeurova');

console.log('HM-A 意图注册表判据执行完毕');