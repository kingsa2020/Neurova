/**
 * AuthStore - 认证状态存储
 *
 * 凭证按 serverId 分仓，并与该档案的规范化 origin 绑定。
 * access_token 仅内存；refresh_token / wsToken / pairingId / deviceSecret 沿用既有
 * StorageAdapter 持久化，不引入新的明文存储。切换档案立即摘除 HttpClient bearer，
 * 只有协议、主机、端口完全匹配时才重新装配。
 */
import { StateManager } from '../StateManager';
import { User, AuthTokens } from '../../types';
import { EventBus } from '../../bus/EventBus';
import { HttpClient } from '../../api/HttpClient';
import { AuthApi } from '../../api/modules/AuthApi';
import { StorageAdapter } from '../../adapters/StorageAdapter';
import { encryptVaultValue, decryptVaultValue } from '../../adapters/SecureVaultCrypto';
import { isSealedEnvelope, evaluateClearResidue } from '../../adapters/SecureVaultAdapter';
import { Logger } from '../../logger/Logger';
import { ServerProfiles, ServerProfile } from '../../config/ServerProfiles';
import { UnauthorizedRefreshGate } from './AuthSessionPolicy';

const KEY_ACCESS_TOKEN = 'auth:access_token';
const KEY_REFRESH_TOKEN = 'auth:refresh_token';
const KEY_USER = 'auth:user';
const KEY_WS_TOKEN = 'auth:ws_token';
const KEY_WS_URL = 'auth:ws_url';
const KEY_DEVICE_SECRET = 'auth:device_secret';
const KEY_PAIRING_ID = 'auth:pairing_id';
const LEGACY_KEYS: string[] = [
  KEY_ACCESS_TOKEN, KEY_REFRESH_TOKEN, KEY_USER, KEY_WS_TOKEN, KEY_WS_URL, KEY_DEVICE_SECRET, KEY_PAIRING_ID,
];

/** MOB-02（审计）：进入 huks 加密分仓的字段——persist 前密封，读后解密封 */
const VAULT_FIELDS: string[] = ['device_secret', 'refresh_token', 'ws_token', 'pairing_id'];
function needsVault(field: string): boolean {
  return VAULT_FIELDS.includes(field);
}

interface ServerCredentialSnapshot {
  origin: string;
  refreshToken: string;
  wsToken: string;
  wsUrl: string;
  pairingId: string;
  deviceSecret: string;
}

/** URL origin 单源：忽略路径/query，保留协议、小写主机与显式端口；默认端口归一。 */
function normalizeOrigin(raw: string): string {
  const match = /^(https?):\/\/([^/?#]+)(?:[/?#]|$)/i.exec(raw.trim());
  if (!match) return '';
  const scheme = match[1].toLowerCase();
  const authority = match[2].slice(match[2].lastIndexOf('@') + 1);
  let host = '';
  let portText = '';
  if (authority.startsWith('[')) {
    const end = authority.indexOf(']');
    if (end < 0) return '';
    host = authority.slice(0, end + 1).toLowerCase();
    const rest = authority.slice(end + 1);
    if (rest.length > 0) {
      if (!rest.startsWith(':')) return '';
      portText = rest.slice(1);
    }
  } else {
    const colon = authority.indexOf(':');
    if (colon >= 0) {
      if (authority.indexOf(':', colon + 1) >= 0) return '';
      host = authority.slice(0, colon).toLowerCase();
      portText = authority.slice(colon + 1);
    } else {
      host = authority.toLowerCase();
    }
  }
  if (host.length === 0) return '';
  const defaultPort = scheme === 'https' ? 443 : 80;
  let port = defaultPort;
  if (portText.length > 0) {
    if (!/^\d+$/.test(portText)) return '';
    port = Number(portText);
    if (port < 1 || port > 65535) return '';
  }
  return `${scheme}://${host}:${port}`;
}

function scopedKey(serverId: string, field: string): string {
  return `auth:server:${encodeURIComponent(serverId)}:${field}`;
}

export class AuthStore {
  private static guardedClient: HttpClient | null = null;
  private static unauthorizedHandlerInstalled: boolean = false;
  private state: StateManager = StateManager.getInstance();
  private bus: EventBus = EventBus.getInstance();
  private storage: StorageAdapter = StorageAdapter.getInstance();
  private logger: Logger = Logger.getInstance();
  private activeServerId: string = '';
  private activeOrigin: string = '';
  private refreshGate: UnauthorizedRefreshGate = new UnauthorizedRefreshGate();
  private writeEpoch: number = 0;
  private pendingWrites: Set<Promise<void>> = new Set();

  constructor() {
    this.installHttpGuard();
    this.installUnauthorizedHandler();
  }

  private installHttpGuard(): void {
    const client = HttpClient.getInstance();
    if (AuthStore.guardedClient === client) return;
    client.addInterceptor({
      before: (headers: Record<string, string>) => { this.applyOriginGuard(headers); },
    });
    AuthStore.guardedClient = client;
  }

  /** C10 / H-04：统一消费 401——单飞刷新一次，失败则本地登出（不递归 refresh 自身 401）。 */
  private installUnauthorizedHandler(): void {
    if (AuthStore.unauthorizedHandlerInstalled) return;
    AuthStore.unauthorizedHandlerInstalled = true;
    const handler = (data: Object): void => {
      const payload = data as Record<string, Object>;
      const url = String(payload['url'] ?? '');
      if (!this.refreshGate.tryStart(url)) return;
      this.handleUnauthorized().then(
        () => { this.refreshGate.finish(); },
        (e: Error) => {
          this.refreshGate.finish();
          this.logger.error('AuthStore', '401 自动刷新异常', e);
        },
      );
    };
    this.bus.on('auth:unauthorized', handler);
  }

  private async handleUnauthorized(): Promise<void> {
    const serverId = this.resolveServerId();
    const origin = this.activeOrigin;
    const refresh = this.refreshToken;
    if (serverId.length === 0 || origin.length === 0 || refresh.length === 0) {
      await this.logout(false);
      return;
    }
    try {
      const api = new AuthApi(HttpClient.getInstance());
      const refreshed = await api.refresh(refresh);
      if (this.activeServerId !== serverId || this.activeOrigin !== origin) return;
      if (refreshed.code === 0 && refreshed.data) {
        this.setTokens(refreshed.data, serverId, origin);
        return;
      }
    } catch (e) {
      this.logger.warn('AuthStore', '401 自动刷新失败，转本地登出', e as Error);
    }
    await this.logout(false);
  }

  /** 在每次请求头装配前复核当前档案与 HTTP baseUrl；失配立即摘除 bearer。 */
  private applyOriginGuard(headers: Record<string, string>): void {
    const token = this.currentCredential('access_token');
    const requestOrigin = normalizeOrigin(HttpClient.getInstance().getBaseUrl());
    const serverId = this.resolveServerId();
    const allowed = serverId.length > 0 && this.activeOrigin.length > 0 &&
      requestOrigin === this.activeOrigin && token.length > 0;
    if (allowed) {
      headers['Authorization'] = `Bearer ${token}`;
      HttpClient.getInstance().setToken(token);
    } else {
      delete headers['Authorization'];
      HttpClient.getInstance().setToken('');
    }
  }

  private resolveServerId(): string {
    const active = ServerProfiles.getInstance().getActive();
    if (active) {
      const origin = normalizeOrigin(active.baseUrl);
      if (active.id !== this.activeServerId || origin !== this.activeOrigin) {
        this.activeServerId = active.id;
        this.activeOrigin = origin;
        this.syncHttpToken();
      }
    } else if (this.activeServerId.length > 0 || this.activeOrigin.length > 0) {
      this.activeServerId = '';
      this.activeOrigin = '';
      this.syncHttpToken();
    }
    return this.activeServerId;
  }

  /** 内存 origin 元数据必须与当前档案一致，避免同 serverId 改地址时沿用旧 token。 */
  private originMatches(serverId: string): boolean {
    return serverId.length > 0 && this.activeOrigin.length > 0 &&
      this.state.get<string>(scopedKey(serverId, 'origin'), '') === this.activeOrigin;
  }

  private currentCredential(field: string): string {
    const serverId = this.resolveServerId();
    if (!this.originMatches(serverId)) return '';
    return this.state.get<string>(scopedKey(serverId, field), '');
  }

  private syncHttpToken(): void {
    const client = HttpClient.getInstance();
    const token = this.activeServerId.length > 0 && this.originMatches(this.activeServerId)
      ? this.state.get<string>(scopedKey(this.activeServerId, 'access_token'), '') : '';
    if (token.length > 0 && normalizeOrigin(client.getBaseUrl()) === this.activeOrigin) {
      client.setToken(token);
    } else {
      client.setToken('');
    }
  }

  private targetBinding(serverId: string, origin: string): { serverId: string, origin: string } {
    const activeId = this.resolveServerId();
    const targetId = serverId.length > 0 ? serverId : activeId;
    const targetOrigin = origin.length > 0 ? normalizeOrigin(origin)
      : (targetId === activeId ? this.activeOrigin : normalizeOrigin(HttpClient.getInstance().getBaseUrl()));
    if (targetId.length === 0 || targetOrigin.length === 0) {
      throw new Error('尚未绑定终端档案，不能写入或读取凭证');
    }
    return { serverId: targetId, origin: targetOrigin };
  }

  get accessToken(): string {
    return this.currentCredential('access_token');
  }

  get refreshToken(): string {
    return this.currentCredential('refresh_token');
  }

  get user(): User | undefined {
    const id = this.resolveServerId();
    return this.originMatches(id) ? this.state.get<User>(scopedKey(id, 'user')) : undefined;
  }

  get isAuthenticated(): boolean {
    return this.accessToken.length > 0;
  }

  get wsToken(): string {
    return this.currentCredential('ws_token');
  }

  get wsUrl(): string {
    return this.currentCredential('ws_url');
  }

  get isPaired(): boolean {
    return this.wsToken.length > 0;
  }

  get deviceSecret(): string {
    return this.currentCredential('device_secret');
  }

  get pairingId(): string {
    return this.currentCredential('pairing_id');
  }

  private persistBatch(entries: Record<string, string>): void {
    const epoch = this.writeEpoch;
    this.trackWrite(this.persistBatchAsync(entries, epoch));
  }

  private trackWrite(task: Promise<void>): void {
    this.pendingWrites.add(task);
    task.then(
      () => { this.pendingWrites.delete(task); },
      (e: Error) => {
        this.pendingWrites.delete(task);
        this.logger.error('AuthStore', '持久化任务失败', e);
      },
    );
  }

  private async persistBatchAsync(entries: Record<string, string>, epoch: number): Promise<void> {
    const keys = Object.keys(entries);
    if (keys.length === 0) return;
    const sealed: Record<string, string> = {};
    for (const key of keys) {
      const field = key.split(':').pop() ?? '';
      // MOB-02：敏感字段进 huks 加密分仓——密封后与明文键合并单次落盘（NEW-MOB-5）
      sealed[key] = needsVault(field) ? await encryptVaultValue(entries[key]) : entries[key];
    }
    // C10 / H-13：登出已递增代次则丢弃迟到密封写入，不得复活凭据
    if (epoch !== this.writeEpoch) return;
    await this.storage.setMany(sealed);
  }

  private async drainPendingWrites(): Promise<void> {
    const pending: Promise<void>[] = [];
    this.pendingWrites.forEach((task: Promise<void>) => {
      pending.push(task.catch(() => {}));
    });
    await Promise.all(pending);
  }

  private async removeKeys(keys: string[]): Promise<void> {
    if (keys.length === 0) return;
    await this.storage.removeMany(keys);
  }

  /** MOB-02：敏感字段读密封值；旧明文走 migrate-on-read（密文回写即完成迁移） */
  private async readVaultCredential(serverId: string, field: string): Promise<string> {
    const key = scopedKey(serverId, field);
    const raw = await this.storage.get<string>(key, '');
    if (!isSealedEnvelope(raw)) {
      if (raw.length === 0) return ''; // 无值
      // migrate-on-read：旧明文值重密封回写（设备失陷面收敛的迁移入口）
      await this.storage.set<string>(key, await encryptVaultValue(raw));
      return raw;
    }
    return decryptVaultValue(raw);
  }

  private unpersistBatch(keys: string[]): void {
    if (keys.length === 0) return;
    this.trackWrite(this.removeKeys(keys));
  }

  /** 旧全局凭证无法证明属于哪台服务器，切换/恢复时淘汰，不做迁移。 */
  private async clearLegacyCredentials(): Promise<void> {
    LEGACY_KEYS.forEach((key: string) => {
      this.state.remove(key);
    });
    await this.removeKeys(LEGACY_KEYS);
  }

  /** 切换前同步摘 token；随后只恢复目标 serverId 且 origin 相符的持久化凭证。 */
  async activateServer(serverId: string, baseUrl: string): Promise<void> {
    HttpClient.getInstance().setToken('');
    await this.clearLegacyCredentials();
    if (serverId.length === 0) {
      this.activeServerId = '';
      this.activeOrigin = '';
      return;
    }
    const origin = normalizeOrigin(baseUrl);
    if (origin.length === 0) throw new Error('终端地址非法');
    this.activeServerId = serverId;
    this.activeOrigin = origin;
    this.syncHttpToken();
    await this.loadServerCredentials(serverId, origin);
  }

  private async loadServerCredentials(serverId: string, origin: string): Promise<void> {
    await this.storage.flush();
    const snapshot: ServerCredentialSnapshot = {
      // MOB-02：敏感字段走密封读（旧明文自动迁移回写）；地址类保持明文
      origin: await this.storage.get<string>(scopedKey(serverId, 'origin'), ''),
      refreshToken: await this.readVaultCredential(serverId, 'refresh_token'),
      wsToken: await this.readVaultCredential(serverId, 'ws_token'),
      wsUrl: await this.storage.get<string>(scopedKey(serverId, 'ws_url'), ''),
      pairingId: await this.readVaultCredential(serverId, 'pairing_id'),
      deviceSecret: await this.readVaultCredential(serverId, 'device_secret'),
    };
    if (this.activeServerId !== serverId || this.activeOrigin !== origin) return;
    if (snapshot.origin.length === 0 || snapshot.origin !== origin) {
      if (snapshot.origin.length > 0) await this.clearServerCredentials(serverId, true);
      return;
    }
    this.setOrRemove(scopedKey(serverId, 'refresh_token'), snapshot.refreshToken);
    this.setOrRemove(scopedKey(serverId, 'ws_token'), snapshot.wsToken);
    this.setOrRemove(scopedKey(serverId, 'ws_url'), snapshot.wsUrl);
    this.setOrRemove(scopedKey(serverId, 'pairing_id'), snapshot.pairingId);
    this.setOrRemove(scopedKey(serverId, 'device_secret'), snapshot.deviceSecret);
    this.state.set(scopedKey(serverId, 'origin'), snapshot.origin);
    this.syncHttpToken();
  }

  private setOrRemove(key: string, value: string): void {
    if (value.length > 0) this.state.set(key, value);
    else this.state.remove(key);
  }

  setTokens(tokens: AuthTokens, serverId: string = '', origin: string = ''): void {
    const target = this.targetBinding(serverId, origin);
    const originKey = scopedKey(target.serverId, 'origin');
    const refreshKey = scopedKey(target.serverId, 'refresh_token');
    this.state.set(scopedKey(target.serverId, 'access_token'), tokens.access_token);
    this.state.set(refreshKey, tokens.refresh_token);
    this.state.set(originKey, target.origin);
    const entries: Record<string, string> = {};
    entries[originKey] = target.origin;
    entries[refreshKey] = tokens.refresh_token;
    this.persistBatch(entries);
    if (target.serverId === this.activeServerId) this.syncHttpToken();
  }

  setUser(user: User): void {
    const id = this.resolveServerId();
    if (id.length === 0) return;
    this.state.set(scopedKey(id, 'user'), user);
    this.bus.emit('user:login', user);
  }

  setWsPairing(wsToken: string, wsUrl: string, serverId: string = '', origin: string = ''): void {
    const target = this.targetBinding(serverId, origin);
    const originKey = scopedKey(target.serverId, 'origin');
    const wsTokenKey = scopedKey(target.serverId, 'ws_token');
    const wsUrlKey = scopedKey(target.serverId, 'ws_url');
    this.state.set(wsTokenKey, wsToken);
    this.state.set(wsUrlKey, wsUrl);
    this.state.set(originKey, target.origin);
    const entries: Record<string, string> = {};
    entries[originKey] = target.origin;
    entries[wsTokenKey] = wsToken;
    entries[wsUrlKey] = wsUrl;
    this.persistBatch(entries);
    if (target.serverId === this.activeServerId) {
      const payload: PairingSuccessPayload = { wsToken, wsUrl };
      this.bus.emit('pairing:success', payload);
    }
  }

  setDeviceIdentity(pairingId: string, deviceSecret: string, serverId: string = '', origin: string = ''): void {
    const target = this.targetBinding(serverId, origin);
    const originKey = scopedKey(target.serverId, 'origin');
    const pairingKey = scopedKey(target.serverId, 'pairing_id');
    const secretKey = scopedKey(target.serverId, 'device_secret');
    this.state.set(pairingKey, pairingId);
    this.state.set(secretKey, deviceSecret);
    this.state.set(originKey, target.origin);
    const entries: Record<string, string> = {};
    entries[originKey] = target.origin;
    entries[pairingKey] = pairingId;
    entries[secretKey] = deviceSecret;
    this.persistBatch(entries);
  }

  /** 冷启动只恢复当前档案；持久化 origin 与档案不一致时清除该仓，不拿旧 token 续签。 */
  async restore(): Promise<void> {
    const serverId = this.resolveServerId();
    HttpClient.getInstance().setToken('');
    await this.clearLegacyCredentials();
    if (serverId.length === 0) return;
    const origin = this.activeOrigin;
    await this.loadServerCredentials(serverId, origin);
    if (this.activeServerId !== serverId || this.activeOrigin !== origin) return;
    if (this.accessToken.length > 0) return;
    const refreshToken = this.refreshToken;
    if (refreshToken.length === 0) return;
    const api = new AuthApi(HttpClient.getInstance());
    try {
      const refreshed = await api.refresh(refreshToken);
      if (this.activeServerId !== serverId || this.activeOrigin !== origin) return;
      if (refreshed.code !== 0 || !refreshed.data) {
        await this.clearServerCredentials(serverId, false);
        return;
      }
      this.setTokens(refreshed.data, serverId, origin);
      const me = await api.me();
      if (this.activeServerId === serverId && me.code === 0 && me.data) this.setUser(me.data);
    } catch (e) {
      this.logger.error('AuthStore', '冷启动续签失败，清除本地凭证', e as Error);
      await this.clearServerCredentials(serverId, false);
    }
  }

  private async clearServerCredentials(serverId: string, includePairing: boolean): Promise<void> {
    const fields: string[] = ['access_token', 'refresh_token', 'user'];
    if (includePairing) fields.push('ws_token', 'ws_url', 'pairing_id', 'device_secret', 'origin');
    const keys: string[] = [];
    fields.forEach((field: string) => {
      const key = scopedKey(serverId, field);
      this.state.remove(key);
      keys.push(key);
    });
    await this.removeKeys(keys);
    if (serverId === this.activeServerId) this.syncHttpToken();
  }

  /** 删除档案时调用：清掉该 serverId 的内存与持久化凭证。 */
  forgetServer(serverId: string): void {
    this.clearServerCredentials(serverId, true).catch((e: Error) => {
      this.logger.error('AuthStore', '清除档案凭证失败', e);
    });
  }

  /** 登出保持全终端清理语义；H-05 先调后端 /auth/logout，H-13 排空旧写入后再清。 */
  async logout(notifyBackend: boolean = true): Promise<void> {
    const refreshToken = this.refreshToken;
    this.writeEpoch++;
    await this.drainPendingWrites();
    if (notifyBackend) {
      try {
        const api = new AuthApi(HttpClient.getInstance());
        await api.logout(refreshToken);
      } catch (e) {
        this.logger.warn('AuthStore', '后端登出失败（继续本地清理）', e as Error);
      }
    }
    const ids: Set<string> = new Set<string>();
    const activeId = this.resolveServerId();
    if (activeId.length > 0) ids.add(activeId);
    ServerProfiles.getInstance().getList().forEach((p: ServerProfile) => { ids.add(p.id); });
    HttpClient.getInstance().setToken('');
    await this.clearLegacyCredentials();
    for (const id of ids) {
      await this.clearServerCredentials(id, true);
    }
    // 审核整改（MOB-02 欠账）：清除后逐仓验证，残留重清一次，仍残留显式上报
    await this.verifyLogoutCleanup(ids);
    this.bus.emit('user:logout', new Object());
  }

  /**
   * 登出清理验证（MOB-02"清除失败显式提示/重试"）：残留字段重清一次，
   * 仍残留则发 vault:clear_failed 事件供 UI 显式提示（不再静默吞）。
   */
  private async verifyLogoutCleanup(ids: Set<string>): Promise<void> {
    const storage = this.storage;
    for (const id of ids) {
      const fields = ['refresh_token', 'ws_token', 'pairing_id', 'device_secret', 'ws_url', 'origin'];
      const readBack = async (field: string): Promise<string> => {
        return await storage.get<string>(scopedKey(id, field), '');
      };
      let residue = await evaluateClearResidue(fields, readBack);
      if (residue.length > 0) {
        // 重清一次（重试语义）
        const retryKeys: string[] = [];
        residue.forEach((field: string) => {
          const key = scopedKey(id, field);
          this.state.remove(key);
          retryKeys.push(key);
        });
        try {
          await this.removeKeys(retryKeys);
        } catch (e) {
          this.logger.error('AuthStore', '残留重清失败', e as Error);
        }
        residue = await evaluateClearResidue(fields, readBack);
      }
      if (residue.length > 0) {
        this.bus.emit('vault:clear_failed', {
          'serverId': id,
          'fields': residue,
        } as Record<string, Object>);
        this.logger.error('AuthStore', `登出清理残留（serverId=${id}）：${residue.join(',')}`);
      }
    }
  }
}

/** 配对成功事件载荷 */
export interface PairingSuccessPayload {
  wsToken: string;
  wsUrl: string;
}
