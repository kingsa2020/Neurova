/**
 * AuthSessionPolicy 判据（Node 直跑）——C10 / H-04 401 刷新门。
 *
 * HttpClient 在 401 时广播 auth:unauthorized；AuthStore 需据此统一刷新一次
 * 并重试/降级登出，但不得对 login/logout/refresh 自身的 401 递归刷新；
 * 并发多个 401 共享单飞刷新，完成后释放门。
 */

import { UnauthorizedRefreshGate, shouldRefreshOnUnauthorized } from '../../entry/src/main/ets/libs/state/stores/AuthSessionPolicy';
import { check, source } from './Harness';

source('C10 / H-04：鸿蒙 401 统一刷新/登出监听');

check('普通业务端点 401 触发刷新', shouldRefreshOnUnauthorized('memory/list'));
check('带前缀业务端点 401 触发刷新', shouldRefreshOnUnauthorized('/api/v1/chat'));
check('refresh 自身 401 不触发刷新（防递归）', !shouldRefreshOnUnauthorized('/auth/refresh'));
check('login 401 不触发刷新', !shouldRefreshOnUnauthorized('/auth/login'));
check('logout 401 不触发刷新', !shouldRefreshOnUnauthorized('/auth/logout'));

const gate = new UnauthorizedRefreshGate();
check('首个 401 获得单飞刷新权', gate.tryStart('/api/v1/memory'));
check('并发第二个 401 不重复刷新', !gate.tryStart('/api/v1/chat'));
check('refresh 端点始终不放行', !gate.tryStart('/auth/refresh'));
gate.finish();
check('刷新完成后再次允许刷新', gate.tryStart('/api/v1/memory'));
gate.finish();
