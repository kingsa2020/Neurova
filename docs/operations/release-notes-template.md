# Neurova {{VERSION}} 发布说明

> 版本：`{{CODE_VERSION}}`（tag `{{VERSION}}`）｜日期：{{DATE}}｜提交：`{{COMMIT}}`（`{{COMMIT_SHORT}}`）
> 发布清单：`release-manifest.json`（生成命令：`python scripts/generate_release_manifest.py --tag {{VERSION}} --output release-manifest.json`）

## 本次解决什么

{{SUMMARY}}

## 谁应升级 / 升级建议

{{UPGRADE_ADVICE}}

## 破坏性变更与兼容性

{{BREAKING_CHANGES}}

## 验证命令

```bash
{{VERIFY_COMMANDS}}
```

## 安装

```bash
{{INSTALL_COMMAND}}
```

## 贡献者

{{CONTRIBUTORS}}

## 对比与文档

- 变更对比：{{COMPARE_URL}}
- 发布说明目录：[docs/releases/README.md](https://github.com/kingsa2020/Neurova/blob/{{VERSION}}/docs/releases/README.md)
- 回滚手册：[docs/operations/release-rollback.md](https://github.com/kingsa2020/Neurova/blob/{{VERSION}}/docs/operations/release-rollback.md)
- 文档总索引：[docs/INDEX.md](https://github.com/kingsa2020/Neurova/blob/{{VERSION}}/docs/INDEX.md)
- 项目说明：[README.md](https://github.com/kingsa2020/Neurova/blob/{{VERSION}}/README.md)

<!-- 模板说明：本文件由 create_github_release.py 读取并替换双花括号占位符；
     发版前把渲染结果另存为 docs/releases/<version>.md，并附 release-manifest.json。 -->
