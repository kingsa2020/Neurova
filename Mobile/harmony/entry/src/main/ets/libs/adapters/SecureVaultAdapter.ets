/**
 * SecureVaultAdapter - 鸿蒙敏感凭据加密分仓的纯逻辑层（审计 MOB-02）
 *
 * 分层（对齐 TunnelToken/TunnelTokenCrypto 既有形态）：
 * - 本文件：信封格式 + 受管字段判定（零 @kit 导入，Node 直跑可测）；
 * - SecureVaultCrypto.ets：huks AES-GCM 加解密胶水（设备侧真机验）。
 *
 * 信封格式：`v1:{base64(iv)}.{base64(ciphertext)}`
 * - v1 前缀：版本化，旧明文值解析为 null（迁移由 Crypto 侧 migrate-on-read 处理）；
 * - iv/cipher 两段 base64，缺段/空段一律判 null（诚实拒绝，不猜）。
 */

/** 受管敏感字段（审计 MOB-02 原文：device_secret / refresh_token / wsToken 进加密仓） */
export const SENSITIVE_FIELDS: string[] = ['device_secret', 'refresh_token', 'ws_token'];

export function isSensitiveField(field: string): boolean {
  return SENSITIVE_FIELDS.includes(field);
}

export interface SealedEnvelope {
  iv: string;
  cipher: string;
}

/** 组装密封信封（调用方提供已 base64 的 iv 与密文） */
export function buildSealedEnvelope(iv: string, cipher: string): string {
  return `v1:${iv}.${cipher}`;
}

/**
 * 解析密封信封；无 v1 前缀、段数错误、空 iv/空密文一律返回 null。
 * 旧明文值（无前缀）返回 null，由 Crypto 侧走 migrate-on-read 兼容路径。
 */
export function parseSealedEnvelope(envelope: string): SealedEnvelope | null {
  if (!envelope.startsWith('v1:')) return null;
  const rest = envelope.slice('v1:'.length);
  const dot = rest.indexOf('.');
  if (dot <= 0) return null;
  const iv = rest.substring(0, dot);
  const cipher = rest.substring(dot + 1);
  if (iv.length === 0 || cipher.length === 0) return null;
  return { iv, cipher };
}

/** 信封往返一致性判定（自检用） */
export function isSealedEnvelope(envelope: string): boolean {
  return parseSealedEnvelope(envelope) !== null;
}

/**
 * 登出清除残留评估（审核整改：审计 MOB-02"清除失败显式提示/重试"欠账）。
 *
 * 清除后逐字段回读，仍有值的字段进残留清单；调用方（AuthStore.logout）
 * 拿清单重清一次再评估一次，仍有残留则显式上报（bus 事件），不再静默吞。
 * readBack 返回空串视为已清干净。
 */
export async function evaluateClearResidue(
  fields: string[],
  readBack: (field: string) => Promise<string>,
): Promise<string[]> {
  const residue: string[] = [];
  for (const field of fields) {
    const value = await readBack(field);
    if (value !== undefined && value !== null && String(value).length > 0) {
      residue.push(field);
    }
  }
  return residue;
}