/**
 * DesktopApi - 桌面控制权 API 模块（HM2，加固批）
 *
 * 后端事实源（computer.py C1-2，router 挂载 /api/v1/computer）：
 *   POST /v1/computer/desktop/pause|resume|takeover|release  ← {session_id}
 *   POST /v1/settings/ssh-credentials                        ← SSH 凭据（HM3 凭据卡提交）
 * baseUrl 已含 /api/v1——路径不重复写 /v1（P1-30 模块守卫口径）。
 */
import { HttpClient } from '../HttpClient';
import { ApiResponse, SettingItem } from '../../types';

export interface DesktopControlBody {
  session_id: string;
}

export class DesktopApi {
  private client: HttpClient;

  constructor(client: HttpClient) {
    this.client = client;
  }

  /** 人工暂停：agent 变更动作 desktop_paused 拒（观察类照常） */
  async pause(sessionId: string): Promise<ApiResponse<Object>> {
    const body: DesktopControlBody = { session_id: sessionId };
    return this.client.post<Object>('/computer/desktop/pause', body);
  }

  /** 恢复 agent 控制 */
  async resume(sessionId: string): Promise<ApiResponse<Object>> {
    const body: DesktopControlBody = { session_id: sessionId };
    return this.client.post<Object>('/computer/desktop/resume', body);
  }

  /** 人工接管：暂停位 + 前台租约人工持有 */
  async takeover(sessionId: string): Promise<ApiResponse<Object>> {
    const body: DesktopControlBody = { session_id: sessionId };
    return this.client.post<Object>('/computer/desktop/takeover', body);
  }

  /** 交还 Agent：清暂停位 + 剥夺任意租约持有者 */
  async release(sessionId: string): Promise<ApiResponse<Object>> {
    const body: DesktopControlBody = { session_id: sessionId };
    return this.client.post<Object>('/computer/desktop/release', body);
  }

  /** HM3 凭据卡提交：needs_credential → 凭据写入用户桶（加密落盘，只写不读） */
  async registerSshCredential(host: string, user: string, port: number,
                              keyText: string, password: string): Promise<ApiResponse<Object>> {
    const body: Record<string, Object> = {
      'host': host,
      'user': user,
      'port': port,
      'key_text': keyText,
      'password': password,
    } as Record<string, Object>;
    return this.client.post<Object>('/settings/ssh-credentials', body);
  }
}
