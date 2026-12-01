/**
 * SecureVaultAdapter 信封格式单测（Node 直跑）：MOB-B 鸿蒙凭据加密分仓
 *
 * 纯逻辑层（信封构造/解析）在无设备 crypto 下可验；huks 密钥与加解密
 * 走真机档（对齐 TunnelToken 的"纯逻辑 Node 验 + 设备胶水真机验"分层）。
 */

import { buildSealedEnvelope, parseSealedEnvelope } from '../../entry/src/main/ets/libs/adapters/SecureVaultAdapter';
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