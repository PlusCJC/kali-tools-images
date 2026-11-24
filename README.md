# Kali Tool Images

默认目标是 `linux/amd64` Core，包含 `jq`。v0.3.0 增加工具级 Python venv 和独立 Legacy 目标。APT、Git、Release 和 Recipe 继续使用同一套锁定与清单流程。

## 本地检查

使用 Python 3.10+ 和 GNU Make。在虚拟环境中按 `requirements.txt` 安装依赖后，执行 `make check` 检查注册表，执行 `make test` 运行本地测试。这两步只使用本机文件和工具。

## 首次构建

构建环境需要可用的 Docker、Buildx 和目标平台支持。默认基础镜像来自 Kali 官方仓库，APT 来源沿用所选基础镜像的配置。

1. 执行 `make lock`，生成 `locks/tools.lock.candidate.json`。审核基础镜像 Digest、APT 包版本以及已选 Git 和 Release 来源的锁定值。
2. 确认后执行 `make approve-lock`，生成可提交的 `locks/tools.lock.json`。
3. 执行 `make build`。验收通过后生成 `kali-tool-images:core-0.4.0`，并在 `inventory/` 下导出实际清单。可用 `make build IMAGE=其他标签` 指定本地输出标签。

后续构建复用已审核锁。直接安装包按锁定版本和摘要核验，传递依赖由 APT 解析。长期归档与按锁重建按后续里程碑实现。

## 新增 Git 或 Release 来源

在 `config/tools.yaml` 的 `tools` 列表中添加条目。以下示例中的地址与摘要需要换成实际值。

```yaml
- id: example-git
  source: {type: git, url: "https://github.com/OWNER/REPO.git"}
  version: {tracking: branch, ref: main}
  install: {type: recipe}
  profiles: [core]
  runtime: {entrypoint: [example-git]}
  verify: {type: command, command: [example-git, --version]}

- id: example-release
  source:
    type: release
    url: "https://github.com/OWNER/REPO/releases/download/v1.2.3/example-linux-amd64"
    sha256: "<来自上游校验文件的 64 位小写十六进制摘要>"
  version: {tracking: release, ref: v1.2.3}
  profiles: [core]
  runtime: {entrypoint: [example-release]}
  verify: {type: command, command: [example-release, --version]}
```

Git 需要宿主机上的 Git。支持 `branch`、`tag` 和完整 SHA 的 `commit`。构建使用锁定的 Commit 创建源码快照。带子模块或 Git LFS 的仓库会报错。

Release 标准安装接收目标平台的单个可执行文件。归档或需特殊安装的制品使用 `install: {type: recipe}`。生成锁和构建时均校验 Release 摘要。管理员审核来源和校验值后执行构建。

将 Git 或 Release 的安装逻辑写入 `recipes/<工具 ID>/install.sh`。Recipe 在无网络的独立构建阶段执行，工作目录为本次安装的临时目录。通过 `SOURCE_DIR` 读取 Git 快照，或通过 `ARTIFACT_PATH` 读取 Release 制品，并将入口安装到 `$INSTALL_PREFIX/bin/<入口名>`。最终镜像继承安装产物、入口链接和所声明的虚拟环境。脚本失败或入口缺失会中止候选构建，重试使用新的工作目录。

## 验收 Python venv 和 Legacy

| 目标 | 镜像标签 | 验收内容 |
| --- | --- | --- |
| `core` | `kali-tool-images:core-0.4.0` | 默认 Kali 环境和 `jq` |
| `venv-demo` | `kali-tool-images:venv-demo-0.4.0` | `jq` 和使用独立 venv 的 `python-demo`，验证 Python 在自身虚拟环境中启动 |
| `legacy` | `kali-tool-images:legacy-0.4.0` | 使用 Debian Bookworm 的独立容器验证兼容运行，包含 `legacy-jq` |

在项目目录用 `make lock TARGET=venv-demo` 或 `make lock TARGET=legacy` 生成候选锁。审核后依次执行相同 `TARGET` 的 `make approve-lock` 和 `make build`。辅助目标的锁名为 `locks/<目标>.tools.lock.json`，导出的清单目录也含目标名。每个任务完成后可以从各自的 `tools.json` 核对工具、目标及运行方式。

用 `runtime.type: python-venv` 声明工具级虚拟环境。`runtime.python: "3"` 选择基础镜像仓库的默认 Python 3，`"3.11"` 选择仓库提供的版本化解释器。解释器和 venv 支持包进入该目标的 APT 锁。构建阶段按工具 ID 创建虚拟环境，启动入口使用该环境中的解释器，忽略宿主传入的 Python 路径和用户包。Python 源码工具通过 Recipe 在 `PYTHON_VENV` 中准备本地依赖，并将 Python 入口放到 `$INSTALL_PREFIX/bin/<入口名>`。这些虚拟环境依赖各自镜像内的解释器和系统库。

Legacy 目标用 `kind: legacy` 声明，可覆盖 `base.image` 并选择自己的 profile 和生命周期。需要独立镜像的工具声明 `runtime.type: container`。容器由宿主单独启动，镜像清单记录构建结果。

## 查询与总览

镜像内的 `ktools` 使用标准库 Python，解释器进入对应目标的 APT 锁。可用 `list --category data`、`info jq`、`search jq`、`version jq` 和 `export --json` 读取资产清单。`ktools verify [工具 ID]` 在当前容器中复核入口、虚拟环境和软件包版本，单独输出结果。复核失败时返回非零退出码，镜像内的构建记录保持原值。

宿主执行 `make docs`，为每个目标和平台选取最近导出的清单并生成 `docs/TOOLS.md`。表中的部署状态为 `unknown`，因为构建结果和宿主实际部署状态由不同来源记录。直接查询历史资产时使用 `python3 -m manager.inventory --manifest <清单路径> list`。

## 更新巡检与本地发布

`make check-update TARGET=core` 生成候选锁差异。这个目标会重新查询配置的来源，保存候选锁供审核。正式构建读取已审核锁。

`make release VERSION=0.5.0 BUILD_VERSION=0.4.0` 复核已验收镜像的实际资产，按原 Image ID 保存 OCI 归档，记录平台 manifest Digest、Git Commit、镜像 SHA-256、锁和验收结果。默认发布三个目标，可通过 `TARGETS='core legacy'` 指定镜像组合。Git 工作区应干净，且本次构建使用的锁应已提交。

`make replay VERSION=0.5.0` 校验并加载历史归档，然后启动镜像复核。`make rollback VERSION=0.5.0` 在所有目标通过同样检查后切换 `releases/stable.json`。实验数据与运行中的容器由宿主管理，使用发布记录中的 Image ID 启动对应版本。
