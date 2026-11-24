# Kali Tool Images

v0.6.0 构建并发布一个 `linux/amd64` Core 镜像。APT、Git、Release 和 Recipe 共用锁定及清单流程。工具级 Python 环境在 Core 内运行。

## 本地检查

使用 Python 3.10+ 和 GNU Make。在虚拟环境中按 `requirements.txt` 安装依赖后，执行 `make check` 检查注册表，执行 `make test` 运行本地测试。这两步只使用本机文件和工具。

## 首次构建

构建环境需要可用的 Docker、Buildx 和目标平台支持。默认基础镜像来自 Kali 官方仓库，APT 来源沿用所选基础镜像的配置。

1. 执行 `make lock`，生成 `locks/tools.lock.candidate.json`。审核基础镜像 Digest、APT 包版本、Git 与 Release 来源、Miniforge 和 Conda 环境制品。
2. 确认后执行 `make approve-lock`，生成可提交的 `locks/tools.lock.json`。
3. 执行 `make build`。验收通过后生成 `kali-tool-images:core-0.6.0`，并在 `inventory/` 下导出实际清单。可用 `make build IMAGE=其他标签` 指定本地输出标签。

后续构建复用已审核锁。直接安装包按锁定版本和摘要核验，传递依赖由 APT 解析。长期归档与按锁重建按后续里程碑实现。

## 新增 Git 或 Release 来源

在 `config/tools.yaml` 的 `tools` 列表中添加条目。以下示例中的地址与摘要需要换成实际值。

```yaml
- id: example-git
  source: {type: git, url: "https://github.com/OWNER/REPO.git"}
  version: {tracking: branch, ref: main}
  install: {type: recipe}
  runtime: {entrypoint: [example-git]}
  verify: {type: command, command: [example-git, --version]}

- id: example-release
  source:
    type: release
    url: "https://github.com/OWNER/REPO/releases/download/v1.2.3/example-linux-amd64"
    sha256: "<来自上游校验文件的 64 位小写十六进制摘要>"
  version: {tracking: release, ref: v1.2.3}
  runtime: {entrypoint: [example-release]}
  verify: {type: command, command: [example-release, --version]}
```

Git 需要宿主机上的 Git。支持 `branch`、`tag` 和完整 SHA 的 `commit`。构建使用锁定的 Commit 创建源码快照。带子模块或 Git LFS 的仓库会报错。

Release 标准安装接收目标平台的单个可执行文件。归档或需特殊安装的制品使用 `install: {type: recipe}`。生成锁和构建时均校验 Release 摘要。管理员审核来源和校验值后执行构建。

将 Git 或 Release 的安装逻辑写入 `recipes/<工具 ID>/install.sh`。Recipe 在无网络的独立构建阶段执行，工作目录为本次安装的临时目录。通过 `SOURCE_DIR` 读取 Git 快照，或通过 `ARTIFACT_PATH` 读取 Release 制品，并将入口安装到 `$INSTALL_PREFIX/bin/<入口名>`。最终镜像继承安装产物、入口链接和所声明的虚拟环境。脚本失败或入口缺失会中止候选构建，重试使用新的工作目录。

## Core 内的 Python 环境

默认 Core 包含 `python311` 和 `python312`，分别启动固定在各自目录的 Conda Python 3.11 和 3.12。`/usr/bin/python3` 仍是 Kali 的系统解释器。新增 Conda 工具时，在 `runtime` 中声明 `type: conda`、`python`、HTTPS `channels` 及可选的 `dependencies`。`source.type: conda` 直接使用环境中的软件包，可用 `runtime.command` 指定包内命令。Git 或 Release Recipe 可从 `CONDA_ENV` 获取已准备的环境路径，把 Python 入口写入约定的安装前缀。环境包在锁定时解析，构建时按 SHA-256 验证并在无网络的阶段安装。

用 `runtime.type: python-venv` 声明工具级虚拟环境。`runtime.python: "3"` 选择基础镜像仓库的默认 Python 3，`"3.11"` 选择仓库提供的版本化解释器。解释器和 venv 支持包进入该目标的 APT 锁。构建阶段按工具 ID 创建虚拟环境，启动入口使用该环境中的解释器，忽略宿主传入的 Python 路径和用户包。Python 源码工具通过 Recipe 在 `PYTHON_VENV` 中准备本地依赖，并将 Python 入口放到 `$INSTALL_PREFIX/bin/<入口名>`。这些虚拟环境依赖各自镜像内的解释器和系统库。

## Legacy 查询接口

在 Core 中运行 `ktools info --external legacy` 查询外部运行环境。默认状态为 `not_configured`。需要外部兼容环境的工具可用 `runtime: {type: external, ref: legacy}` 登记引用，Core 在 `ktools export --json` 的 `external_runtimes` 中列出引用和状态。

## 查询与总览

`make run` 启动本地 Core 的交互式 Shell。用 `make inventory` 从当前标签重新导出工具清单 JSON，可重定向到所需位置。两者均接受 `IMAGE` 参数以指定已经构建的镜像。

镜像内的 `ktools` 使用标准库 Python，解释器进入对应目标的 APT 锁。可用 `list --category data`、`info jq`、`search jq`、`version jq` 和 `export --json` 读取资产清单。`ktools verify [工具 ID]` 在当前容器中复核入口、虚拟环境和软件包版本，单独输出结果。复核失败时返回非零退出码，镜像内的构建记录保持原值。

宿主执行 `make docs`，按平台选取 Core 最近导出的清单并生成 `docs/TOOLS.md`。表中的部署状态为 `unknown`，因为构建结果和宿主实际部署状态由不同来源记录。直接查询历史资产时使用 `python3 -m manager.inventory --manifest <清单路径> list`。

## 更新巡检与本地发布

`make check-update` 重新查询配置的来源，包括已锁定的 Conda 环境，并保存候选锁供审核。日常执行 `make lock` 时，未改变依赖声明、渠道、安装器和基础镜像的 Conda 环境会复用已审核的包锁。正式构建读取已审核锁。

`make release` 复核已验收的 Core，按原 Image ID 保存 OCI 归档，记录平台 manifest Digest、Git Commit、镜像 SHA-256、锁和验收结果。Git 工作区应干净，且本次构建使用的锁应已提交。

`make replay VERSION=0.5.0` 按历史发布记录校验并加载归档，然后启动镜像复核。`make rollback VERSION=0.5.0` 在记录中的制品全部通过同样检查后切换 `releases/stable.json`。实验数据与运行中的容器由宿主管理，使用发布记录中的 Image ID 启动对应版本。
