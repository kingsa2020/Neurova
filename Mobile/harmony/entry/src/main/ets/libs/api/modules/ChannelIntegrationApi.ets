/**
 * ChannelIntegrationApi - 渠道域 API 模块（端点经后端源码核对 2026-11-16）
 *
 * 后端事实源（挂载见 endpoints/__init__.py；旧 /channel-integrations 端点不存在，全部退役）：
 *   channel_config.py @ /v1/channel-configs（自述前缀）：
 *     GET    ""?agent_id= → ChannelConfigResponse[]（channel_type/agent_id/enabled/
 *                            app_id_masked/use_stream/connected/extra）
 *     POST   ""?agent_id=（ChannelConfigRequest 契约，upsert）→ {success,channel_type,agent_id,message,needs_scan}
 *     DELETE /{channel_type}?agent_id= → {success,message,agent_id}
 *     POST   /{channel_type}/test?agent_id= → ChannelTestResult{success,message,needs_scan,details}
 *   channels.py @ /v1/channel-adapters：
 *     GET "" → {running, adapters:{...}}（全量实例健康视图）
 *     GET /health/all、GET /conflicts/check
 *   channel_sharing.py @ /v1/channel-sharing：
 *     GET /status、GET /available-channels、POST /channels、POST /enable、POST /disable
 */

import { HttpClient } from '../HttpClient';
import { asEnvelope, asEnvelopeList } from '../envelope';
import type {
  ApiResponse,
  PageParams,
  PageResult,
} from '../../types';

/** 渠道配置（channel_config.ChannelConfigResponse 逐字段投影） */
export interface ChannelConfigDto {
  channel_type: string;
  agent_id: string;
  enabled: boolean;
  app_id_masked: string;
  use_stream: boolean;
  connected: boolean;
  extra: Record<string, Object>;
}

/** 渠道配置 upsert body（channel_config.ChannelConfigRequest 契约，蛇形字段） */
export interface ChannelConfigUpsertBody {
  channel_type: string;
  enabled: boolean;
  app_id: string;
  app_secret: string;
  use_stream: boolean;
  webhook_url: string;
  webhook_token: string;
  encrypt_key: string;
  verification_token: string;
  extra: Record<string, Object>;
}

/** 连接测试结果（channel_config.ChannelTestResult 投影） */
export interface ChannelTestResultDto {
  success: boolean;
  message: string;
  needs_scan: boolean;
  details: Record<string, Object>;
}

/** 保存渠道配置结果（create_or_update_config 投影） */
export interface ChannelSaveResultDto {
  success: boolean;
  channel_type: string;
  agent_id: string;
  message: string;
  needs_scan: boolean;
}

/** 适配器健康视图（channels.list_channels → manager.health_check 投影） */
export interface AdapterHealthViewDto {
  running: boolean;
  adapters: Record<string, Object>;
}

/** 空extra便捷构造（ArkTS 禁非空字面量落 Record，集中一处） */
export function emptyExtra(): Record<string, Object> {
  const extra: Record<string, Object> = {};
  return extra;
}

export class ChannelIntegrationApi {
  private client: HttpClient;
  constructor(client: HttpClient) {
    this.client = client;
  }

  /** 渠道配置列表（GET /channel-configs?agent_id=，后端裸数组边界归一包成 PageResult；params 仅保留签名，后端按 agent 整表返回） */
  async list(agentId?: string, params?: PageParams): Promise<ApiResponse<PageResult<ChannelConfigDto>>> {
    const query: Record<string, Object> = {};
    if (agentId !== undefined && agentId.length > 0) query['agent_id'] = agentId;
    const res = asEnvelopeList<ChannelConfigDto>(await this.client.get<ChannelConfigDto[]>('/channel-configs', query));
    const arr = (res.data ?? []) as ChannelConfigDto[];
    return {
      code: res.code, message: res.message,
      data: { items: arr, total: arr.length, page: 1, size: arr.length },
    } as ApiResponse<PageResult<ChannelConfigDto>>;
  }

  /** 获取单条渠道配置（GET /channel-configs/{channel_type}?agent_id=，ChannelConfigResponse 裸对象边界归一） */
  async getConfig(agentId: string, channelType: string): Promise<ApiResponse<ChannelConfigDto>> {
    const query: Record<string, Object> = { 'agent_id': agentId };
    const res = await this.client.get<ChannelConfigDto>(`/channel-configs/${channelType}`, query);
    return asEnvelope<ChannelConfigDto>(res, ['channel_type', 'agent_id']);
  }

  /** 保存（创建/更新）渠道配置（POST /channel-configs?agent_id=，upsert；{success,...} 裸 dict 边界归一） */
  async saveConfig(agentId: string, body: ChannelConfigUpsertBody): Promise<ApiResponse<ChannelSaveResultDto>> {
    const res = asEnvelope<Object>(await this.client.post<Object>(`/channel-configs?agent_id=${encodeURIComponent(agentId)}`, body), ['success']);
    const payload = (res.data ?? {}) as Record<string, Object>;
    const result: ChannelSaveResultDto = {
      success: payload['success'] === true,
      channel_type: String(payload['channel_type'] ?? body.channel_type),
      agent_id: String(payload['agent_id'] ?? agentId),
      message: String(payload['message'] ?? ''),
      needs_scan: payload['needs_scan'] === true,
    };
    return { code: res.code, message: res.message, data: result } as ApiResponse<ChannelSaveResultDto>;
  }

  /** 删除渠道配置（DELETE /channel-configs/{channel_type}?agent_id=，{success,...} 裸 dict 边界归一；success=false → 非零 code） */
  async removeConfig(agentId: string, channelType: string): Promise<ApiResponse<Object>> {
    const res = await this.client.delete<Object>(`/channel-configs/${channelType}?agent_id=${encodeURIComponent(agentId)}`);
    const envelope = asEnvelope<Object>(res, ['success']) as ApiResponse<Object>;
    const payload = (envelope.data ?? {}) as Record<string, Object>;
    if (payload['success'] === false) {
      const message = String(payload['message'] ?? '');
      return {
        code: envelope.code === 0 ? 1 : envelope.code,
        message: message.length > 0 ? message : (envelope.message || '删除渠道配置失败'),
        data: envelope.data,
      };
    }
    return envelope;
  }

  /** 测试渠道连接（POST /channel-configs/{channel_type}/test?agent_id=，ChannelTestResult 裸对象边界归一） */
  async testConfig(agentId: string, channelType: string, body: ChannelConfigUpsertBody): Promise<ApiResponse<ChannelTestResultDto>> {
    const res = asEnvelope<Object>(await this.client.post<Object>(`/channel-configs/${channelType}/test?agent_id=${encodeURIComponent(agentId)}`, body), ['success', 'message']);
    const payload = (res.data ?? {}) as Record<string, Object>;
    const result: ChannelTestResultDto = {
      success: payload['success'] === true,
      message: String(payload['message'] ?? ''),
      needs_scan: payload['needs_scan'] === true,
      details: (payload['details'] ?? {}) as Record<string, Object>,
    };
    return { code: res.code, message: res.message, data: result } as ApiResponse<ChannelTestResultDto>;
  }

  /** 渠道适配器全量健康视图（GET /channel-adapters） */
  async listAdapters(): Promise<ApiResponse<AdapterHealthViewDto>> {
    return this.client.get<AdapterHealthViewDto>('/channel-adapters');
  }

  /** 全渠道健康检查（GET /channel-adapters/health/all） */
  async adaptersHealthAll(): Promise<ApiResponse<Object>> {
    return this.client.get<Object>('/channel-adapters/health/all');
  }

  /** 渠道上下文共享状态摘要（GET /channel-sharing/status） */
  async sharingStatus(): Promise<ApiResponse<Object>> {
    return this.client.get<Object>('/channel-sharing/status');
  }

  /** 可用渠道清单（GET /channel-sharing/available-channels） */
  async availableChannels(): Promise<ApiResponse<Object>> {
    return this.client.get<Object>('/channel-sharing/available-channels');
  }

}
