# Kali Tool Images

当前版本 0.7.1，面向 `linux/amd64` 的单镜像 Core。系统环境使用 Kali 官方 `kali-last-release`，提供系统 Python、共享 Conda 和常用命令行工具。渗透测试工具从注册表安装，各自在工具锁中记录制品。版本历史与各版本变化见 [CHANGELOG.md](CHANGELOG.md)。

`config/tools.yaml` 声明了 70 个命令行工具，分十类：web 32、dns 10、network 7、windows 6、password 5、cms 3、tls 3、traffic 2、forensics 1、exploit 1，完整工具 ID 见[工具清单](#工具清单)一节。分类只使用 `manager/registry.py` 中 `CATEGORIES` 的十个粗粒度取值。镜像不包含 GUI 工具，需要图形界面或浏览器的工具不纳入 Core。

当前 `locks/tools.lock.json` 与已构建的 `core-0.7.1` 镜像仍只包含最初十个工具：dnsrecon、ffuf、gobuster、nikto、nmap、nuclei、sslscan、tcpdump、tshark、whatweb。要让镜像包含全部 70 个，先执行 `make lock` 生成候选锁，审核后 `make approve-lock`，再执行 `make build`。

Web 爆破字典默认**不安装**，避免镜像被字典占去近 1 GB；需要时由使用者在容器内自行下载。容器启动提示的 `wordlists` 一行显示当前状态，未安装时直接给出两条下载命令。`ktools dictionaries` 输出同样的状态、下载命令、常用字典路径和 `ffuf` 示例，重定向时输出 JSON：

```sh
ktools dictionaries
sudo apt-get update && sudo apt-get install -y seclists
git clone --depth 1 https://github.com/danielmiessler/SecLists /workspace/seclists
```

构建期仍可用 `WORDLISTS` 开关把字典固化进镜像：`basic` 安装 `wordlists`（含 rockyou 与 dirb 字典），`full` 追加 `seclists`（`/usr/share/seclists`，并为它建立 `/usr/share/wordlists/seclists` 链接）。未安装字典时，`ffuf`、`gobuster`、`feroxbuster` 等工具需自行指定 `-w`。

## 工具清单

按 `config/tools.yaml` 列出全部工具。条目为工具 ID，即命令名与 `ktools info <ID>` 使用的键；括号内标注与 ID 不同的显示名称或入口。带版本与构建期检查结果的实测清单由 `make docs` 生成到 `docs/TOOLS.md`。

- **web（32）**：arjun、bettercap、commix、dalfox、dirb、dirsearch、feroxbuster、ffuf、gitleaks、gobuster、gospider、hakrawler、httpie、httprobe、httpx、katana、mitmproxy、nikto、nuclei、padbuster、paramspider、skipfish、sqlmap、sqlninja、sstimap、trufflehog、wafw00f、wapiti、weevely、wfuzz、whatweb、xsstrike
- **dns（10）**：altdns、amass、dnsenum、dnsrecon、dnsx、fierce、massdns、recon-ng、subfinder、theharvester
- **network（7）**：arp-scan（ARP Scan）、hping3、masscan、naabu、netdiscover、nmap、rustscan
- **windows（6）**：enum4linux-ng、impacket-scripts（Impacket，入口 impacket-*）、nbtscan、netexec、responder、smbmap
- **password（5）**：hashcat、hydra、john（John the Ripper）、medusa、ncrack
- **cms（3）**：cmseek、joomscan、wpscan
- **tls（3）**：sslscan、sslyze、testssl（入口 testssl.sh）
- **traffic（2）**：tcpdump、tshark
- **forensics（1）**：binwalk
- **exploit（1）**：exploitdb（入口 searchsploit）

`ktools list` 输出工具 ID、版本与分类，`ktools info <工具>` 给出入口、来源、环境与描述，`ktools search <词>` 在 ID、名称、分类和描述中查找。

## 两份锁

`config/tools.yaml` 的 `environment` 区域声明基础镜像，可选共享 Miniforge 也在这里声明。环境锁 `locks/environment.lock.json` 只记录 Kali 镜像 Digest 与平台；Miniforge 安装器的版本、来源和校验值记录在工具锁中，与常规工具一起维护。

更换基础镜像时执行 `make lock SCOPE=environment`，审核差异后执行 `make approve-lock SCOPE=environment`；启用、升级或移除 Miniforge 时按工具锁流程执行 `make lock` 与 `make approve-lock`，不必触碰环境锁。

通用命令行工具在 `environment.packages` 中维护，由 Kali 的 APT 软件源解析。仅修改这份清单时，直接运行 `make build` 即可使用原有锁。通用命令覆盖编辑、帮助、归档、网络排查、SSH 文件传输、进程诊断及文件权限管理。

维护工具时编辑 `tools` 区域。执行 `make lock` 生成候选工具锁，核对差异后执行 `make approve-lock`。审核后的两份正式锁均提交 Git。

工具锁按增量方式生成，只解析发生变化的部分，其余直接复用已审核条目：

| 操作 | 需要重新解析的内容 |
| --- | --- |
| 新增工具 | 只解析新增工具对应的 APT 包 |
| 删除工具 | 不解析任何包，锁条目随注册表自动移除，也不启动容器 |
| 修改 `version.ref` | 只解析该工具，`make lock` 会按指定版本锁定 |
| 修改 `name`、`description`、`category`、`verify` | 不需要 `make lock`，直接 `make build` |
| 全量巡检版本 | `make check-update`，等价于 `make lock` 加全量刷新 |
| 强制重解析单个工具 | `make lock TOOL=nmap`，可重复传 `TOOL` |

未变化的工具不会重新下载或重新查询索引，因此 70 个工具日常维护的成本与只维护一个小工具集相同。若怀疑某条锁已过期，用 `make lock TOOL=<id>` 单独复核，不必全量刷新。

工具锁的用途是让维护者逐项核对版本：APT 记录完整包版本，Git 记录 Commit，Release 记录版本与 SHA-256。摘要由构建期自动校验，人工只需确认版本一列。

| 文件 | 用途 |
| --- | --- |
| `locks/environment.lock.json` | Kali 基础镜像 Digest 与平台 |
| `locks/tools.lock.json` | 渗透测试工具与共享 Miniforge 安装器的包版本、Commit 或发布制品及摘要 |
| `inventory/<构建 ID>/core/linux-amd64/tools.json` | 镜像内已安装工具的版本、入口和检查结果 |
| `inventory/<构建 ID>/core/linux-amd64/build.json` | 镜像 ID、两份锁摘要和构建检查结果 |

## 本地检查与构建

安装 Python 3.10+、GNU Make 和 `requirements.txt` 所列依赖。执行 `make check` 校验两份锁与配置，执行 `make test` 运行本地测试。

具备 Docker 和 Buildx 时，`make build` 构建并验收 `kali-tool-images:core-0.7.1`。构建验收检查直接工具的安装版本，并执行工具的版本或帮助命令。构建完成后可使用 `make run` 进入 Core、`make inventory` 查看实测 JSON、`make docs` 生成工具总览。构建和提交 Git 都只使用本地产物。发布需单独授权及显式执行。

安装阶段通过 BuildKit 缓存挂载复用已下载的 deb 包，并逐个核对锁中的 SHA-256，缓存里存在多个版本时按锁定的版本选取。因此新增或升级工具后的重建只下载缺失的包。缓存由 Docker 管理，占用较大时可执行 `docker builder prune` 清理。

构建期的工具安装与校验按顺序逐个执行，没有并行或并发开关：recipe 逐个安装，校验脚本逐条运行并汇总失败项。加速主要依靠 BuildKit 缓存、apt 包缓存与增量工具锁，重复构建只处理发生变化的工具。

容器默认以 `kali` 用户启动 Bash，使用 Kali 自带的双行提示符。UID 和 GID 均为 `10001`，工作目录为 `/workspace`。需要维护容器时执行 `sudo -i` 进入 root Shell，执行 `exit` 返回。Core 为 `kali` 配置了容器内免密 sudo，构建时通过 `visudo` 验证配置。启用 Docker 的 `no-new-privileges` 时，内核会禁止 sudo 提权。

每个容器首次进入交互式 Bash 或 sh 时会显示一次 `ktools` 使用提示，通过 `sudo -i` 进入 root 时也使用同一显示记录。终端中的 `ktools list`、`search` 和 `verify` 使用表格，`ktools info <工具>` 显示对齐的字段。重定向时，列表和搜索输出 TSV，详情和验证输出 JSON。可用 `--format` 显式选择格式，完整清单使用 `ktools export --json`。

`conda` 使用 `/opt/conda`。按需将自建环境放在可写目录。系统 Python 仍可通过 `/usr/bin/python3` 使用。镜像内的 `ktools list` 和 `ktools verify` 查询及复核渗透测试工具。用 `ktools info --external legacy` 查询预留的外部运行接口，默认返回 `not_configured`。

## 新环境从零构建

新机器上的完整流程。前置条件：x86_64 Linux 主机、Docker 24+ 与 Buildx、`git`、Python 3.10+，且当前用户能直接运行 `docker info`（不在 `docker` 组会报 `permission denied ... /var/run/docker.sock`，先执行 `sudo usermod -aG docker "$USER"` 并重新登录）。

```sh
git clone git@github.com:PlusCJC/kali-tools-images.git   # 已配置 SSH key
# 也可用 https://github.com/PlusCJC/kali-tools-images.git
cd kali-tools-images
docker buildx version
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

make check                                # 校验配置与两份锁
make lock                                 # 解析工具版本，终端直接打印候选锁与正式锁的差异
diff -u locks/tools.lock.json locks/tools.lock.candidate.json   # 需要时再逐行核对
make approve-lock                         # 审核通过后写入正式锁
make check
make build                                # 产出 kali-tool-images:core-0.7.1
make run
```

`make lock` 把差异直接写到终端；候选文件 `locks/*.candidate.json` 不入库，因此在 `make approve-lock` 之前 `git diff -- locks/` 看不到任何内容，审核请用上面的 `diff` 或 `make lock` 的输出。

- 首次构建会拉取 `kalilinux/kali-last-release`（约 190MB），`make lock` 需要联网查询 APT 索引，耗时取决于包数量与镜像源。
- 仓库当前工具锁只覆盖 10 个工具，`make check` 会在工具锁一项报 `lock does not match the selected tools`；先完成 `make lock` 与 `make approve-lock` 才能构建全部 70 个工具。
- 更换 Kali 基线用 `make lock SCOPE=environment`；共享 Miniforge 的变更随工具锁一起审核，见"两份锁"。
- 构建通过后镜像内的 `ktools verify` 可随时复核入口与版本，`make inventory` 导出实测清单。

上面的命令都用默认值。开关都是 `make` 变量，可以任意组合同时传入，Makefile 会把它们作为环境变量交给管理脚本：

```sh
make build WORDLISTS=full VERIFY_TIMEOUT=0 PYTHON_ENV=venv \
           APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/kali/ VERSION=0.7.2
make check PYTHON_ENV=venv
make lock SCOPE=environment
make lock TOOL=nmap
```

需要长期固定一组取值时，把开关写进仓库根目录的 `.env`，从模板复制即可：

```sh
cp .env.example .env      # .env 已被 .gitignore 忽略
# 编辑后，所有 make 命令都使用这组值
make build
make build WORDLISTS=none        # 命令行临时覆盖 .env 的取值
```

优先级为命令行 > `.env` > Makefile 默认值。`WORDLISTS`、`APT_MIRROR`、`PYTHON_ENV` 写入 `build.json`；`VERIFY_TIMEOUT` 只影响构建期校验。`make release` 必须沿用构建时的 `PYTHON_ENV`，否则摘要不匹配。完整取值与默认值见"构建开关"。

## 版本与镜像标签

镜像标签为 `kali-tool-images:core-<版本>`，版本号取自 `Makefile` 的 `VERSION`。不同版本的标签相互独立、可同时存在，构建新版本不会覆盖旧版本：

```sh
make build VERSION=0.7.2                       # 产出 kali-tool-images:core-0.7.2
docker images --filter reference='kali-tool-images*'
docker rmi kali-tool-images:core-0.7.1          # 需要腾出空间时手动删除旧版本
```

正式发布把通过校验的镜像归档到 `releases/<版本>/`，并更新 `releases/stable.json`：

| 命令 | 作用 |
| --- | --- |
| `make release VERSION=0.7.2` | 归档当前构建，校验后切换稳定版本 |
| `make replay VERSION=0.7.1` | 从归档恢复镜像，不切换稳定版本 |
| `make rollback VERSION=0.7.0` | 从归档恢复镜像并切回该稳定版本 |

`BUILD_VERSION` 用于发布版本与镜像标签版本不一致的场景，例如 `make release VERSION=0.7.2 BUILD_VERSION=0.7.1` 会以 0.7.2 记录发布，归档镜像仍命名为 `core-0.7.1`。发布要求仓库干净且两份锁已审核提交；归档目录包含 `image.tar`、`tools.json`、`build.json`、`TOOLS.md` 与 `release.json`，镜像归档文件不入库。本地删除旧标签后，用 `make replay VERSION=<版本>` 即可从归档恢复。

## 卸载

`make uninstall` 删除本项目产生的容器与镜像（`kali-tool-images:*`，含残留的 `candidate-*`），其他项目的镜像与 `kalilinux/*` 基础镜像不受影响：

```sh
make uninstall                                # 删除容器与镜像
make uninstall UNINSTALL_ARGS="--dry-run"     # 只列出将删除的内容
make uninstall UNINSTALL_ARGS="--with-local"  # 同时删除 releases/、inventory/、docs/TOOLS.md 与候选锁
make uninstall UNINSTALL_ARGS="--with-cache"  # 同时清理共享 BuildKit 缓存
```

`--with-local` 只删除可重新生成的本地产物，`config/tools.yaml` 与两份正式锁不受影响。`--with-cache` 执行 `docker builder prune`，会清掉本机所有项目的构建缓存，重建时需要重新下载 deb 包与 conda 包，建议只在本机缓存需要腾空间时使用。

## 构建开关

| 变量 | 取值 | 作用 |
| --- | --- | --- |
| `TARGET` | `core` | 构建目标，目前只有 Core |
| `VERSION` | 版本号，默认 `0.7.1` | 构建与发布版本，决定镜像标签 |
| `IMAGE` | 完整镜像名 | 覆盖输出标签，默认 `kali-tool-images:$(TARGET)-$(VERSION)` |
| `BUILD_VERSION` | 版本号，默认同 `VERSION` | 发布时单独指定归档镜像的标签版本 |
| `RELEASE_ROOT` | 目录，默认 `releases` | 发布归档的根目录 |
| `SCOPE` | `tools`、`environment` | `make lock` 与 `make approve-lock` 的作用范围 |
| `TOOL` | 工具 ID | 只重新解析指定工具，可重复传入 |
| `PYTHON_ENV` | `auto`、`venv`、`conda` | 覆盖所有工具的 Python 环境实现 |
| `WORDLISTS` | `none`（默认）、`basic`、`full` | 是否安装爆破字典及其规模 |
| `APT_MIRROR` | Kali 源地址 | 替换构建期 apt 源；留空时安装脚本回退到 `http://kali.download/kali/` |
| `VERIFY_TIMEOUT` | 秒数，默认 `180` | 单条工具校验的时间上限，`0` 表示不限 |

`PYTHON_ENV` 用于同一份配置在不同环境构建：没有 conda-forge 可用时执行 `make build PYTHON_ENV=venv`，全部改用系统 Python；需要统一隔离环境时用 `conda`。选择结果写入 `build.json` 的 `python_env` 字段，`make release` 会按同一变量重新计算构建摘要，发布时必须保持相同取值。

`WORDLISTS` 与 `APT_MIRROR` 写入 `build.json` 的 `wordlists`、`apt_mirror` 字段，便于回溯当次镜像的构建条件；`VERIFY_TIMEOUT` 只作用于构建期校验，不进入构建记录。默认值偏向"构建更容易成功"：字典不装、校验给到 180 秒。

表内开关可以任意组合，也可以写进 `.env` 集中维护，见"新环境从零构建"。

## 调整工具描述

`name` 与 `description` 的正式值保存在 `config/tools.yaml`。它们不进入工具锁，改动后直接 `make build` 即可，不需要重新执行 `make lock`，前面的镜像层全部命中缓存。

构建完成后还要临时改文字时，用 `ktools describe`，覆盖写入 `~/.config/ktools/overrides.json`，镜像内清单保持只读：

```sh
ktools describe nmap "Port and service discovery with the NSE script engine"
ktools describe nmap --clear
ktools describe --list > /workspace/desc.tsv   # 编辑后回灌
ktools describe --import-file /workspace/desc.tsv
```

覆盖只改变 `list`、`info`、`search`、`export` 展示的名称和描述，不参与版本与入口校验。导入时只记录与镜像清单不同的条目，因此同一份 TSV 反复导入不会把全部工具锁死。容器重建后覆盖丢失，需要保留时把覆盖文件放在 `/workspace`，并用 `KTOOLS_OVERRIDES` 指向它。

## 扩展工具

普通 APT 工具添加一条声明即可。包名和 ID 相同时，可以省略 `source.package`。`name` 与 `description` 用于 `ktools info`、`ktools search` 和工具总览。

```yaml
- id: nmap
  name: Nmap
  category: network
  description: Port and service discovery with the NSE script engine
  source: {type: apt}
  runtime: {entrypoint: [nmap]}
  verify: {type: command, command: [nmap, --version]}
```

`name` 使用工具官方写法，`description` 统一英文、名词短语开头、首字母大写、不加句号，与已有条目保持同一句式。

`category` 必须取自 `CATEGORIES` 的粗粒度取值。`verify` 在构建期以受限网络执行，默认单条命令超过 180 秒判定失败，可用 `VERIFY_TIMEOUT` 调整，设为 `0` 表示不限制；省略 `verify` 时只检查入口存在且可执行，清单中记为 `entrypoint_only`。构建会在跑完全部工具后统一报告失败项，便于一次定位多个问题。

Git 来源需要声明 HTTPS 仓库、跟踪引用及安装 Recipe。Release 来源需要指定 HTTPS 制品地址、版本和 SHA-256。单个可执行文件可直接安装，源码、归档或有特殊安装步骤的工具使用 `recipes/<工具 ID>/install.sh`。管理器在执行安装前验证来源和制品，Recipe 使用 `SOURCE_DIR` 或 `ARTIFACT_PATH` 读取输入，将入口写入 `$INSTALL_PREFIX/bin/<入口名>`。

整个 `recipes/<工具 ID>/` 目录会复制进构建上下文，脚本可用 `RECIPE_DIR` 读取同目录的依赖文件。安装阶段允许联网，recipe 可以直接用 `pip`、`npm`、`go` 等工具拉取依赖。最后的验收阶段保持断网，因此构建通过即代表镜像可以在无网络环境运行。需要完全可复现时，把依赖随 `RECIPE_DIR` 一并提交，构建就不再依赖外部仓库。需要隔离 Python 环境时有两种选择，两者共用 `environments/<工具 ID>/` 目录和同一套启动器，`ktools verify` 也复用同一段校验：

| `runtime` | 环境来源 | 体积 | 适用 |
| --- | --- | --- | --- |
| `python-venv` | 系统 Python，`python3 -m venv --without-pip` | 几乎为零 | 脚本类工具、少量纯 Python 依赖 |
| `conda` | 共享 Miniforge，`conda create -p ... python=<版本>` | 每个环境 150–400 MB | 需要指定 Python 版本，或依赖自带 C 库 |

`conda` 方式要求 `environment.conda` 已配置，且构建时可访问 conda-forge，包缓存在 `/opt/conda/pkgs` 中跨构建复用。`python-venv` 创建的虚拟环境不带 pip，需要时在 recipe 中先执行 `"$PYTHON" -m ensurepip`。

recipe 可用的变量：

| 变量 | 用途 |
| --- | --- |
| `SOURCE_DIR` | git 来源解包后的源码目录 |
| `ARTIFACT_PATH` | release 来源的制品 |
| `RECIPE_DIR` | recipe 所在目录，可放置随附依赖 |
| `INSTALL_PREFIX` | 安装前缀，入口写到 `bin/<ENTRYPOINT>` |
| `PYTHON` | 该工具的解释器（venv 或 conda），无环境时为 `/usr/bin/python3` |
| `ENTRYPOINT` | 期望的入口名 |
| `PYTHON_VENV` | 环境目录，无环境时为空 |
| `TOOL_ID` / `TARGET_PLATFORM` | 工具 ID 与 `linux/amd64` |

`/usr/local/bin/<ENTRYPOINT>` 的启动器由框架生成，recipe 不需要自己写 wrapper，只需把可执行文件放到 `$INSTALL_PREFIX/bin/$ENTRYPOINT`。
