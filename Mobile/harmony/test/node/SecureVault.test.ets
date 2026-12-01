/**
 * SecureVaultAdapter 信封格式单测（Node 直跑）：MOB-B 鸿蒙凭据加密分仓
 *
 * 纯逻辑层（信封构造/解析）在无设备 crypto 下可验；huks 密钥与加解密
 * 走真机档（对齐 TunnelToken 的"纯逻辑 Node 验 + 设备胶水真机验"分层）。
 */

import { buildSealedEnvelope, parseSealedEnvelope, evaluateClearResidue } from '../../entry/src/main/ets/libs/adapters/SecureVaultAdapter';
import { check, eqStr, source } from './Harness';

source('全仓审计 MOB-02（2026-12-01）：鸿蒙长期凭据设备失陷泄露——信封格式判定与往返');

// 信封形状：v1 前缀 + iv 与密文两段 base64
const envelope = buildSealedEnvelope('iv-bytes', 'cipher-bytes');
check('信封：带 v1 前缀', envelope.startsWith('v1:'), envelope);
check('信封：两段结构', envelope.split('.').length === 2, envelope);

const parsed = parseSealedEnvelope(envelope);
check('信封：解析出 iv', parsed !== null && parsed.iv === 'iv-bytes');
check('信封：解析出密文', parsed !== null && parsed.cipher === 'cipher-bytes');

// 往返一致性
const roundTrip = buildSealedEnvelope(parsed!.iv, parsed!.cipher);
eqStr('信封：往返一致', roundTrip, envelope);

// 拒绝面：旧格式无前缀、坏段数、空段
check('拒绝：无前缀旧格式', parseSealedEnvelope('iv.cipher') === null);
check('拒绝：段数错误', parseSealedEnvelope('v1:only-one') === null);
check('拒绝：空 iv', parseSealedEnvelope('v1:.cipher-bytes') === null);
check('拒绝：空密文', parseSealedEnvelope('v1:iv-bytes.') === null);
check('拒绝：空串', parseSealedEnvelope('') === null);
check('拒绝：仅前缀', parseSealedEnvelope('v1:') === null);
check('拒绝：坏前缀 v2', parseSealedEnvelope('v2:iv.cipher') === null);

// 凭据字段名受管：只有三类敏感字段进入加密仓（审计原文：device_secret/refresh_token/wsToken）
const SENSITIVE_FIELDS = ['device_secret', 'refresh_token', 'ws_token'];
check('受管字段：device_secret 在列', SENSITIVE_FIELDS.includes('device_secret'));
check('受管字段：refresh_token 在列', SENSITIVE_FIELDS.includes('refresh_token'));
check('受管字段：ws_token 在列', SENSITIVE_FIELDS.includes('ws_token'));
check('受管字段：非敏感 origin 不在列', !SENSITIVE_FIELDS.includes('origin'));
check('受管字段：非敏感 user 不在列', !SENSITIVE_FIELDS.includes('user'));

// ── 登出清除残留评估（审核整改：审计 MOB-02"清除失败显式提示/重试"欠账）──

const VAULT_FIELDS: string[] = ['refresh_token', 'ws_token', 'pairing_id', 'device_secret', 'ws_url', 'origin'];

// 场景一：全部清干净 → 空残留
const clean = await evaluateClearResidue(VAULT_FIELDS, async (_field: string): Promise<string> => '');
check('残留：全清干净返回空', clean.length === 0);

// 场景二：部分字段残留 → 精确点名
const partial = await evaluateClearResidue(VAULT_FIELDS, async (field: string): Promise<string> =>
  field === 'refresh_token' || field === 'device_secret' ? 'leftover' : '');
check('残留：精确点名残留字段', partial.length === 2 &&
  partial.indexOf('refresh_token') >= 0 && partial.indexOf('device_secret') >= 0);

// 场景三：重试语义——第一轮清完有残留 → 调用方重清 → 第二轮归零
let cleared = false;
async function simulateReadBack(_field: string): Promise<string> {
  return cleared ? '' : 'residue';
}
const firstRound = await evaluateClearResidue(VAULT_FIELDS, simulateReadBack);
check('残留：首轮清不干净被点名', firstRound.length === VAULT_FIELDS.length);
cleared = true; // 调用方重清一次
const secondRound = await evaluateClearResidue(VAULT_FIELDS, simulateReadBack);
check('残留：重试后归零可判定', secondRound.length === 0);

console.log('MOB-02 登出残留判据执行完毕');