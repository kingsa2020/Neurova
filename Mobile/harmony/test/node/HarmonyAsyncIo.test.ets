/**
 * 鸿蒙异步持久化/截屏编码源码守卫（Node 直跑）——NEW-MOB-4/5。
 *
 * 真机框架 API 依赖 Kit，Node 不能直接执行；用源码形态钉住：
 * - ScreenCaptureExecutor 不得再用 readSync/encodeToStringSync 阻塞事件循环；
 * - StorageAdapter 提供 setMany/removeMany 批量入口且走 StorageBatch；
 * - AuthStore 多键写入与清理改走批量入口。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('审计 NEW-MOB-4/5：鸿蒙截屏同步 IO 与 StorageAdapter 每 key flush');

function readSource(relativePath: string): string {
  const url = new URL(relativePath, import.meta.url);
  return readFileSync(fileURLToPath(url), 'utf8');
}

const captureSrc = readSource('../../entry/src/main/ets/libs/capability/ScreenCaptureExecutor.ets');
check('截屏读取不再使用同步 readSync', captureSrc.indexOf('readSync') < 0);
check('截屏 Base64 不再使用同步 encodeToStringSync', captureSrc.indexOf('encodeToStringSync') < 0);
check('截屏读取走异步 fileIo.read', captureSrc.indexOf('await fileIo.read(') >= 0);
check('截屏 Base64 走异步 encodeToString', captureSrc.indexOf('await helper.encodeToString(') >= 0);

const storageSrc = readSource('../../entry/src/main/ets/libs/adapters/StorageAdapter.ets');
check('StorageAdapter 提供 setMany 批量写', storageSrc.indexOf('async setMany(') >= 0);
check('StorageAdapter 提供 removeMany 批量删', storageSrc.indexOf('async removeMany(') >= 0);
check('StorageAdapter 批量入口复用 StorageBatch', storageSrc.indexOf('applyStorageBatch') >= 0);

const authSrc = readSource('../../entry/src/main/ets/libs/state/stores/AuthStore.ets');
check('AuthStore 多键写入走 setMany', authSrc.indexOf('.setMany(') >= 0);
check('AuthStore 多键清理走 removeMany', authSrc.indexOf('.removeMany(') >= 0);
