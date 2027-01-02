# 发布回滚手册（Release Rollback）

> 适用对象：按发布最小闭环产出的版本（`release-manifest.json` + `docs/releases/` 发布说明）。
> 原则：回滚是可验证动作，不是口头操作；先确认数据兼容性，再切代码与依赖，最后用真实健康检查收口。

## 1. 发布前必须留下的回滚前提

1. **生成并留存发布清单**（记录版本、tag、commit、tree、门禁结果、产物 sha256）：
   ```bash
   python scripts/generate_release_manifest.py --tag v<version> --output release-manifest.json
   ```
   发布前确认 `gates` 中每个门禁都有真实结果（`not_collected` 为未收集占位），
   且 `artifacts[].sha256` 与待分发文件一致。
2. **备份数据根**（默认仓库 `data/`，或 `NEUROVA_DATA_DIR` 指向的目录）：
   - 知识事实库使用 sqlite3 一致性备份（建议在停写窗口执行）：
     ```bash
     python scripts/backup_knowledge_db.py --source data/knowledge/knowledge_facts.db --output data/knowledge/knowledge_facts.pre_<version>.db
     ```
   - 其余 `data/` 文件按宿主备份策略整体备份；`data/backup_signing.key` 一并纳入宿主级备份
     （见 `SECURITY.md` 密钥管理）。
3. **记录上一稳定版本**：保存上一版 tag、其 `release-manifest.json` 与产物 sha256；
   确认上一版 commit 可用 `git rev-parse <previous-tag>` 取到。

## 2. 回滚步骤

1. **停止服务**：停止后端（以及需要时的前端）进程或容器，避免回滚过程中继续写库。
   - 本机启动器：结束 `start.py` 启动的后端/前端进程（或 `python start.py --restart` 走交互式重启）。
   - Docker Compose：`docker compose stop backend frontend`。
2. **切回上一稳定代码版本**：
   ```bash
   git fetch --tags
   git checkout <previous-tag>
   git rev-parse HEAD
   ```
   核对 `git rev-parse HEAD` 等于上一版 `release-manifest.json` 的 `commit`。
   - Docker Compose 部署必须从切回后的旧 checkout 重建后端镜像（`Dockerfile` 把 `neurova/` COPY 进镜像，compose 未挂载宿主源码；只切 checkout 后直接 `up -d` 会复用旧容器/新版镜像）：
     ```bash
     docker compose build --no-cache backend
     ```
3. **重装锁定依赖**：
   ```bash
   pip install -r requirements-full.lock
   ```
4. **数据兼容校验（先只读检测，再决定是否恢复备份）**：
   ```bash
   python -m neurova.core.db_upgrade --data-dir <data-root> --dry-run --json
   ```
   - 输出 `pending` 中 `mode: "downgrade"` 表示某库的 `PRAGMA user_version` 高于旧代码迁移链的
     `latest_version(domain)`；旧代码启动会抛 `SchemaVersionError` 拒绝降级运行
     （见 `neurova/core/db_migration.py` 的防降级规则）。**不要手工改小 `user_version`**。
   - 若发布期间执行过 schema 迁移（存在 `mode: "downgrade"` 或旧代码不认识的表/列），
     用第 1 节备份恢复对应库（知识事实库用备份文件替换；其余按 `data/` 备份恢复）。
     备份信任模型见 `neurova/backup/trust.py`：Ed25519 签名 zip，FOREIGN 无条件拒绝 restore，
     LEGACY 需显式 trust；不得绕过信任门。
   - 恢复后再次执行只读检测，确认 `pending` 为空（或仅剩旧版本不读取的新库，按需归档）。
5. **启动并验证**：
   ```bash
   python start.py --backend
   curl -fsS http://127.0.0.1:9527/health
   python start.py --check
   ```
   - Docker Compose 部署：`docker compose up -d --force-recreate backend`（需要前端开发容器时追加 `frontend`），并核对容器内代码版本：
     ```bash
     docker compose exec backend python -c "import neurova; print(neurova.__version__)"
     ```
   前端按部署方式启动（`python start.py --frontend` 或 Compose development profile）。
6. **产物与清单核对**：
   ```bash
   python scripts/generate_release_manifest.py --tag v<previous-version>
   ```
   对照存档的上一版 `release-manifest.json` 检查 `commit` / `tree` 一致；
   对已分发产物复算 sha256（Linux/macOS：`sha256sum <artifact>`；Windows PowerShell：
   `Get-FileHash -Algorithm SHA256 <artifact>`）并与旧清单 `artifacts[].sha256` 比对。

## 3. 验证命令汇总

```bash
python scripts/ci/docs_facts_check.py --check
python scripts/generate_release_manifest.py --tag v<version>
python -m neurova.core.db_upgrade --data-dir <data-root> --dry-run --json
curl -fsS http://127.0.0.1:9527/health
python start.py --check
python -m pytest tests/e2e/test_backend_boot.py -q --timeout 240
```

> 所有 Python 命令使用项目 `.venv` 解释器（Windows `.venv\Scripts\python.exe`，Linux/macOS `.venv/bin/python`）。
> 若回滚涉及 GitHub Release / tag 的对外处置，由维护者确认后操作；不要删除可能已被下游引用的 tag。

## 4. 回滚后记录

- 在发布说明目录记录回滚原因、影响版本、恢复的备份文件与校验结果。
- 若数据兼容校验触发 `SchemaVersionError`，把对应迁移域与备份恢复过程登记到下一次发布说明的
  「破坏性变更与兼容性」章节，避免下次发布重复踩坑。
