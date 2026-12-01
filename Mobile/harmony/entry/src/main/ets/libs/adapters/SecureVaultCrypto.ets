/**
 * SecureVaultCrypto - 鸿蒙敏感凭据的 huks AES-GCM 加解密胶水（审计 MOB-02）
 *
 * 分层（对齐 TunnelToken/TunnelTokenCrypto）：
 * - 纯逻辑（信封格式/受管字段）在 SecureVaultAdapter.ets（Node 可测）；
 * - 本文件只做 @kit.UniversalKeystoreKit 的对称加密与密钥管理，
 *   供 Store 类读写敏感字段时调用（设备侧，ohosTest/真机验）。
 *
 * 纪律：
 * - 密钥按固定别名存 huks（不落应用沙盒），设备失陷时密钥不出安全芯片；
 * - encryptVaultValue/decryptVaultValue 是 AuthStore 三个 persist 点的唯一入口；
 * - decrypt 失败的旧明文值走 migrate-on-read：读出明文后立即重新密封回写，
 *   读侧不感知迁移（一次性的，非静默降级——回写失败如实抛出）。
 */

import { huks } from '@kit.UniversalKeystoreKit';
import { util } from '@kit.ArkTS';
import { SealedEnvelope, buildSealedEnvelope, parseSealedEnvelope } from './SecureVaultAdapter';

/** 密钥别名（固定，单密钥服务全部敏感字段） */
const KEY_ALIAS = 'neurova_secure_vault';
/** AES-256-GCM 的 12 字节 IV（RFC 5116 惯例长度） */
const IV_LENGTH = 12;

function utf8Bytes(value: string): Uint8Array {
  const encoder = new util.TextEncoder();
  return encoder.encodeInto(value);
}

function bytesToBase64(bytes: Uint8Array): string {
  const helper = new util.Base64Helper();
  return helper.encodeToString(bytes);
}

function base64ToBytes(value: string): Uint8Array {
  const helper = new util.Base64Helper();
  return helper.decodeSync(value);
}

/** 确保对称密钥已生成（幂等；失败如实抛出） */
async function ensureKey(): Promise<void> {
  try {
    const keyParams: huks.HuksParam[] = [
      { tag: huks.HuksTag.TAG_ALGORITHEM, param: huks.HuksKeyAlg.AES },
      { tag: huks.HuksTag.TAG_PURPOSE, param: huks.HuksKeyPurpose.GENERATE },
      { tag: huks.HuksTag.TAG_KEY_SIZE, param: 256 },
    ];
    const finishParams: huks.HuksParam[] = [];
    const token = await huks.initSession(KEY_ALIAS, keyParams);
    await huks.finishSession(token, finishParams);
  } catch (e) {
    const err = e as Error;
    if (!/already exist|duplicate/i.test(err.message)) throw err;
    // 已存在视为成功（幂等）
  }
}

/** 加密：明文 → `v1:{b64(iv)}.{b64(cipher)}` 密封信封 */
export async function encryptVaultValue(plain: string): Promise<string> {
  await ensureKey();
  const iv = new Uint8Array(IV_LENGTH);
  const random = huks.createRandom();
  const randomBlob = await random.generateRandom(IV_LENGTH);
  iv.set(randomBlob.data);

  const params: huks.HuksParam[] = [
    { tag: huks.HuksTag.TAG_ALGORITHEM, param: huks.HuksKeyAlg.AES },
    { tag: huks.HuksTag.TAG_PURPOSE, param: huks.HuksKeyPurpose.ENCRYPT },
    { tag: huks.HuksTag.TAG_KEY_SIZE, param: 256 },
    { tag: huks.HuksTag.TAG_BLOCK_MODE, param: huks.HuksKeyAlg.GCM },
    { tag: huks.HuksTag.TAG_NONCE, param: iv },
    { tag: huks.HuksTag.TAG_PADDING, param: huks.HuksKeyPadding.NO_PADDING },
  ];
  const finishParams: huks.HuksParam[] = [];

  const token = await huks.initSession(KEY_ALIAS, params);
  const cipher = await huks.finishSession(token, finishParams, utf8Bytes(plain));
  return buildSealedEnvelope(bytesToBase64(iv), bytesToBase64(cipher.data));
}

/**
 * 解密：密封信封 → 明文。
 * 旧明文值（无 v1 前缀）走 migrate-on-read：由调用方（AuthStore）以
 * isLegacyPlain 判定后重密封，本函数只处理密封形态，坏形态如实抛错。
 */
export async function decryptVaultValue(sealed: string): Promise<string> {
  const envelope: SealedEnvelope | null = parseSealedEnvelope(sealed);
  if (envelope === null) {
    throw new Error('vault value 不是密封信封（迁移由调用方处理）');
  }
  const params: huks.HuksParam[] = [
    { tag: huks.HuksTag.TAG_ALGORITHEM, param: huks.HuksKeyAlg.AES },
    { tag: huks.HuksTag.TAG_PURPOSE, param: huks.HuksKeyPurpose.DECRYPT },
    { tag: huks.HuksTag.TAG_KEY_SIZE, param: 256 },
    { tag: huks.HuksTag.TAG_BLOCK_MODE, param: huks.HuksKeyAlg.GCM },
    { tag: huks.HuksTag.TAG_NONCE, param: base64ToBytes(envelope.iv) },
    { tag: huks.HuksTag.TAG_PADDING, param: huks.HuksKeyPadding.NO_PADDING },
  ];
  const token = await huks.initSession(KEY_ALIAS, params);
  const plain = await huks.finishSession(token, [], base64ToBytes(envelope.cipher));
  return new util.TextDecoder().decodeToString(plain.data);
}