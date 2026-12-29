// ChannelIntegrationApi 单元测试 - 真实契约版（M9.2 渠道域迁移）
// 后端事实源：/v1/channel-configs（自述前缀）+ /v1/channel-adapters + /v1/channel-sharing。
// 旧 /channel-integrations 端点不存在：对应方法必须 throw 点名且不发任何网络请求。
import { describe, it, expect, beforeEach } from '@ohos/hypium';
import { HttpClient, HttpBackend, HttpBackendResponse } from '../../../main/ets/libs/api/HttpClient';
import { ApiResponse } from '../../../main/ets/libs/types';
import { ChannelIntegrationApi, ChannelConfigDto, ChannelConfigUpsertBody, emptyExtra } from '../../../main/ets/libs/api/modules/ChannelIntegrationApi';

/** MockBackend 录制的请求（显式接口，替代内联对象字面量类型） */
interface RecordedRequest {
  method: string;
  url: string;
  body: Object | null;
}

/** 构造空 Record（ArkTS 禁非空字面量直接落 Record，集中此处） */
function emptyRecord(): Record<string, Object> {
  const r: Record<string, Object> = {};
  return r;
}

/** 构造一条渠道配置 DTO（channel_config.py ChannelConfigResponse） */
function sampleConfig(): ChannelConfigDto {
  const dto: ChannelConfigDto = {
    channel_type: 'feishu',
    agent_id: 'a1',
    enabled: true,
    app_id_masked: 'cli-x***',
    use_stream: true,
    connected: false,
    extra: emptyRecord(),
  };
  return dto;
}

class MockBackend implements HttpBackend {
  public requests: RecordedRequest[] = [];
  /** 响应体（可为信封/裸数组/裸 dict——模拟后端真实形状） */
  public responseBody: Object = new Object();

  async request(
    method: string,
    url: string,
    body: Object | null,
    _headers: Record<string, string>,
  ): Promise<HttpBackendResponse> {
    const recorded: RecordedRequest = { method: method, url: url, body: body };
    this.requests.push(recorded);
    const resp: HttpBackendResponse = { status: 200, data: this.responseBody as Object as ApiResponse<Object> };
    return resp;
  }
}

export default function channelIntegrationApiTest() {
  describe('ChannelIntegrationApi', () => {
    let client: HttpClient;
    let backend: MockBackend;
    let api: ChannelIntegrationApi;

    beforeEach(() => {
      backend = new MockBackend();
      client = HttpClient.getInstanceWithBackend(backend);
      client.setBaseUrl('https://api.example.com');
      api = new ChannelIntegrationApi(client);
    });

    it('list_gets_channel_configs_with_agent_query', 0, () => {
      api.list('default', undefined);
      const url = backend.requests[0].url;
      expect(backend.requests[0].method).assertEqual('GET');
      expect(url.includes('/channel-configs')).assertTrue();
      expect(url.includes('agent_id=default')).assertTrue();
    });

    it('list_normalizes_bare_array_body', 0, async () => {
      // 后端裸数组直返（无 {code,data} 信封）——模块边界归一为 PageResult，不得静默空
      const bare: ChannelConfigDto[] = [sampleConfig()];
      backend.responseBody = bare as Object;
      const res = await api.list('a1');
      expect(res.code).assertEqual(0);
      expect(res.data!.items.length).assertEqual(1);
      expect(res.data!.items[0].channel_type).assertEqual('feishu');
    });

    it('getConfig_gets_by_channel_type_with_agent', 0, () => {
      api.getConfig('default', 'feishu');
      const url = backend.requests[0].url;
      expect(url.includes('/channel-configs/feishu')).assertTrue();
      expect(url.includes('agent_id=default')).assertTrue();
    });

    it('saveConfig_posts_upsert_contract_with_agent_query', 0, () => {
      const body: ChannelConfigUpsertBody = {
        channel_type: 'feishu', enabled: true, app_id: 'cli-x', app_secret: 's',
        use_stream: true, webhook_url: '', webhook_token: '', encrypt_key: '',
        verification_token: '', extra: emptyExtra(),
      };
      api.saveConfig('default', body);
      expect(backend.requests[0].method).assertEqual('POST');
      expect(backend.requests[0].url).assertEqual('https://api.example.com/channel-configs?agent_id=default');
      expect(backend.requests[0].body).assertEqual(body);
    });

    it('saveConfig_normalizes_success_dict', 0, async () => {
      // 后端写操作返回裸 {success,...} dict——归一后 data.success/needs_scan 可读
      const dict: Record<string, Object> = {
        'success': true, 'channel_type': 'feishu', 'agent_id': 'a1',
        'message': 'saved', 'needs_scan': true,
      };
      backend.responseBody = dict as Object;
      const body: ChannelConfigUpsertBody = {
        channel_type: 'feishu', enabled: true, app_id: 'cli-x', app_secret: 's',
        use_stream: true, webhook_url: '', webhook_token: '', encrypt_key: '',
        verification_token: '', extra: emptyExtra(),
      };
      const res = await api.saveConfig('a1', body);
      expect(res.code).assertEqual(0);
      expect(res.data!.success).assertEqual(true);
      expect(res.data!.channel_type).assertEqual('feishu');
      expect(res.data!.agent_id).assertEqual('a1');
      expect(res.data!.needs_scan).assertEqual(true);
    });

    it('removeConfig_deletes_by_channel_type_with_agent_query', 0, () => {
      api.removeConfig('default', 'feishu');
      expect(backend.requests[0].method).assertEqual('DELETE');
      expect(backend.requests[0].url).assertEqual('https://api.example.com/channel-configs/feishu?agent_id=default');
    });

    it('removeConfig_success_false_normalizes_non_zero_code', 0, async () => {
      const dict: Record<string, Object> = {
        'success': false, 'message': '渠道配置不存在', 'agent_id': 'a1',
      };
      backend.responseBody = dict as Object;
      const res = await api.removeConfig('a1', 'feishu');
      expect(res.code !== 0).assertTrue();
      expect(res.message).assertEqual('渠道配置不存在');
    });

    it('testConfig_posts_to_channel_test_with_agent_query', 0, () => {
      const body: ChannelConfigUpsertBody = {
        channel_type: 'feishu', enabled: true, app_id: '', app_secret: '',
        use_stream: true, webhook_url: '', webhook_token: '', encrypt_key: '',
        verification_token: '', extra: emptyExtra(),
      };
      api.testConfig('default', 'feishu', body);
      expect(backend.requests[0].method).assertEqual('POST');
      expect(backend.requests[0].url).assertEqual('https://api.example.com/channel-configs/feishu/test?agent_id=default');
    });

    it('testConfig_normalizes_bare_result', 0, async () => {
      // ChannelTestResult 裸对象——归一后 success/message/needs_scan/details 可读
      const dict: Record<string, Object> = {
        'success': true, 'message': 'ok', 'needs_scan': false, 'details': emptyRecord(),
      };
      backend.responseBody = dict as Object;
      const body: ChannelConfigUpsertBody = {
        channel_type: 'feishu', enabled: true, app_id: '', app_secret: '',
        use_stream: true, webhook_url: '', webhook_token: '', encrypt_key: '',
        verification_token: '', extra: emptyExtra(),
      };
      const res = await api.testConfig('a1', 'feishu', body);
      expect(res.code).assertEqual(0);
      expect(res.data!.success).assertEqual(true);
      expect(res.data!.message).assertEqual('ok');
      expect(res.data!.needs_scan).assertEqual(false);
    });

    it('listAdapters_gets_adapter_health_view', 0, () => {
      api.listAdapters();
      expect(backend.requests[0].method).assertEqual('GET');
      expect(backend.requests[0].url).assertEqual('https://api.example.com/channel-adapters');
    });

    it('sharingStatus_gets_channel_sharing_status', 0, () => {
      api.sharingStatus();
      expect(backend.requests[0].url).assertEqual('https://api.example.com/channel-sharing/status');
    });
  });
}
