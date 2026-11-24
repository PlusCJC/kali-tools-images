# Kali Tool Images

v0.1.0 实现 `linux/amd64` Core 镜像，使用 `jq` 验证标准 APT 安装、入口校验和资产导出。

## 本地检查

使用 Python 3.10+ 和 GNU Make。在虚拟环境中按 `requirements.txt` 安装依赖后，执行 `make check` 检查注册表，执行 `make test` 运行本地测试。这两步只使用本机文件和工具。

## 首次构建

构建环境需要可用的 Docker、Buildx 和目标平台支持。默认基础镜像来自 Kali 官方仓库，APT 来源沿用所选基础镜像的配置。

1. 执行 `make lock`，在临时容器中读取已认证的 APT 索引，生成 `locks/tools.lock.candidate.json`。审核输出的基础镜像 Digest、包版本和制品摘要。
2. 确认后执行 `make approve-lock`，生成可提交的 `locks/tools.lock.json`。
3. 执行 `make build`。验收通过后生成 `kali-tool-images:core-0.1.0`，并在 `inventory/` 下导出实际清单。可用 `make build IMAGE=其他标签` 指定本地输出标签。

后续构建复用已审核锁。直接安装包按锁定版本和摘要核验，传递依赖由 APT 解析。长期归档与按锁重建按后续里程碑实现。
