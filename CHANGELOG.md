# 版本记录

镜像标签为 `kali-tool-images:core-<版本>`，版本号取自 `Makefile` 的 `VERSION`，格式为 `主.次.修订`。每个版本的标签相互独立、可同时存在；是否把字典、Conda 等可选内容打包进镜像由对应构建开关决定，不影响版本号。

| 版本 | 日期 | 状态 | 主要变化 |
| --- | --- | --- | --- |
| 未发布 | — | main 分支 | 70 个 Core 工具、字典与校验开关、`ktools describe`、`ktools dictionaries` |
| 0.7.1 | 2026-11-25 | 当前版本 | 通用命令行工具与免密 sudo、`ktools` 输出与登录提示 |
| 0.7.0 | 2026-11-24 | 历史 | 环境锁与工具锁分离、初始十个 Core 工具 |
| 0.6.0 | 2026-11-24 | 已撤回 | 本地试验版，未经授权发布后撤回 |
| 0.5.0 | 2026-11-24 | 历史 | 发布归档、回放与回滚 |
| 0.4.0 | 2026-11-24 | 历史 | 清单查询与复核 |
| 0.3.0 | 2026-11-24 | 历史 | 隔离 Python 环境与 Legacy 目标 |
| 0.2.0 | 2026-11-24 | 历史 | Git 与 Release 来源 |
| 0.1.0 | 2026-11-24 | 历史 | 锁定的 APT 构建与构建期校验 |

## 未发布（0.7.1 之后）

- Core 从十个工具扩充到 70 个命令行工具，覆盖 web、dns、network、windows、password、cms、tls、traffic、forensics、exploit 十类，构建期逐个校验入口与版本。
- 工具描述统一为英文名词短语，新增 `ktools describe` 在不重建镜像的前提下调整展示名称与描述，覆盖写入 `~/.config/ktools/overrides.json`。
- 工具锁改为增量生成，未变化的工具不重新下载或查询索引；安装阶段复用 BuildKit 缓存并逐项核对 SHA-256。
- recipe 目录整体进入构建上下文，安装阶段允许 recipe 联网准备依赖，验收阶段保持断网。
- Conda 由固定环境改为可选运行时，新增 `PYTHON_ENV` 全局开关在 `venv`、`conda`、`auto` 之间统一切换。
- 新增 `WORDLISTS`、`APT_MIRROR`、`VERIFY_TIMEOUT` 构建开关，字典默认不安装，镜像源与单条校验超时可按需覆盖；字典与镜像源写入 `build.json`，校验超时只作用于构建期校验。
- 字典改为默认不内置：容器登录提示在未安装时直接给出 `apt-get install seclists` 与 `git clone SecLists` 命令，新增 `ktools dictionaries` 输出状态、下载命令、常用字典路径与 `ffuf` 示例，重定向时输出 JSON。
- 工具锁与镜像尚未按 70 个工具的配置刷新：`locks/tools.lock.json` 与 `core-0.7.1` 仍是最初十个工具，需要重新执行 `make lock`、`make approve-lock` 并重建镜像。
- 两份锁按职责拆分：`locks/environment.lock.json` 升到 schema v2，只记录 Kali 基线 Digest 与平台；共享 Miniforge 安装器并入 `locks/tools.lock.json`（schema v3），随工具一起审核，共享运行时升级不再牵动 Kali 基线。
- 新增 `make uninstall`：删除本项目容器与 `kali-tool-images:*` 镜像，可选 `--with-local` 清理本地构建产物、`--with-cache` 清理共享 BuildKit 缓存；README 补充新环境从零构建与卸载说明。
- 构建开关支持集中配置：新增 `.env.example`，复制为 `.env` 后所有 `make` 命令共用一组取值，命令行传入的同名变量仍可临时覆盖。
- 修正构建期校验：`dirb`、`hakrawler`、`hydra` 的帮助或版本命令在 Kali 中返回非零，改为只校验入口；校验失败时在末尾汇总全部失败工具，便于一次定位。
- 继续修正构建期校验：`amass`、`dalfox`、`exploitdb`、`httpx`、`joomscan`、`masscan`、`netexec`、`sslyze` 的版本或帮助命令返回非零，改为只校验入口；`testssl` 的入口名按 Kali 包修正为 `testssl`，该包只提供 `/usr/bin/testssl`。

## 0.7.1 — 2026-11-25

- 补充 Core 通用命令行工具，覆盖编辑、归档、网络排查、SSH 文件传输与进程诊断，并为 `kali` 用户配置容器内免密 sudo，构建时用 `visudo` 校验。
- 改进 `ktools` 终端输出：列表与搜索使用对齐表格，详情使用字段对齐，重定向时退回 TSV 与 JSON。
- 交互式 Bash 与 `sudo -i` 首次进入时显示一次使用提示，通过 `/tmp` 下的记录避免重复。

## 0.7.0 — 2026-11-24

- 环境锁与工具锁分离，环境变更与工具变更互不影响。
- 锁定初始十个 Core 工具，安装阶段核对 APT 制品，Nmap 去掉文件能力并以非特权方式运行。
- 默认用户固定为 `kali`，修正启动提示与工作目录。

## 0.6.0 — 2026-11-24（已撤回）

- 本地试验版本：Core 构建收敛、Conda 环境锁定安装、Legacy 元数据、本地清单导出与发布重试。
- 该版本在未获授权的情况下于本地发布，随后撤回发布记录，不作为正式版本；其中的 Conda 环境等能力在后续版本中重做。

## 0.5.0 — 2026-11-24

- 新增发布归档：导出镜像与清单，记录制品摘要与 OCI 平台 manifest。
- 新增 `make replay` 与 `make rollback`，从归档恢复镜像并在回滚时切换稳定版本。

## 0.4.0 — 2026-11-24

- 新增 `ktools list`、`info`、`search`、`version`、`export`、`verify` 与 `docs`。
- 构建期把工具清单写入镜像，重检结果与构建期状态分开记录。

## 0.3.0 — 2026-11-24

- 新增隔离 Python 环境，为脚本类工具提供不带 pip 的 venv。
- 新增 Legacy 目标占位，作为后续外部运行时的接口。

## 0.2.0 — 2026-11-24

- 新增 Git 来源，按 Commit 锁定并校验。
- 新增 Release 来源，按制品地址、版本与 SHA-256 锁定。

## 0.1.0 — 2026-11-24

- 首个可用版本：按 APT 包与版本生成工具锁，构建后逐个校验入口与包版本。
