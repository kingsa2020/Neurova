# Neurova Helm Chart

Neurova AI Agent 框架的 Kubernetes 部署包。

## 前提条件

- Kubernetes 1.19+
- Helm 3.0+
- PV provisioner 支持（如果使用持久化存储）

## 安装

```bash
# 安装 Chart
helm install neurova ./helm/neurova

# 使用自定义配置安装
helm install neurova ./helm/neurova -f custom-values.yaml

# 安装到指定命名空间
helm install neurova ./helm/neurova --namespace neurova --create-namespace
```

## 配置

### 主要配置项

| 参数 | 描述 | 默认值 |
|------|------|--------|
| `backend.image.repository` | 后端镜像仓库 | `neurova/backend` |
| `backend.image.tag` | 后端镜像标签 | 空（跟随 `Chart.appVersion`） |
| `backend.replicaCount` | 后端副本数 | `1` |
| `backend.service.type` | 后端服务类型 | `ClusterIP` |
| `backend.service.port` | 后端服务端口 | `9527` |
| `backend.resources.requests.cpu` | CPU 请求 | `500m` |
| `backend.resources.requests.memory` | 内存请求 | `1Gi` |
| `backend.resources.limits.cpu` | CPU 限制 | `2000m` |
| `backend.resources.limits.memory` | 内存限制 | `4Gi` |
| `database.persistence.enabled` | 启用持久化存储 | `true` |
| `database.persistence.size` | 存储大小 | `10Gi` |
| `database.persistence.mountPath` | 数据卷挂载路径；同时驱动应用数据根与默认库路径 | `/app/data` |
| `database.dbPath` | 显式数据库路径；留空跟随 `mountPath`（`<mountPath>/neurova.db`） | `""` |
| `auth.jwtSecret` | JWT 签名密钥（生产必须显式提供） | `""` |
| `auth.requireJwtSecret` | 多副本时强制要求 jwtSecret（渲染期 fail-fast） | `false` |
| `auth.globalAuth` | 全局鉴权总闸：off/shadow/enforce（生产模板默认 enforce） | `enforce` |
| `logging.json` | 结构化 JSON 日志 | `true` |
| `cors.origins` | 跨域来源列表（留空走应用内默认） | `[]` |
| `ingress.enabled` | 启用 Ingress | `false` |
| `hpa.enabled` | 启用自动扩缩容 | `false` |

### 高级配置

#### 全局鉴权总闸

`NEUROVA_GLOBAL_AUTH` 在 Helm/Compose 生产模板默认 `enforce`（C1/NEW-X-1），
由 `GlobalAuthMiddleware` 对白名单外路径强制登录态；需要临时观察或回退时显式设
`auth.globalAuth=shadow/off`。把部署收口到 `enforce` 前必须完成两件前置条件：补全 `PUBLIC_EXACT_PATHS` 精确白名单
（健康/指标/登录等公开路径，不做前缀扩散），并完成前端调用凭证审计（所有前端请求带
Bearer，SSE 走 fetch 请求头而非 EventSource）。M-07 已把负一屏/店铺/通知/图谱读/统计
的裸端点收紧为严格登录或属主门，但其它历史面仍依赖该开关，`enforce` 是唯一的最终总闸。

#### 环境变量

```yaml
backend:
  env:
    - name: NEUROVA_PORT
      value: "9527"
    - name: NEUROVA_ENV
      value: "production"
    - name: NEUROVA_LOG_LEVEL
      value: "INFO"
```

#### 持久化存储

```yaml
database:
  persistence:
    enabled: true
    existingClaim: "neurova-data-pvc"
    storageClass: "standard"
    size: 20Gi
    mountPath: /app/data
```

#### Ingress 配置

```yaml
ingress:
  enabled: true
  className: nginx
  annotations:
    nginx.ingress.kubernetes.io/rewrite-target: /
  hosts:
    - host: neurova.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - secretName: neurova-tls
      hosts:
        - neurova.example.com
```

#### 自动扩缩容

Chart 默认持久化为嵌入式 SQLite + ReadWriteOnce 卷，**多副本/扩缩容会损坏数据**，
模板在 `database.persistence.enabled=true` 时对 `backend.replicaCount>1` 与
`hpa.enabled=true` 直接渲染期失败。只有改用外部数据库并关闭本 Chart 的持久化卷后，
才可启用下面的 HPA 配置：

```yaml
database:
  persistence:
    enabled: false
hpa:
  enabled: true
  minReplicas: 2
  maxReplicas: 10
  targetCPUUtilizationPercentage: 80
  targetMemoryUtilizationPercentage: 80
```

## 升级

```bash
# 升级 Chart
helm upgrade neurova ./helm/neurova

# 使用新的配置文件升级
helm upgrade neurova ./helm/neurova -f custom-values.yaml

# 回滚到上一个版本
helm rollback neurova
```

## 卸载

```bash
# 卸载 Chart
helm uninstall neurova

# 删除 PersistentVolumeClaim（可选）
kubectl delete pvc neurova-data-neurova-0
```

## 故障排查

### 查看 Pod 状态

```bash
kubectl get pods -l app.kubernetes.io/name=neurova
```

### 查看日志

```bash
# 后端日志
kubectl logs -f deployment/neurova-backend

# 前端日志（如果启用）
kubectl logs -f deployment/neurova-frontend
```

### 进入 Pod 调试

```bash
kubectl exec -it deployment/neurova-backend -- /bin/bash
```

### 检查服务状态

```bash
kubectl get svc -l app.kubernetes.io/name=neurova
kubectl get ingress -l app.kubernetes.io/name=neurova
```

## 架构说明

### 组件

- **Backend**: FastAPI 应用，提供 REST API 和 WebSocket 服务
- **Frontend**（可选）: Vue 3 前端，生产模式下由后端服务静态文件
- **Database**: SQLite 数据库，存储 Agent 数据和记忆
- **ConfigMap**: 应用配置
- **Secret**: 敏感信息（JWT / WS / 主恢复口令等）

### 端口

- **9527**: 后端 API 服务端口
- **8100**: 前端开发服务器端口（仅开发模式）

### 存储

- `<database.persistence.mountPath>`（默认 `/app/data`）：应用数据根与 SQLite 数据库存储；
  Deployment 卷挂载、ConfigMap 的 `NEUROVA_DATA_DIR` 与默认 `NEUROVA_DB_PATH` 均跟随该键，
  修改挂载路径时三者同步移动
- `/app/logs`: 应用日志
- `/app/config`: 运行时配置资产（`config/cors.json` / `config/llm_presets/`），**由镜像自带**；
  Chart 不挂 ConfigMap 到此路径（会遮蔽镜像内资产，见门禁 R12）

## 生产环境建议

1. **启用持久化存储**: 确保数据持久化（SQLite + RWO 卷必须保持单副本）
2. **配置 Ingress**: 使用 Ingress 控制器暴露服务
3. **配置资源限制**: 避免资源耗尽
4. **启用健康检查**: 确保服务可用性
5. **配置 Secret**: 安全存储 JWT/WS/主恢复口令；LLM 模型与密钥在应用内配置页写入
   `<数据根>/llm/providers.json`，Helm 不再维护死 API Key 配置
6. **监控和日志**: 集成 Prometheus 和日志收集系统

## 许可证

MIT + NO CLAUDE License (MITNC-1.0) — 完整条款见仓根 [LICENSE](../../LICENSE)。
## 与 Docker Compose 的一致性

本 Chart 与 `docker-compose.yml` 共享同一套接线契约，由
`scripts/ci/deploy_config_consistency_check.py` 常驻校验（CI 双侧 + 每周一 crontab 巡检）：

- 端口：`9527`（后端）/ `8100`（前端）
- 健康检查：`/health`，周期 30s、超时 5s、启动宽限 30s、失败阈值 3
- 后端资源：requests `500m`/`1Gi`，limits `2000m`/`4Gi`
- 镜像：后端 Python 3.12（受保护子集单腿即此版本，事实源为 `Dockerfile` 的 `FROM`）；appVersion 跟随 `neurova.__version__`
- 持久化：`database.persistence.enabled=true` 时数据卷必须是 PVC（`<fullname>-data`）

改任一侧前先跑：

```bash
python scripts/ci/deploy_config_consistency_check.py
```
