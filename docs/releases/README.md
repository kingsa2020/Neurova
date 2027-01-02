# 发布说明目录（Releases）

本目录存放每个版本的发布说明：每次发版新增 `<version>.md`（例如 `v1.0.1-beta3.md`），历史版本不覆盖。

- 发布说明模板：[docs/operations/release-notes-template.md](../operations/release-notes-template.md)
  - 模板要点：版本/日期、本次解决什么、谁应升级、破坏性变更、验证命令、安装、贡献者、对比与文档。
  - `create_github_release.py` 发版时读取模板并填充占位符；本地预览（不调用 GitHub API）：
    ```bash
    python create_github_release.py --render-notes
    ```
- 回滚手册：[docs/operations/release-rollback.md](../operations/release-rollback.md)
- 发布清单：`python scripts/generate_release_manifest.py --tag v<version> --output release-manifest.json`
  （输出版本、commit、tree、关键门禁结果与产物 sha256 列表）。
- 版本单一事实源：`neurova/__init__.py` 的 `__version__`；`SECURITY.md` 支持版本表与
  `docs/CONTEXT.md` 版本读数由 `scripts/ci/docs_facts_check.py --write` 生成，CI `--check` 拦截漂移。
