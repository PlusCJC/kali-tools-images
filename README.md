# Kali Tool Images

Core 镜像为 `linux/amd64`。v0.1.0 用 `jq` 验证 APT 锁定、入口校验和资产导出。v0.2.0 增加 Git、Release 和 Recipe。默认工具注册表继续使用 `jq`。

## 本地检查

使用 Python 3.10+ 和 GNU Make。在虚拟环境中按 `requirements.txt` 安装依赖后，执行 `make check` 检查注册表，执行 `make test` 运行本地测试。这两步只使用本机文件和工具。

## 首次构建

构建环境需要可用的 Docker、Buildx 和目标平台支持。默认基础镜像来自 Kali 官方仓库，APT 来源沿用所选基础镜像的配置。

1. 执行 `make lock`，生成 `locks/tools.lock.candidate.json`。审核基础镜像 Digest、APT 包版本以及已选 Git 和 Release 来源的锁定值。
2. 确认后执行 `make approve-lock`，生成可提交的 `locks/tools.lock.json`。
3. 执行 `make build`。验收通过后生成 `kali-tool-images:core-0.2.0`，并在 `inventory/` 下导出实际清单。可用 `make build IMAGE=其他标签` 指定本地输出标签。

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

将 Git 或 Release 的安装逻辑写入 `recipes/<工具 ID>/install.sh`。Recipe 在无网络的独立构建阶段执行，工作目录为本次安装的临时目录。通过 `SOURCE_DIR` 读取 Git 快照，或通过 `ARTIFACT_PATH` 读取 Release 制品，并将入口安装到 `$INSTALL_PREFIX/bin/<入口名>`。最终镜像只继承该安装目录及入口链接。脚本失败或入口缺失会中止候选构建，重试使用新的工作目录。
