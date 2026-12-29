# 牛马工作台

内部工具的统一 PySide6 单窗口客户端：

| 模块 | 原工具 | 状态 |
|---|---|---|
| 合同下发 | `contract_dispatch` | 已接入 |
| 知识库发布 | `confluence_publisher` | 已接入 |
| 版本 Issue 汇总 | `git_release_issue_tracker` | 已接入 |
| 数据库备份与对比 | `db_diff_sync_tool` | 已接入 |
| 常用 SQL 管理 | 新增 | 已接入 |
| 提示词工坊 | `ContextForge Desktop`（Electron/Vue 独立版） | 已接入（v0.8.0 融合） |
| 公共配置 | 新增 | 已接入（v0.9.0：知识库 / GitLab / AI API Key 共享配置） |

## 目录结构

```
niuma_workbench/
├─ main.py                      # 应用入口
├─ niuma/
│  ├─ version.py                # 名称与版本
│  ├─ paths.py                  # 数据目录 ~/.niuma_workbench
│  ├─ ui/
│  │  ├─ theme.py               # 深海蓝 + 香槟金主题（与原 db 工具一致）
│  │  ├─ worker_threads.py      # 后台线程与 SQL 高亮
│  │  ├─ main_window.py         # 主窗口：模块导航 + 工作区 + 日志 + 托盘
│  │  └─ module_placeholder.py  # 未迁移模块占位页
│  └─ modules/
│     ├─ contract/              # 合同下发引擎
│     ├─ confluence/            # 知识库发布引擎
│     ├─ issue/                 # 版本 Issue 引擎
│     ├─ dbdiff/                # 数据库引擎（复用原 db 工具代码）
│     ├─ sqlbook/               # 常用 SQL 管理（分类收藏、占位符、导入导出）
│     └─ forge/                 # 提示词工坊（ContextForge 融合版）
│        ├─ store.py            # SQLite（6 张 ctx_* 表）与设置
│        ├─ llm.py / prompts.py # OpenAI 兼容网关、四个内置引擎 Prompt、JSON 校验
│        ├─ scanner.py / compiler.py / doctor.py
│        ├─ engine.py / transfer.py / mcp_server.py / hotkey.py
│        ├─ module.py           # ForgeModule：模式切换、子导航、MCP/快捷键生命周期
│        └─ views/              # 转译工坊 / 历史规范单 / 业务词典 / 仓库总览 / 规则工坊 / 任务装配台 / 设置
└─ docs/                        # 迁移规格
```

## 运行

```bat
cd /d "D:\WorkProject\GitHub\autoScripts\niuma_workbench"
..\.venv\Scripts\python.exe main.py
```

## 配置与数据

- 工作台日志：`~/.niuma_workbench/logs/workbench.log`
- 数据库模块沿用原工具数据：`~/.db_diff_sync_tool/`（数据源配置、版本快照映射）
- 公共配置（知识库 / GitLab / AI API Key）：`~/.niuma_workbench/config/shared_config.json`，
  在工作台「公共配置」模块统一维护；知识库发布、版本 Issue 汇总、提示词工坊均从该文件读取，
  首次加载时自动从旧 `confluence.json` / `issue_tracker.json` / `forge.db` 迁移已有值
- Confluence 配置：`~/.niuma_workbench/config/confluence.json`（模板、空间目录等模块自身设置；
  知识库与 GitLab 连接信息已抽离到 `shared_config.json`）；首次打开模块时自动从旧
  `confluence_publisher/config.json` 导入，不删除旧文件
- 其余模块迁移时会把原 JSON 配置迁入 `~/.niuma_workbench/`
- 常用 SQL 管理数据：`~/.niuma_workbench/config/sql_book.json`（首次使用自带默认分类与示例 SQL）
- 提示词工坊数据：`~/.niuma_workbench/forge/forge.db`（SQLite，WAL 模式，沿用原 `ctx_settings` /
  `ctx_project` / `ctx_rule_card` / `ctx_glossary` / `ctx_biz_spec` / `ctx_audit_log` 表结构）。
  首次运行若发现独立版 ContextForge 数据（`%APPDATA%\context-forge-desktop\context-forge.db`）会自动复制迁移。

## 提示词工坊（模块 06）

原独立版 ContextForge Desktop（Electron + Vue 3）已按「牛马工作台」规范重写为 PySide6 模块，
统一使用深海蓝 + 香槟金主题，功能与原版一一对应：

- **业务模式**：转译工坊（口语需求 → 3–5 道澄清选择题 → 确认清单 / 原始 vs 补全对照 / 专业提示词 →
  定稿生成 `REQ-YYYYMMDD-NNN` → 复制提示词 / 导出 `.cfspec.json` / 生成 `CFSPEC1:` 单行口令）、
  历史规范单（查看详情、复制提示词、导出口令、删除）、业务词典（全局 / 项目作用域、JSON 导入导出）。
- **研发模式**：本地仓库总览（本地静态扫描技术栈 / 验证命令 / 标杆文件 / 4–6 条冷启动规则草稿，
  健康分与规则体检入口）、规则工坊（原子规则卡片增删改启停、复制/迁移到其他已绑定项目、⚡ 记一条踩坑、规则体检含 AI 深度冲突诊断与自动修复、
  多方言编译预览与磁盘 Diff、行数预算自动溢出 `docs/AGENTS.md`、`.git/info/exclude` 仅本地生效）、
  任务装配台（本地历史 / 交接口令 / 交接文件导入 → 装配两步走研发执行提示词 → 复制或写入
  `.contextforge/tasks/<单号>.md`）。
- **设置**：OpenAI 兼容模型配置（快模型 / 强模型角色、连通性测试）、内置本地 MCP Server
  （默认 `127.0.0.1:17890/mcp`，5 个工具：`list_projects` / `pull_biz_spec` / `assemble_dev_prompt` /
  `get_module_rules` / `record_coding_lesson`）、全局快捷键（默认 `Alt+Shift+P`，任意窗口下唤起并置顶
  进入业务转译工坊，剪贴板文本可一键填入）。
- 底部状态栏显示当前模型摘要与 MCP 运行状态（点击可查看 Claude Code / Cursor / Codex 配置片段）。

首次使用：进入「提示词工坊 → 设置」添加 OpenAI 兼容模型配置（baseUrl 填到 `/v1` 即可，本地无鉴权
API Key 可留空），测试连通性后指定快模型与强模型；研发模式先在「本地仓库总览」绑定一个本地仓库。

详见 `docs/port_forge.md`。
