/**
 * StorageBatch - preferences 多键变更批量落盘（NEW-MOB-5）。
 *
 * 纯逻辑无 Kit 依赖（Node 单测覆盖）；把一组 put/remove 顺序执行后只 flush 一次。
 */

export interface StorageBatchBackend {
  put(key: string, value: Object): Promise<void>;
  remove(key: string): Promise<void>;
  flush(): Promise<void>;
}

export interface StorageMutation {
  key: string;
  value?: Object;
  remove?: boolean;
}

export async function applyStorageBatch(
  backend: StorageBatchBackend,
  mutations: StorageMutation[],
): Promise<void> {
  if (mutations.length === 0) return;
  for (const mutation of mutations) {
    if (mutation.remove === true) {
      await backend.remove(mutation.key);
    } else {
      await backend.put(mutation.key, mutation.value !== undefined ? mutation.value : '');
    }
  }
  await backend.flush();
}
