// ets-loader-hooks - Node 模块钩子：把 .ets 按 TypeScript 处理（只擦类型，不改语义）
//
// 鸿蒙 .ets 的非 UI 纯逻辑（libs/protocol、libs/chat 等）是合法 TS 的子集，
// 这里用 Node 内置 stripTypeScriptTypes 擦类型后按 ESM 装载——单测直跑 .ets 源码，
// 不引入第三方转译器（仓内既有形态之外不加依赖）。

import { stripTypeScriptTypes } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

// 客户端逻辑（HttpClient/ErrorManager/Logger）会传递依赖原生 Kit；Node 无这些模块，
// 仅对测试实际路径提供最小桩（util.TextEncoder 转调全局 TextEncoder，hilog 静默）。
// 未登记 Kit 仍按原样解析失败，避免把真实缺依赖误吞成“测试绿”。
const KIT_STUBS = new Map([
  ['@kit.ArkTS', `
    export const util = {
      TextEncoder: class TextEncoder {
        encodeInto(input) {
          return new globalThis.TextEncoder().encode(input);
        }
      }
    };
  `],
  ['@kit.PerformanceAnalysisKit', `
    export const hilog = {
      debug() {}, info() {}, warn() {}, error() {}, fatal() {}
    };
  `],
  ['@kit.ArkData', `
    const stores = new Map();
    function storeName(arg) {
      if (typeof arg === 'string') return arg;
      return arg && typeof arg.name === 'string' ? arg.name : 'default';
    }
    export const preferences = {
      async getPreferences(_context, arg) {
        const name = storeName(arg);
        if (!stores.has(name)) stores.set(name, new Map());
        const data = stores.get(name);
        return {
          async get(key, defaultValue) {
            return data.has(key) ? data.get(key) : defaultValue;
          },
          async put(key, value) { data.set(key, value); },
          async delete(key) { data.delete(key); },
          async clear() { data.clear(); },
          async flush() {},
          getAll() {
            const snapshot = {};
            data.forEach((value, key) => { snapshot[key] = value; });
            return snapshot;
          }
        };
      },
      async deletePreferences(_context, arg) { stores.delete(storeName(arg)); }
    };
  `],
]);

export async function resolve(specifier, context, nextResolve) {
  if (KIT_STUBS.has(specifier)) {
    return {
      url: 'data:text/javascript,' + encodeURIComponent(KIT_STUBS.get(specifier)),
      shortCircuit: true,
    };
  }
  try {
    return await nextResolve(specifier, context);
  } catch (e) {
    // 仓内 .ets 互导惯例不带扩展名（ohosTest 同款）：相对引用先补 .ets，
    // 再按目录 index.ets 解析（libs/types 等 barrel 目录）。
    if (specifier.startsWith('.') || specifier.startsWith('/')) {
      try {
        return await nextResolve(specifier + '.ets', context);
      } catch (e2) {
        return await nextResolve(specifier + '/index.ets', context);
      }
    }
    throw e;
  }
}

export async function load(url, context, nextLoad) {
  if (url.endsWith('.ets')) {
    const filePath = fileURLToPath(url);
    const source = readFileSync(filePath, 'utf8');
    // transform 模式支持 enum（Logger/ErrorManager 的依赖链会带枚举），
    // strip 模式遇到 enum 直接抛 ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX。
    const stripped = stripTypeScriptTypes(source, { mode: 'transform' });
    return { format: 'module', source: stripped, shortCircuit: true };
  }
  return nextLoad(url, context);
}
