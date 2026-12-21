# Library Sync 历史版本与恢复指南

每个版本链接进入对应 GitHub Release。请优先下载 Assets 中名称带版本号的安装文件。自动生成的 Source code 压缩包来自标签，不能直接作为可安装的 XPI。历史补录的 Git 提交和发布时间表示归档时间。各版详细行为见 [更新记录](CHANGELOG.md)。

| 版本 | 可恢复的本地发行材料 | 主要变化 |
|---|---|---|
| [beta.26](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.26) | XPI、源码、Windows、macOS、依赖源码 | 新增同步将可识别的第一作者姓和名合并为全名键，保留年份、期刊缩写、短标题及尾缀 |
| [beta.25](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.25) | XPI、源码、Windows、macOS、依赖源码 | 默认本地提取 PDF 文字 |
| [beta.24](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.24) | XPI、源码、Windows、macOS、依赖源码 | 批量与单篇全文质检支持安全暂停和按块恢复 |
| [beta.23](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.23) | XPI、源码、Windows、macOS、依赖源码 | 历史任务同时显示原批次验收数和当前验收数 |
| [beta.22](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.22) | XPI、源码、Windows、macOS、依赖源码 | 单篇诊断标出中英文对应的空标题 |
| [beta.21](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.21) | XPI、源码、Windows、macOS、依赖源码 | 打开面板后自动连接或启动本机后台 |
| [beta.20](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.20) | XPI、源码、Windows、macOS、依赖源码 | 单篇对话可根据验收单元自行查阅中英文、检索全文，直接按用户指令修改译文并完成本篇登记与索引 |
| [beta.19](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.19) | XPI、源码、Windows、macOS、依赖源码 | 在单篇诊断里新增 API 交互审阅 |
| [beta.18](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.18) | XPI、源码、Windows、macOS、依赖源码 | 新增同步逐篇隔离附件准备错误 |
| [beta.17](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.17) | XPI、源码、Windows、macOS、依赖源码 | 将已验收的阅读维护、手动配图与单篇登记修复整理为新版本，并更新全部界面资源版本标识，避免升级后沿用旧缓存 |
| [beta.16](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.16) | XPI、源码、Windows、macOS、依赖源码 | 2026-11-20：增加“保留当前版本，转为人工维护”，确认后保留正文、译文、笔记和截图，停止自动选择与自动修复，可从历史任务撤销；人工维护不等于机器 QA 通过 |
| [beta.15](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.15) | XPI、源码、Windows | 独立验收补修：多文件发布失败完整回滚，撤回原先不存在的新文件；备份与事务记录支持失败恢复 |
| [beta.14](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.14) | XPI | 版本一致性改为单一来源并强制校验：`manifest.json` 是唯一版本源，XPI 构建器、面板资源 `?v=`、面板显示版本、面板对话框 URL、诊断版本与 REL |
| [beta.13](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.13) | XPI | 新增 `zcode` 服务商（ZCode 登录）：质检与翻译可直接复用本机 ZCode 的 GLM 登录，Start / Coding Plan 订阅由 ZCode 自动 |
| [beta.12](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.12) | XPI | 同步统一附件文件名与 Zotero 显示标题，已命名的正本也会修正“Full Text PDF”等旧标题 |
| [beta.11](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.11) | XPI | 翻译后的公式格式整理保留英文对照，分块编号与论文原有段落编号分别解析，子图标签和图片由程序保留 |
| [beta.10](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.10) | XPI | Windows 上的文献步骤锁现在跟随 worker 进程释放 |
| [beta.9](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.9) | XPI、源码 | 检测结果、逐篇包含/翻译勾选与模型设置分离：检测后修改 API、模型或参数不再清空候选与选择，只标记“预演绑定待更新”；保存新模型配置后经新增的 `/v1/preview |
| [beta.8](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.8) | XPI、源码、Windows | 同济模型 ID 在预演和执行前按账号模型列表核对大小写 |
| [beta.7](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.7) | XPI、源码、Windows | 新增独立的同济校内 API 提供方及加密 Key，质检和翻译分别选择；已有 GLM、DeepSeek、MinerU 配置保留 |
| [beta.6](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.6) | XPI、源码、Windows | 普通同步（不勾「重新检测 / 更换全文 PDF」）新增与 beta.5 换源分支同一规则的安全接续：文献目录里未质检的未提交原文，只有当独立持久化历史 `kind=run |
| [beta.5](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.5) | XPI、源码、Windows | 修复同一次失败后的重试被误判为“待更换文献有预存未提交改动”：授权只来自持久化的历史运行回执（`kind=run` 记录：同 item key、同来源 PDF SHA-2 |
| [beta.4](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.4) | XPI、源码、Windows | 获取模型列表时，GLM 在线读取官方公开文档，并按通用 API / Coding Plan 地址分开候选；文档不可达时明确标记缓存或内置目录，不冒充账号权限列表 |
| [beta.3](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.3) | XPI、源码、Windows | 增加逐模型 Thinking、Reasoning effort、输出上限、上下文、Timeout 等参数解释和官方参考链接 |
| [beta.2](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.2) | XPI、源码、Windows | 修复只更新 XPI 时，自动填入尚未安装的 Windows 后台目录的问题；自动发现只采用同时存在后台脚本和 pythonw.exe 的安装 |
| [beta.1](https://github.com/kzhangsci/zotero-library-sync/releases/tag/v0.2.0-beta.1) | XPI、源码、Windows | 增加独立 Windows 嵌入式 Python 安装包与显式 allowlist 源码包 |

## 如何选择文件

- 日常使用优先选择最新同版 XPI 与系统后台。Windows 安装包带有内嵌运行时，macOS 包按平台说明使用。只恢复旧插件时也应核对后台版本和能力。
- beta.10 到 beta.14 只找到了原始 XPI。相关标签只包含解压的插件前端和范围说明，没有配套后台快照。beta.9 保留源码和 XPI。
- beta.8 有两份不同的源码压缩包。原线上文件保留，补录的本地文件名增加 source-local-original。旧版源码中的 NOT_PUBLISHED 反映原构建时点。原有 beta.8、beta.9、beta.15 的发布说明与标签保留。
- 早期 Windows 包的运行依赖与通知可参照 [对应源码说明](THIRD_PARTY_SOURCE_GUIDE.md) 和 beta.16 的第三方源码包，原包保留历史许可材料。
- 先校验文件的 SHA-256。历史包清单见 [原始归档摘要](ARCHIVE-SHA256.txt)，其中每行路径为标签和该版 Release 资产名。beta.26 及以后检查各自的发布页。
- 如需从源码重建，先阅读该版本构建与依赖说明，再在独立目录验证。不要把用户的配置、数据目录、凭据和文献放入公开仓库。
