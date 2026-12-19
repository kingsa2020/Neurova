/**
 * StorageBatch 判据（Node 直跑）——NEW-MOB-5 批量写入单次 flush。
 *
 * StorageAdapter 每 key set/remove 各 flush 一次；Multi-key 持久化（登录令牌、
 * 配对身份、登出清理）产生 N 次磁盘 flush。StorageBatch 把多个 put/remove
 * 聚合成一次 flush，且操作顺序与删除语义不变。
 */

import { applyStorageBatch } from '../../entry/src/main/ets/libs/adapters/StorageBatch';
import { check, source } from './Harness';

source('审计 NEW-MOB-5：StorageAdapter 每 key flush / AuthStore 多 key 串行持久化');

class FakeBackend {
  ops: string[] = [];
  flushes: number = 0;

  async put(key: string, value: Object): Promise<void> {
    this.ops.push(`put:${key}=${String(value)}`);
  }

  async remove(key: string): Promise<void> {
    this.ops.push(`remove:${key}`);
  }

  async flush(): Promise<void> {
    this.flushes++;
  }
}

const backend = new FakeBackend();
await applyStorageBatch(backend, [
  { key: 'auth:server:a:origin', value: 'https://a.example:443' },
  { key: 'auth:server:a:refresh_token', value: 'v1:iv.cipher' },
  { key: 'auth:server:a:ws_token', remove: true },
]);
check('多键写入合并为单次 flush', backend.flushes === 1, `flushes=${backend.flushes}`);
check('操作顺序与删除语义保持',
  JSON.stringify(backend.ops) === JSON.stringify([
    'put:auth:server:a:origin=https://a.example:443',
    'put:auth:server:a:refresh_token=v1:iv.cipher',
    'remove:auth:server:a:ws_token',
  ]), JSON.stringify(backend.ops));

const emptyBackend = new FakeBackend();
await applyStorageBatch(emptyBackend, []);
check('空变更不触发 flush', emptyBackend.flushes === 0, `flushes=${emptyBackend.flushes}`);
