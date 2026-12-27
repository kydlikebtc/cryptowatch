# 加密交易台（P0 – P6）

自建的加密行情研究终端。P1（BTC 主终端：行情服务 `market` 与 `/terminal` 页）的说明集中在
[P1：BTC 主终端](#p1btc-主终端行情与衍生品) 一章，P2（结构引擎、哨兵与推送）的说明集中在
[P2：结构引擎与哨兵](#p2结构引擎与哨兵) 一章，P3（链上服务 `chain`：Hyperliquid 逐户持仓、三所估算、
清算估算带与全景图）的说明集中在 [P3：链上持仓层](#p3链上持仓层) 一章，P4（因子、评分、长历史研究、快照回放
与管理后台）的说明集中在 [P4：因子、评分与历史研究](#p4因子评分与历史研究) 一章，P5（数字准确性、提醒与运维告警）的说明集中在
[P5：准确性、提醒与运维补全](#p5准确性提醒与运维补全) 一章，P6（补全采集、给因子与评分补上历史证据、自动化检查）的说明集中在
[P6：准确性、历史证据与自动化检查](#p6准确性历史证据与自动化检查) 一章。P0 包含三块：

- **中继 `relay`**：订阅码登录、会话与设备上限、只读 API、SSE 推送、带签名的写入口、管理命令。
- **妖币雷达 `squeeze`**：采集币安 / OKX 永续合约数据，按 6 因子评分、判定阶段、合并双所、记录信号并回填归因，再把结果签名推给中继。
- **前端 `web`**：登录、顶栏、主题与字号、健康告警、妖币页。

接口约定见 [docs/03-P0-实现规格.md](docs/03-P0-实现规格.md) 与 [docs/04-P1-实现规格.md](docs/04-P1-实现规格.md)，之后每一期的规格在各自章节的开头给出。

> 仅供研究，不构成投资建议。

## 目录

```
packages/contract/   契约：pydantic 模型、JSON Schema、样例夹具生成
packages/common/     结构化日志、HMAC 签名、可注入时钟
packages/quant/      （P4）因子、评分、事后表现与统计的纯函数，行情服务与研究任务共用
packages/netkit/     （P1）共享 HTTP 客户端、限流、主机熔断、数据源健康
packages/publish/    （P1）信封签名推送器与实时价推送
packages/sentinelkit/ （P3）哨兵引擎与推送，行情服务和链上服务共用
services/squeeze/    妖币雷达与发布器
services/market/     （P1 / P2）行情服务：采集、计算、发布九个块（P4 另有评分与哨兵体检两块）、推实时价；P2 的结构引擎、哨兵与推送也在这里
services/chain/      （P3）链上服务：持仓采集、估算、全景图、链上哨兵与它们的事后表现，发布七个块
services/relay/      中继（公开 API、写入口、管理命令）
services/research/   （P4）一次性的离线研究：长历史回补、因子面板、因子与事件研究、定权
web/                 前端（Vite + React + TypeScript + zod）
ops/                 Dockerfile、compose、Caddyfile、备份脚本、环境变量模板
ops/rules/           （P6）放自己改过的规则文件，容器里只读挂在 /rules
ops/hooks/           （P6）放备份收尾命令用到的脚本，容器里只读挂在 /hooks
scripts/             （P6）全套校验、端到端分组、推送前检查、依赖漏洞检查
.github/workflows/   （P6）GitHub Actions：每次推送与每周的自动化检查
tests/fixtures/      跨模块共享夹具
```

## 本地开发

需要：Python 3.12 以上（本仓库用 3.13）、[uv](https://docs.astral.sh/uv/)、Node 22.22 以上、pnpm 10、sqlite3、make。

### 1. 安装

```bash
make setup
```

这一步会安装 Python 与前端依赖，并由 `ops/dev.env.example` 生成仓库根的 `.env.dev`。
里面的两个密钥是在你本机随机生成的，文件不进版本库。已经存在时不会覆盖——
重新生成会让之前发的订阅码全部失效；确实要重置时先手动删掉它。

### 2. 起中继

```bash
make dev-relay
```

公开 API 在 `http://127.0.0.1:8080`，写入口在 `http://127.0.0.1:8081`。

### 3. 生成订阅码

另开一个终端：

```bash
make code
# 自定义：make code CODE_LABEL=测试 CODE_DAYS=90 CODE_DEVICES=3 CODE_COUNT=2
```

明文订阅码只在这一刻打印一次，库里只存哈希，请当场记下。

### 4. 灌入数据

```bash
make seed
```

把 `tests/fixtures/contract/` 里的契约样例信封（时间戳平移到当前时刻）签名发布到本地中继，不连外网、不走评分管线。
P0 的两个块与终端页的九个块（P1 六个 + P2 三个）一起灌；只要其中一部分用 `make seed-squeeze` / `make seed-market`。
想看「数据延迟 / 过期」告警的样子：`uv run python -m squeeze replay --fixtures tests/fixtures/contract --age-s 1200`（需先导出 `.env.dev` 里的变量）。
想连真实交易所扫一轮用 `make once`（会访问外网；两所都连不上时报失败退出，直连不了就在 `.env.dev` 里填 `SQUEEZE_HTTP_PROXY`）。
想让它常驻、按周期扫描并发布，用 `make squeeze-run`（同样访问外网，需先起中继）。
信号只在标的进入某个阶段时记一条，所以在空库上、或距上一轮超过 30 分钟时，第一轮只记下各标的当前所处的阶段，不会产生信号。

### 5. 起前端

```bash
make dev-web
```

打开终端里提示的地址（默认 `http://localhost:5173`），输入第 3 步的订阅码登录。

其他方式：

- `make dev`：一条命令同时起中继与前端，Ctrl-C 一并停止。
- `make dev-mock`：前端用内置假数据运行，不需要中继，适合只改界面时用。

### 本机自动运行（macOS）

让四个服务登录 Mac 后自己起来、退出后自己拉起，不用开着终端：

```bash
make build-web build-admin   # 页面由中继提供，先构建一次
make services-install
```

| 命令 | 作用 |
| ---- | ---- |
| `make services-status` | 在不在运行、启动过几次、上次退出码、数据多久前更新、上次备份是什么时候；有一项不对就返回失败 |
| `make services-restart` | 重启，换上当前代码与 `.env.dev`；只动其中几个加 `SERVICE="market chain"`，下面两个也一样 |
| `make services-stop` / `make services-start` | 停（等收尾完才返回）/ 起。停了以后下次登录还会自动起 |
| `make services-uninstall` | 停掉并取消自动运行，`data/` 里的数据与日志都留着 |
| `make services-backup` | 现在就备份一次；加 `BACKUP=pre-upgrade` 另存成这个名字，不会被自动清理 |
| `make services-restore` | 列出有哪些备份；加 `BACKUP=2026-01-05` 恢复那一份，见下 |

- **代理**：自动起的程序读不到终端里的 `HTTPS_PROXY`。要走代理就在 `.env.dev` 里填 `MARKET_HTTP_PROXY`、`CHAIN_HTTP_PROXY`、
  `SQUEEZE_HTTP_PROXY`；安装时发现终端有代理而这里没填会提醒。代理软件比服务晚起来也没关系，服务会一直重试。
- **登录之后才起**：开机停在登录界面时不会运行。电脑休眠时照样停，见下一节。
- **日志**在 `data/<服务>.log`，每次启动有一条 `service_launch`，写着用的是哪一版代码。每天 04:10 把超过 20 MB 的压缩到
  `data/logs/`，每个服务留最近 14 份。
- **数据新不新**：有进程不等于在干活，断网或密钥配错时进程照样活着。`services-status` 用的是容器探活那几个脚本和同样的阈值
  （行情、链上 5 分钟，妖币 30 分钟，用 `<服务>_HEALTH_MAX_AGE_S` 改）；刚启动的要等首轮跑完才有数。
- **每天 04:30 备份**四个库与块文件到 `data/backup/<日期>/`，留最近 7 天（`BACKUP_KEEP_DAYS`）；到点时电脑睡着就醒来补，关着机的那天没有。
  日期按 UTC，所以 04:30 那次记在前一天。日志在 `data/services.log`，超过两天没有备份成功 `services-status` 会报。
  **备份和数据在同一块盘上，防得了误删和升级出错，防不了硬盘坏**：要么把 `BACKUP_DIR` 指到别的盘，要么另外同步出去。
  `.env.dev` 不在备份里，要单独存一份：里面的胡椒丢了，恢复出来的订阅码全部作废。可用的变量见 `ops/local-data.sh` 开头。
- **恢复**：`make services-stop` → `make services-restore BACKUP=<日期或名字>`（只恢复几个加 `SERVICE="market chain"`）→ `make services-start`。
  原来的库改名留在 `data/`，确认没问题后按最后打印的命令删。
- **从没有备份任务的旧版升级上来的**，要重跑一次 `make services-install` 才会装上。
- **不要再手动起同名服务**：两个进程会写同一个库。安装、启动、重启发现有手动起的会拒绝，也不会动正在跑的；反过来没有东西拦，
  要用 `make dev` 或 `make *-run` 调试时，先 `make services-stop`。
- 服务直接用这份仓库里的代码。改代码请用另一个 git 工作区，免得改到一半时某个服务恰好重启，用上半成品。
  在另一个工作区里装会被拒绝：那边的库是空的、密钥也不同，换过去等于停了采集。
- 任务定义在 `~/Library/LaunchAgents/crypto-desk.*.plist`，里面只有路径，没有密钥。挪动仓库目录后要重新 `make services-install`。

### 本机常驻：升级与休眠

不用 Docker 常驻的，升级这样做（自动运行的，第 1 步用 `make services-stop`，第 4 步用 `make services-start`）：

0. 先看磁盘余量。升级会改库结构时，对应那一期的升级须知写着要多少；这一期是链上库要（见「[P6 升级须知](#p6-升级须知)」）。
   第 1 步的留底也占地方，和库在同一块盘上时要一起算。
1. 停掉全部服务：按 Ctrl-C 或发 SIGTERM，等约 10 秒、日志里出现停下的那一条再往下做，不要立刻强制结束
   （行情与链上是 `service_stopped`，中继 `serve_stopped`，妖币雷达 `scheduler_stopped`）。然后给四个库留底：

   ```bash
   make services-backup BACKUP="pre-upgrade-$(date +%Y%m%d-%H%M)"
   ```

   名字带时刻：升级没成、重来一遍时，不会和旧版的留底撞名（重名会被拒绝）。它压缩过，写在 `data/backup/` 里，不会自动清理，用完手工删。
   报 `No rule to make target` 的是还没有这条命令的旧版，这一次改用：

   ```bash
   stamp=$(date +%Y%m%d-%H%M); for name in relay squeeze market chain; do sqlite3 "data/$name.db" ".backup 'data/$name.before-$stamp.db'"; done
   ```

   原始快照归档库 `data/market_raw.db` 丢了不影响页面，要一起留底就在 `.env.dev` 里设 `BACKUP_MARKET_RAW=1`。

2. `git pull --ff-only`，再 `make setup` 更新依赖，`make build-web build-admin` 重新构建页面。
   手动起的中继只有在 `.env.dev` 里设了 `RELAY_STATIC_DIR=web/dist`、`RELAY_ADMIN_STATIC_DIR=web/dist-admin` 时才提供这两份页面；
   页面一直用 `make dev-web` 看的，可以不构建。
3. 核对 `.env.dev` 里有 `CHAIN_MARKET_DB_URL`，没有的话链上服务读不到行情库，交易所估算、清算估算与全景图都会没有数据。
4. 先起中继，再起 `make market-run`、`make chain-run`、`make squeeze-run`。四个服务要用同一版代码：中继按版本号整块校验，
   只升一边时，版本对不上的块会被拒收。

回滚：旧代码启动时报「版本更新、拒绝降级运行」的库，是升级改过结构的，要恢复成升级前的（从 P6 退回 P5 是 `market squeeze chain`）。
先停掉服务（自动运行的用 `make services-uninstall`，旧版卸不掉每天的备份任务），**趁还在新版本上**执行 `make services-restore BACKUP=<留底的名字> SERVICE="<这几个库>"`，不要漏写库名：不写会把 `relay` 也退回去。
恢复完先不要启动，`git checkout <旧提交>`、`make setup`、`make build-web build-admin` 之后再启动：旧版有 `make services-install` 的重新装上，没有的按第 4 步手动起。
留底是 `data/*.before-*.db` 的，把现在的库连同它的 `-wal`、`-shm` 移走，再把留底改回原名。

**电脑休眠**时采集全部停下。醒来后箱体、拐点与哨兵照常每轮更新；K 线与持仓量自动回补（多空比也补，最多往回约 41 小时），补齐后在后台从睡前那一刻逐步补算，
把错过的整点值补上，再换掉线上那份状态（日志 `p2_ledger_frozen`、`p2_ledger_due`、`p2_states_adopted`，通常要两三分钟）。断网超过 5 分钟也这样处理。
睡着期间发生、醒来时仍然成立的破位等，醒来那一轮就会提醒，时刻记的是醒来的时刻；补算才认出来的，已经过去半小时以上的只出现在页面上，不推送。
妖币雷达作废睡前那半轮重新扫；网络还没通、两所都连不上时保留原来的榜单并提示数据源异常，约 1 分钟后再试（日志 `cycle_without_data`）。
整夜合盖时要隔很久才轮到一轮，评分可能几小时才更新一次。每 4 小时一格的正式评分只要这 4 小时里醒过一次就不会缺：先记着账，等补算走到它再算，所以可能晚几个小时才出现在曲线上；整格都睡过去的不补。
运维告警重新等 3 分钟再判断。
补不回来的，对应时段会缺行或为空：

- 强平（链上服务记的 OKX 强平单除外，醒来后能从接口补回）；
- Bybit / OKX 的逐分钟主动买卖量（Coinbase 的会从公开逐笔成交补回）；
- 币安币本位与 Hyperliquid 的持仓量；
- 费率与价格快照、挂单墙、期权链；
- Hyperliquid 的成交与大户持仓，以及链上各项小时读数。

妖币信号的某个窗口在睡着或停机时到期（离最近一轮扫描超过 15 分钟），收益照常回填，「比 BTC」「比同所」先留空，日志记一条 `benchmark_left_empty`，
写明有几个、最早和最晚的窗口终点。妖币服务启动 15 分钟后看一次，之后每 6 小时看一次（睡着的时间也算，睡过了点的醒来几分钟内就看），有空着的就从历史 K 线补算
（日志 `autofill_started`、`benchfill_done`；间隔用 `SQUEEZE_BENCHFILL_INTERVAL_S` 改，`0` 关掉）。
只补每轮价格还留着的（默认最近 10 天内触发的信号），再早的同所名单多半只能近似重建；试过三次还补不上的不再试（`autofill_gave_up`），重启后重新计数。
想看现在还缺多少，跑 `make squeeze-benchfill ARGS=--dry-run`；去掉 `ARGS` 就立刻补，不限 10 天。

要连续的数据就别让它睡：接着电源跑 `caffeinate -is`（合上盖子仍会休眠），或者部署到服务器。

## 测试与检查

改完代码跑一条命令，静态检查与全部测试都在里面，GitHub Actions 跑的是同一份脚本：

```bash
make verify                                    # 静态检查 → 后端、前端、运维脚本的测试，分组并行
make verify STAGES="static py"                 # 只跑其中几段：static、py、web、ops、coverage
make verify-e2e E2E_BROWSER_CHANNEL=chrome     # 改了页面或接口再跑：端到端，用本机装好的 Chrome
```

`make verify` 不需要 `.env.dev`，不读 `data/`，不会碰到正在跑的服务；第一次用时自己按锁文件装依赖；以后拉到新代码、锁文件变了，要自己再跑一次 `make setup`。一台多核开发机上约 2–5 分钟。

| 命令 | 内容 |
| --- | --- |
| `make verify` | ruff、mypy strict、shell 语法、tsc、eslint、泄漏检查，然后并行跑 pytest（分组）、前端与管理后台的构建和 vitest、运维脚本测试。最后核对每条后端用例恰好跑了一次 |
| `make coverage` | 前后端测试连同覆盖率再跑一遍，检查 80% 门槛；比 `verify` 慢几倍，推送前或改动较大时跑 |
| `make verify-e2e` | Playwright 端到端，主站分组并行（`E2E_GROUPS`，默认 3），再跑管理后台的用例 |
| `make hooks` | 安装推送前钩子：每次 `git push` 前逐个提交查密钥、环境变量文件、数据库文件、只留在本机的文档、家目录路径与个人邮箱 |
| `make leak-scan` | 对工作区里会进版本库的文件做同一项检查 |
| `make audit` | 查前后端依赖的已知漏洞（访问 npm 与 PyPI；查不成也算失败） |
| `make test` / `make lint` | 逐项跑、不分组：测试（后端不算覆盖率）与静态检查，也可以单独跑 `test-py`、`test-web`、`test-ops`、`test-admin`、`lint-py` 等 |
| `make e2e` | 不分组的主站端到端，占用回环地址的 18080 / 18081 端口（用 `E2E_PUBLIC_PORT` / `E2E_INGEST_PORT` 改） |
| `make compose-config` | 用模板占位值解析 compose 文件，不需要启动 Docker |
| `make schema` | 改了契约模型或样例数据后，重新导出 JSON Schema 与夹具 |

只跑一个包：`uv run pytest services/relay`；只跑前端、不算覆盖率：`pnpm -C web test:quick`。

- **并行数**：`VERIFY_JOBS` 是后端测试的分组数，默认取 CPU 核数、最多 10。机器在忙别的，就调小它。
- **日志**：每一组的日志、上次的用时、端到端失败时的截图都在 `.verify/`，不进版本库，可以随时删。
- **端到端**：每一组在临时目录里自己起中继、现场发码、回放样例，跑完即删；端口从 18600 起（`E2E_BASE_PORT`），不读 `.env.dev`。
  不用本机 Chrome 的，先装一次浏览器：`pnpm -C web exec playwright install chromium`（约 150 MB）。
- **换浏览器跑**：平时只跑 Chromium。要试 Firefox、WebKit 或手机尺寸，见「[多浏览器端到端](#多浏览器端到端)」。
- **推送前钩子**：自己还想拦的词，每行一个写进 `.git/info/leak-words`（`re:` 开头的按正则），这个文件只在本机。
  确认是误报时用 `git push --no-verify` 跳过。已经有别的 `pre-push` 钩子时不会覆盖。

### GitHub Actions 跑什么

| 时机 | 内容 |
| --- | --- |
| 推送到 `main`、每个 PR、手动触发（`.github/workflows/ci.yml`） | 静态检查与全部历史提交的泄漏检查、后端测试（4 组）、前端、运维脚本、Chromium 端到端（2 组）。覆盖率门槛在 PR 上不跑 |
| 每周一 03:17 UTC、手动触发（`weekly.yml`） | Firefox、WebKit 与手机尺寸的端到端，依赖漏洞检查 |

端到端失败时，日志、截图与 trace 作为附件保留 7 天。每周那份在 GitHub 上手动触发跑通过一次，还没有等到它自己按周触发。

`make help` 列出全部目标。

## 部署

单机 Docker Compose：Caddy 对外提供 80 / 443 并自动申请证书，托管前端静态文件，把 `/api` 反代到中继；
妖币雷达通过内部网络把结果推给中继的写入口。写入口不映射到宿主机，公网访问不到。

下文的 `dc` 都是 `docker compose -f ops/compose.yml` 的简写，命令都在仓库根执行。每次打开终端先定义一次：

```bash
dc() { docker compose -f ops/compose.yml "$@"; }
```

### 1. 准备机器

- 一台 Linux 云主机。起步配置参考：2 核 4G、系统盘 40 GB 以上（怎么算见「[磁盘占用](#磁盘占用)」）。
- 地区选**能正常访问币安、OKX、Bybit、Coinbase、Hyperliquid、Deribit 接口**的地方，否则需要另备代理，
  并把 `SQUEEZE_HTTP_PROXY`、`MARKET_HTTP_PROXY`、`CHAIN_HTTP_PROXY` **三个都填上**（各服务只认自己的那个）。
  代理装在同一台机器上时写 `host.docker.internal:<端口>`，让它监听 docker0 的地址（通常是 `172.17.0.1`，不要监听 `0.0.0.0`）；
  开了 ufw 的要放行来自容器网段的连接，否则容器连不上代理。
- 在云厂商的**安全组**里只放行 22（建议限制来源 IP）、80、443（TCP 与 UDP）。ufw 拦不住 Docker 发布的端口，不能只靠它。
- 安装 Docker Engine（**28 或更新**）与 Compose 插件（**2.24 或更新**，更早的不认编排文件里的可选环境文件），按 Docker 官方文档。更早的 Docker Engine 里，同一二层网络上的其他主机
  可能访问到只绑 `127.0.0.1` 的管理端口。

### 2. 准备域名

把域名的 A 记录指向这台机器。**解析生效后再启动**，否则证书申请会失败并可能被限流。

**先不要加 AAAA 记录。** 容器网络默认只有 IPv4，IPv6 访客经宿主机转进来以后都变成同一个网关地址，
会共用每 IP 10 次的登录名额——一个人就能把其他 IPv6 用户锁在外面。要支持 IPv6：

1. 把 `ops/.env` 里的 `EDGE_ENABLE_IPV6` 设成 `true`，`dc down`（不带 `-v`）再 `dc up -d`。
2. 此时还没有 AAAA，从外网的一台机器上指定地址来测，两条都应返回 401（`invalid_code`）：

   ```bash
   curl -4 -H 'Content-Type: application/json' -d '{"code":"x"}' https://<你的域名>/api/auth/login
   curl -6 --resolve '<你的域名>:443:[<服务器的 IPv6 地址>]' -H 'Content-Type: application/json' -d '{"code":"x"}' https://<你的域名>/api/auth/login
   ```

3. 看 `dc logs relay` 里两条 `login_rejected` 的 `ip` 是不是那台机器的公网地址，且没有 `client_ip_not_preserved`。都对了再加 AAAA。

### 3. 填写环境变量

```bash
git clone <你的仓库地址> crypto-desk && cd crypto-desk
cp ops/.env.example ops/.env && chmod 600 ops/.env
```

编辑 `ops/.env`，至少填这几项：

| 变量                  | 说明                                                                          |
| --------------------- | ----------------------------------------------------------------------------- |
| `RELAY_CODE_PEPPER`   | `openssl rand -hex 32` 生成。**发出订阅码之后不能再改**，否则已发的码全部失效 |
| `RELAY_INGEST_SECRET` | 再执行一次 `openssl rand -hex 32`，不要和上一个相同                           |
| `SITE_ADDRESS`        | 你的域名，不带 `https://`                                                     |
| `ACME_EMAIL`          | 接收证书通知的邮箱                                                            |
| `RELAY_CODE_PREFIX`   | 订阅码前缀                                                                    |

其余变量的含义见 `ops/.env.example` 里的注释。缺少必填项时 compose 会直接报错并指出是哪一个。

**现在就把 `ops/.env` 另存一份**到密码管理器，或加密后放到别的机器。每日备份里没有它：库里只存订阅码的哈希，
丢了 `RELAY_CODE_PEPPER`，备份恢复得再完整，已发出的订阅码也全部作废，没有办法补救。

### 4. 启动

```bash
docker compose -f ops/compose.yml up -d --build
docker compose -f ops/compose.yml ps
docker compose -f ops/compose.yml logs -f --tail 100
```

`relay` 显示 healthy 之后其余服务才会启动。各页面的数据是陆续出来的，在一台 Mac 的 Docker Desktop 上从空库启动的实测时间（交易所接口能正常访问，云主机上快慢会不同）：

| 启动后 | 出现的数据 |
| --- | --- |
| 约 30 秒 | 行情、衍生品、结构、期权、价位阶梯、宏观 |
| 约 2 分半 | 链上与各交易所的大户、清算、全景 |
| 约 4 分钟 | 妖币雷达的第一轮扫描 |
| 约 8 分半 | 箱体、拐点、哨兵、综合评分（要等最近 63 天的历史回补完） |

更早的历史（默认共 98 天）在后台接着补，补完后结构状态自动重建一次，期间页面照常更新。
回补时个别天数没拉到会记 `backfill_chunk_failed`，不用处理：服务会在之后的巡检里自动补上。

### 5. 生成订阅码

```bash
docker compose -f ops/compose.yml exec relay \
  python -m relay admin codes create --label "客户A" --days 30 --devices 3 --count 1
```

把打印出来的订阅码发给用户，用 `https://<你的域名>` 登录。也可以发带码链接 `https://<你的域名>/#code=<订阅码>`
（`#` 后面的内容不会发给服务器）。

### 更新版本

第一次升级前确认 `ops/.env` 里有 `IMAGE_TAG=` 这一行（没有就补上 `IMAGE_TAG=local`），并记下它现在的值，回滚要用。然后整段执行，任何一步失败都会停下：

```bash
dc --profile tools run --rm backup backup.sh "pre-upgrade-$(date +%Y%m%d-%H%M)" &&
  git pull --ff-only &&
  sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$(git rev-parse --short HEAD)/" ops/.env &&
  dc build --pull &&
  dc up -d --no-build
```

- 升级前的备份要像上面这样带名字：不带名字的写进当天（UTC）的目录，会被之后的每日备份覆盖。带名字的不参与轮转，用不着了要自己删。
- 镜像用提交号当标签，旧镜像才留得住。**不要用 `up -d --build` 升级**：没换标签就重新构建，会把回滚要用的旧镜像顶掉。
- 有的版本升级时要额外的磁盘余量、或要先停某个服务（P6 两样都要），动手前先看对应那一期的升级须知，P6 的见「[P6 升级须知](#p6-升级须知)」。
- `--pull` 会顺带更新 Caddy、Python 等基础镜像的安全补丁。
- 只调规则文件不用重新构建，见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」。自己改了仓库里的其他文件、要重新构建的，先给 `IMAGE_TAG` 换个新值（如 `<提交号>-rules1`），再 `dc build && dc up -d --no-build`。
- 确认没问题后用 `docker images 'crypto-desk/*'` 看有哪些旧标签，留最近两三个，其余 `docker rmi`；`docker image prune -f` 清掉没有标签的层。

**回滚**（切到旧提交后本文档也会变旧，先把这一节留在另一个窗口）：

1. 旧版本的日志里会出现 `db_schema_too_new`（行情库）、`chain_db_schema_too_new` 或 `squeeze_db_schema_too_new` 的，是那次升级改过库结构。
   **趁还在新版本上**先恢复升级前的备份，而且**只点名报错的那个库**：`dc stop relay squeeze market chain`，
   再例如 `dc --profile tools run --rm backup restore.sh pre-upgrade-<时刻> chain`。库结构没变的跳过这步。
   - **不要漏掉库名**：不带库名会把 `relay.db` 也一起恢复，备份之后的发码、吊销、延期、踢人全部退回去。
   - `relay_db_schema_too_new` 只是一条告警，中继照常运行，**不需要**为它恢复 `relay.db`。
   - 恢复完先不要启动，接着做第 2 步：直接起来的还是新版本，会把刚恢复的库再升级一遍。
   - 从 P6 退回到 P5：`market`、`squeeze`、`chain` 三个库都要恢复。
   - 退回到 P5 之前的版本时，`relay.db` 与 `squeeze.db` 都不用恢复：那时的代码不检查这两个库的版本号，能正常读写升级后的库。
2. 把 `ops/.env` 的 `IMAGE_TAG` 改回旧值，`git checkout <旧提交>`，再 `dc up -d --no-build`。
   `--no-build` 不能省：旧镜像已经删掉时它会报错，不带的话会用手头的源码悄悄构建出一个假的「旧版本」。
3. 下次升级前先 `git checkout main`，否则 `git pull` 会失败。

回滚到 2026-12-24 之前的版本时，那时的编排文件不认 `CDN_TRUSTED_RANGES`、`CDN_CLIENT_IP_HEADER`、`EDGE_ENABLE_IPV6`，也没有 `host.docker.internal`：
用了 IPv6 的先撤掉 AAAA，代理填了这个名字的改成宿主机地址。

## 运维

`dc` 的定义见「[部署](#部署)」开头。

### 订阅码与会话

```bash
dc exec relay python -m relay admin codes list                 # 全部订阅码及状态
dc exec relay python -m relay admin codes extend <id> --days 30  # 续期
dc exec relay python -m relay admin codes revoke <id>          # 吊销订阅码
dc exec relay python -m relay admin codes restore <id>         # 恢复误吊销的码；不改到期日，设备要重新登录
dc exec relay python -m relay admin codes edit <id> --devices 2  # 改设备上限（还有 --label / --note）；调低不会立即踢人
dc exec relay python -m relay admin audit logins --hours 24    # 登录记录，末尾列出疑似共享的码
dc exec relay python -m relay admin sessions list              # 查看在线会话
dc exec relay python -m relay admin sessions list --code-id <id>   # 只看某个订阅码的会话
dc exec relay python -m relay admin sessions kick <会话id>      # 踢掉某个会话
```

### 运维告警

中继自己盯着整套系统，出事时把消息发到**运维群**（与哨兵的 `NOTIFY_*` 是两套，请用单独的机器人和群，免得互相淹没）。
在 `ops/.env` 里填 `RELAY_OPS_*`（渠道写法与「[推送渠道](#推送渠道)」一节相同，可以只填一个），`dc up -d relay` 之后自检：

```bash
dc exec relay python -m relay admin ops-test --channel telegram   # 或 feishu / wecom；只发一条测试消息
```

一个渠道都不填也照常判断，只是告警只出现在管理后台「数据健康」页与中继日志里。

| 规则 | 什么时候报 |
| --- | --- |
| `ops_block_stale` | 某个服务的数据块超过 3 倍更新间隔（至少 3 分钟）没有更新；按服务合并成一件事 |
| `ops_source_down` | 某个数据源断开超过 5 分钟，或从没连上过超过 10 分钟 |
| `ops_login_global_limited` | 全局登录限速被触发（近 30 天没登录过的网段会登不进来，老用户另有预留名额） |
| `ops_login_bruteforce` | 10 分钟内无效订阅码 30 次，或被限速的来源达到 5 个 |
| `ops_client_ip_lost` | 拿不到访客的真实 IP，按 IP 的限速会把所有人算成一个 |
| `ops_admin_login_failed` | 10 分钟内管理后台口令输错 5 次 |
| `ops_code_sharing` | 某个订阅码疑似共享，只通知一次 |
| `ops_backup` | 备份失败、超过 26 小时没有新备份、或某个库明显变小；启用 48 小时仍没有备份也会报一次 |
| `ops_disk_low` | 数据盘剩余低于 10% 且不足 30 GB，或不足 5 GB；低于 5% 且不足 15 GB，或不足 2 GB，升为严重 |

- 越线时报一条，恢复时再报一条，持续期间每 6 小时提醒一次；反复停停走走的，要稳定一段时间才报恢复。
  例外：疑似共享与「从未备份过」是提示，只说一次，没有恢复消息。
- `ops_source_down` 里的 `chain.prune` 不是外部数据源，是链上服务的后台清理没按时做成：读数不受影响，只是库会一直变大，见「[链上库的体积](#链上库的体积)」。
  它报出期间重启链上服务，会先收到一次「数据源恢复」，仍没做成的话约 40 分钟后再报；做没做成以日志 `store_pruned` 为准。
- 启动后、以及电脑从睡眠中醒来后的 3 分钟内不判断，等各服务先把数据补上来；从没收到过的块不报停更。
- 磁盘本来就越线的机器，启动约 3 分钟后就会收到告警。大硬盘剩余不到 10%、但还有 30 GB 以上的不报。
- 阈值在 `services/relay/src/relay/opsalert/rules/ops_alerts_v1.json`（现在是 `ops-alerts-v2`），改了要换 `rule_version` 并重新构建镜像。
- `RELAY_OPS_*` 填错时中继拒绝启动并在日志里写明是哪一项，与其他变量一致。
- 中继自己停了就没人告警。填了 `RELAY_OPS_HEARTBEAT_URL`（例如 healthchecks.io 给的地址，当密钥保管）后，中继每分钟访问它一次，
  由对方在收不到时通知你。它发现得了中继停掉，发现不了只有公开端口卡死。
- 永久停用某个服务后会一直提醒：停掉中继，删掉数据目录 `blocks/` 里那几个块的文件再启动。
- `BACKUP_TARGET` 指向另一块盘时，中继看不到那块盘的剩余空间。

### 备份

`ops/backup.sh` 在线备份四个库（不需要停服务）并打包块文件，每天一个目录（UTC 日期）
`YYYY-MM-DD/{relay,squeeze,market,chain}.db.gz`、`blocks.tar.gz`、`pepper.fingerprint`，只保留最近 `BACKUP_KEEP_DAYS` 天。
每个库备份后都做完整性校验，空库也算失败；空间不够时跳过该库、不会写到一半把磁盘占满。任何一项失败时退出码非 0，其余项照常备份；
轮转不会删掉某个库的最后一份好备份，哪怕它已经超过保留天数。

```bash
dc --profile tools run --rm backup                                   # 当天的例行备份；同一天再跑会覆盖当天那份
dc --profile tools run --rm backup backup.sh before-cleanup-20261224  # 带名字：单独一个目录，不会被覆盖，也不参与轮转
```

升级前、动数据前、出了问题想先留个底，都用**带名字**的。名字以小写字母开头，只能有字母、数字和 `.` `_` `-`；重名会被拒绝。
它们不会自动清理，用完手工删：`dc --profile tools run --rm backup rm -rf /backup/<名字>`。

每天定时执行：用 **root** 的 crontab（`sudo crontab -e`，时间按需调整）。普通用户写不进 `/var/log`，
那样整条命令都不会执行，而且没有提示。

```cron
15 3 * * * cd /path/to/crypto-desk && docker compose -f ops/compose.yml --profile tools run --rm -T backup >> /var/log/crypto-desk-backup.log 2>&1
```

备份失败、超过 26 小时没有新备份、或某个库明显变小时，中继会发[运维告警](#运维告警)；没配 `RELAY_OPS_*` 渠道就只显示在管理后台和日志里。
仍然建议第二天、之后每周，用 `dc --profile tools run --rm backup restore.sh` 列一下已有的备份（不改任何东西），
看日期是不是连续、大小是不是正常；再到日志里搜 `"level":"error"` 与 `db.shrunk`。

- **`db.shrunk`**：某个库的备份比上一份正常的小了一半以上。先查源库是不是被清空或换过。在大小恢复、或你认可之前每天都会告警，
  缩水前那一天的目录会一直留着（多占一份空间）。确认是正常变小的，就执行日志里给的那条删标记的命令，之后以新的大小为准。
  同一天里重跑时变小，会保留当天早些时候那份、不替换；要留下现在的样子就另做一份带名字的备份。
  升级到 P6 之后，链上库会正常变小，第一次每日备份多半会报它，处理办法见「[P6 升级须知](#p6-升级须知)」。
- **`permission.denied`**：文件或目录的属主、权限不对，日志里写着修复命令，照抄执行；个别情况要改两次（先属主、再权限位）。

备份默认写进命名卷 `backup_data`。想直接落到宿主机目录，在 `ops/.env` 里设 `BACKUP_TARGET=<绝对路径>`，
并先执行 `sudo mkdir -p <路径> && sudo chown 10001:10001 <路径>`（容器内以 uid 10001 运行）。

- **备份和数据在同一台机器上不算备份**——请再用 rsync / 对象存储等方式同步到别处。文件只有 uid 10001 和 root 能读，同步要用 root 跑。
  用默认命名卷的，这样拷出来：`dc --profile tools run --rm -T backup tar -C /backup -cf - 2026-12-24 > 2026-12-24.tar`。
- **`ops/.env` 不在备份里**，要单独加密保存，不要和 `relay.db` 明文放在一起。`pepper.fingerprint` 只是一段校验值，
  用来在恢复时认出胡椒是不是同一个，推不出胡椒本身。
- **原始快照归档库默认不备份**（几百 MB，丢了只是少一份核对材料）。要备就设 `BACKUP_MARKET_RAW=1`，每七天带上它一次；恢复时点名 `market_raw`。
- **备份后自动同步**：在 `ops/.env` 里用单引号写 `BACKUP_AFTER_COMMAND`，每次备份结束后执行（部分失败也执行）。命令里能用
  `$BACKUP_RESULT`、`$BACKUP_RESULT_DIR`、`$BACKUP_LABEL`、`$BACKUP_DIR`；脚本放进 `ops/hooks/`，容器里是 `/hooks`；
  要用的凭据写进 `ops/.env.backup`，不要直接写在命令里。
  备份容器默认没有网络，要传到外面再设 `BACKUP_NETWORK_MODE=bridge`。最多跑 `BACKUP_AFTER_TIMEOUT_S` 秒（默认 3600）。
  它失败只在备份日志里记 `after.failed`，不改备份结果，运维告警也看不到，要自己定期去对方那边看一眼。
- **不要用 `docker volume prune -a`** 腾空间：备份任务跑完即退，`backup_data` 平时不属于任何容器，会被当成没用的卷删掉。

### 恢复

```bash
dc --profile tools run --rm backup restore.sh                # 列出有哪些备份
dc stop relay squeeze market chain
dc --profile tools run --rm backup restore.sh 2026-12-24     # 日期或名字；恢复四个库与块文件，只要其中几个就在后面写，如 market chain
dc start relay squeeze market chain
```

- **不要用 `docker cp` 或 `sudo cp` 把库拷回去**：文件会归 root，而服务以 uid 10001 运行，写不进就会拒绝启动，日志里写着「检查文件属主/权限」。
  遇到这种情况不必恢复备份，把属主改回来就好（路径按日志里的换）：
  `dc --profile tools run --rm --user 0 --cap-add CHOWN backup sh -c 'chown 10001:10001 /data/relay/relay.db*'`。
- 列表里标着「比之前小很多」的，可能是库被清空之后才备份的；恢复它只告警不拦，拿不准就用日志里指出的那个日期。
- 脚本先校验、全部通过才替换，中途失败会自动复原。现有的库改名成 `<库>.before-restore-<时刻>` 留在原处；
  确认没问题后按脚本最后打印的命令删，它们也占磁盘。
- 服务还开着库时脚本会拒绝（2026-12-24 之前版本的妖币雷达除外：它空闲时探不出来，要自己确认停了）。库已经损坏、脚本判断不了时，确认四个服务都停了再强制：
  `dc --profile tools run --rm -e RESTORE_FORCE=1 backup restore.sh <日期>`（写成宿主机的环境变量传不进容器）。
- 恢复 `relay` 会让那次备份之后的发码、吊销与恢复、延期、改设备上限、踢人全部回退，恢复后要核对一遍 `dc exec relay python -m relay admin codes list`。
- **换新机器**：
  1. 放回**原来的** `ops/.env`（胡椒与备份时不同的话，脚本会拒绝恢复 `relay`），`dc up -d --build relay squeeze market chain` 起一次，
     让数据卷以正确的属主建好。先不启动 Caddy：域名还指着旧机器时，证书申请会失败。
  2. 把备份放进去：设了 `BACKUP_TARGET` 的拷进那个目录并 `chown -R 10001:10001`；用命名卷的执行
     `dc --profile tools run --rm -T backup tar -C /backup -xf - < 2026-12-24.tar`。
  3. 走上面的恢复步骤，把域名指过来，再 `dc build caddy && dc up -d --no-build`。
- 行情库与链上库丢了也能重来（`market` 重新回补，`chain` 重新采集），只是 Bybit / OKX 的成交流累计、大额成交、动向与强平记录补不回来。

### 磁盘占用

| 占用 | 量级 |
| --- | --- |
| `chain.db` | P6 起瘦身。本机升级实测（约 33 小时的数据）：942 MB 变成 294 MB。稳定后约 1.7 GB（推算）。升级那一次另外要留余量，见「[P6 升级须知](#p6-升级须知)」 |
| `market.db` | 回补 98 天后本机实测约 178 MB，再导入历史回放样本与评分基线约 195 MB；保留 220 天，推算 0.7–1 GB |
| `market_raw.db` | 每小时一份期权链与两家现货订单簿，保留 400 天，推算约 630 MB |
| `squeeze.db` | 打分输入每小时留一份、保留 180 天，推算一百多 MB |
| 快照归档 | 本机实测约 47–48 MB / 天（未抽稀）；7 天后开始抽稀，一年的体积待实测 |
| 每日备份 | 压缩到原来的约 35%–40%；默认留 14 份（`BACKUP_KEEP_DAYS`），合计约为四个库总大小的 5 倍。其中链上库稳定后 14 份约 9 GB（推算），待实测 |
| 镜像 | 每个版本约 420 MB（Python 327 MB、网页 89 MB），各版本共用基础层，实际增量更小；旧标签要自己清 |

稳定值都是推算。上线后隔一周看一次 `docker system df -v`，涨得比表里快就调低保留天数或换大盘。

### 日志与健康

```bash
dc ps                              # relay、caddy、market、chain、squeeze 都带健康检查；后三个看上次成功采集 / 发布的时刻
dc logs -f --tail 200 squeeze      # 结构化 JSON 日志
curl -fsS https://<你的域名>/healthz
```

数据是否新鲜可以直接看前端：块的年龄超过更新间隔的 1.5 倍显示「数据延迟」，超过 3 倍显示「数据过期」；
某个数据源异常时顶部会出现告警条。

日志里 Deribit 返回 400 `method_switched_off_by_admin`（`http_failed`）是对方临时关了那个接口，2026-12-24 一天就有 137 条，不用处理，恢复后自动续采。

### 轮换密钥

- `RELAY_INGEST_SECRET`：改 `ops/.env` 后执行 `dc up -d`，中继与三个采集服务会一起重建。
- `RELAY_CODE_PEPPER`：**不要轮换**。改了之后所有已发订阅码都无法登录，只能全部重新生成。

## P1：BTC 主终端（行情与衍生品）

接口约定见 [docs/04-P1-实现规格.md](docs/04-P1-实现规格.md)。P1 在 P0 之上增加：

- **行情服务 `market`**：采集币安（现货 / U 本位 / 币本位）、Bybit、OKX、Coinbase、Hyperliquid、Deribit 期权链与稳定币市值，
  只用公开只读接口，**不需要任何交易所密钥**；计算并发布六个块，另把最新价每秒最多一次推给中继。
- **中继**：新块经契约注册表自动支持；新增实时价通道（写入口 `POST /ingest/price`、SSE 的 `event: price`、`GET /api/price`）。
- **前端**：`/terminal` 页。

| 块            | 契约版本          | 更新间隔 | 内容                                                    |
| ------------- | ----------------- | -------- | ------------------------------------------------------- |
| `market`      | `market-1.0`      | 60 秒    | 现价、ATR、MA55 滤网、Coinbase 溢价、期权 KPI、痛点磁吸 |
| `derivatives` | `derivatives-1.2` | 60 秒    | 资金费率、全所 OI、现货主动净买卖、永续基差             |
| `structure`   | `structure-1.0`   | 60 秒    | 月 / 周 / 日成交量分布与裸 POC                          |
| `options`     | `options-1.0`     | 300 秒   | 各交割日、GEX、Gamma Flip、关键价位                     |
| `ladder`      | `ladder-1.2`      | 60 秒    | 价格梯度图（「已发生」一侧由 P2 接入）                  |
| `macro`       | `macro-1.1`       | 3600 秒  | 稳定币市值；其余宏观条目由 P4 接入                      |

### 本地运行

P0 的步骤照旧（`make setup` → `make dev-relay` → `make code` → `make dev-web`）。P1 新增的命令：

| 命令                   | 作用                                                                               |
| ---------------------- | ---------------------------------------------------------------------------------- |
| `make seed`            | 把 P0 与 P1 的样例夹具一起灌进本地中继（不连外网），`/terminal` 页即可看到样例数据 |
| `make seed-market`     | 只灌终端页的九个块（`python -m market replay --fixtures tests/fixtures/contract`） |
| `make market-backfill` | 回补 98 天 1 分钟 K 线到本地行情库（`python -m market backfill`，会访问外网）      |
| `make market-once`     | 采集计算一轮、发布后退出（`python -m market once`，会访问外网，需先起中继）        |
| `make market-run`      | 常驻：按周期发布九个块并推实时价（`python -m market run`，Ctrl-C 停止）            |

连真实数据源的推荐顺序：先 `make dev-relay`，另开终端 `make market-backfill`（只需做一次，之后增量补），再 `make market-run`。
常驻模式（`market run`）启动时先补最近 63 天、补完就开始出全部的块，更早的到 98 天为止在后台接着补；之后每小时自动重跑（已齐的分片只做条数检查，交易所本身就缺数据的分片 24 小时内不再重拉），没补齐时先隔 1 分钟再试、之后翻倍，最长 1 小时；回补未完成或中途失败会出现在页头的数据源健康里（`market.backfill`）。
没有回补或回补不足时，依赖长窗口的字段（成交量分布的周 / 月线、30 日基差 z 值等）是 null，页面显示「—」或「积累中」，不会用不完整的窗口冒充。
`make dev` 仍然只起中继与前端，不会自动连交易所；要实时数据就另开终端跑 `make market-run`。

本地行情库默认是 `data/market.db`。P0 时期生成的 `.env.dev` 里没有 `MARKET_*` 变量也能跑（都有默认值）；
要改标的、周期或代理，把 `ops/dev.env.example` 里「行情服务」一节的几行抄进 `.env.dev` 再改。
直连不了交易所时填 `MARKET_HTTP_PROXY`（支持 `socks5://`）。

### 部署与运维变更

`ops/compose.yml` 新增 `market` 服务，升级方式见「[更新版本](#更新版本)」。
`ops/.env` 不需要新增必填项（`MARKET_*` 全部有默认值，见 `ops/.env.example`）。

- **镜像**：与中继、妖币雷达共用 `ops/docker/Dockerfile.python`，启动命令 `python -m market run`。
- **网络**：和妖币雷达一样在计算侧——接 `ingest`（内部网络，固定地址 `MARKET_INGEST_IP`，默认 `172.30.20.21`）与 `egress`（访问外部数据源），
  不接 `edge`、不映射端口。中继的写入白名单 `RELAY_INGEST_ALLOW_IPS` 由 compose 自动设成三个计算侧服务的固定地址。
  **改过 `INGEST_SUBNET` 的部署**要同时把 `MARKET_INGEST_IP` 设到新网段里。
- **数据卷**：独立的 `market_data`（库在 `/data/market.db`）。1 分钟 K 线默认保留 220 天（月线裸 POC 回看 6 个月所需的下限约 218 天），体积比中继与妖币雷达的库大得多；原始快照归档 `market_raw.db` 也在这个卷里。
- **健康检查**：`market` 没有 HTTP 端口。服务每轮结束把「上次成功采集」「上次成功发布」的时刻原子写入状态文件
  （`MARKET_STATUS_PATH`，容器里是 `/data/market.status.json`），由 `ops/market-healthcheck.py` 读它；
  任一时刻距今超过 `MARKET_HEALTH_MAX_AGE_S`（默认 300 秒）、从未成功过、或状态文件不存在 / 读不懂，即 `unhealthy`。
  不再看库文件的修改时间：数据源全断或发布全部被拒时库照样在被写，那证明不了还在产出数据。
  compose 没有配自动重启不健康容器的机制，这个状态只用于 `dc ps` 与外部监控；数据停更另由中继的[运维告警](#运维告警)发现。
- **优雅停止**：`stop_grace_period` 取 `MARKET_STOP_GRACE_PERIOD`（默认 30 秒），超时才强杀。
- **回补**：首次部署后执行一次（会访问外网，耗时取决于交易所限流）。一次性容器会占用 `market` 的固定地址，所以先停再跑：

  ```bash
  dc stop market
  dc run --rm market python -m market backfill
  dc start market
  ```

- **备份**：`ops/backup.sh` 把 `market.db` 也备上。
  新增必填变量 `MARKET_DB_PATH`（compose 已自动设置；在 compose 之外直接调用脚本的要自己补上）。
  `market` 还没启动过、库文件不存在时，该项记为失败（退出码 1），其余项照常备份。
  恢复步骤见「[恢复](#恢复)」。行情库丢了也可以不恢复，重新 `backfill` 即可；只是 Bybit / OKX 成交流累计的买卖量与历史快照补不回来（Coinbase 的会自动补最近 30 天）。
- **日志**：`dc logs -f --tail 200 market`；健康检查的最近几次输出：`docker inspect --format '{{json .State.Health}}' crypto-desk-market-1`。
- **轮换 `RELAY_INGEST_SECRET`**：改 `ops/.env` 后 `dc up -d`，中继、妖币雷达、行情服务三个容器一起重建。

### 新环境变量

规格第 8 节：`MARKET_DB_URL`、`MARKET_SYMBOL`（默认 `BTC`）、`MARKET_HTTP_PROXY`、`MARKET_INTERVAL_S`（60）、
`MARKET_OPTIONS_INTERVAL_S`（300）、`MARKET_MACRO_INTERVAL_S`（3600），复用 `RELAY_INGEST_URL` 与 `RELAY_INGEST_SECRET`。
部署时 `MARKET_DB_URL` 与 `RELAY_INGEST_URL` 由 compose 自动设置。

只在 `ops/` 里使用的：`MARKET_INGEST_IP`（容器固定地址）、`MARKET_HEALTH_MAX_AGE_S`（探活阈值，建议不小于主周期的 3 倍）、
`MARKET_STOP_GRACE_PERIOD`（停止宽限）；备份脚本的 `MARKET_DB_PATH`；服务写状态文件的 `MARKET_STATUS_PATH`（本地默认 `data/market.status.json`，设为空串则不写）与探活脚本读它的
`MARKET_HEALTH_STATUS_PATH`（compose 把两者都固定为 `/data/market.status.json`；旧的 `MARKET_HEALTH_DB_PATH` 已废弃）。

行情服务另有一批带默认值的调优项（回补天数、保留天数、HTTP 重试与限流、WS 心跳、实时价节流等 `MARKET_*`），
定义在 `services/market/src/market/config.py`。常用的几个 compose 会传（见 `ops/.env.example`），其余的写进 `ops/.env.market`。
业务阈值（费率水位、基差告警、档宽等「自定基线」）不走环境变量，在规则文件 `services/market/src/market/rules/v1.json`，
用 `MARKET_RULES_PATH` 指向自己的版本。两件事的做法见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」。

### P1 数据口径说明

单位全链路一致（采集 → 存储 → 计算 → 契约 → 前端）：价格为美元；`*_btc` / `*_base` 为币数量；`*_usd_m` / `*_m` 为百万美元；
`*_pct`、费率、基差、波动率（DVOL、IV、偏度）为百分数（`0.01` 即 0.01%）；`oi_share` 为 0–1 小数；时刻为 UTC 毫秒；周期按 UTC 切分。
缺数据一律为 null，页面显示「—」或「积累中」，不显示 0。

- **现价**：币安 U 本位 `aggTrade` 最新成交价，经中继每秒最多推一次；块里的 `price` 是该块生成那一刻的快照。
- **24h 涨跌**：现价对比币安永续 24 小时前那一分钟的收盘价（滚动窗口，与交易所页面的口径相同，数值会差几个基点）。
- **ATR**：币安永续已收盘的 1h / 4h K 线，Wilder ATR(14)。**MA55**：最近 55 根已收盘日线收盘价的均值。
  高周期 K 线只用连续的尾段；最新一根已经落后超过一个周期（采集中断）时 ATR / MA55 为 null，不拿旧 K 线冒充。
  K 线收盘后再等 3 秒才取，避免本机时钟略快时把还没收盘的那根当成已收盘。
- **Coinbase 溢价**：Coinbase `BTC-USD` 现货价 − 币安 `BTCUSDT` 现货价。两边计价货币不同（USD 对 USDT），所以它同时包含 USDT 的折溢价。
  两条腿的采样时刻相差超过 15 秒（`spot_pair_max_skew_s`）时不出值，避免把时间差算成溢价。
- **资金费率**：统一折成 8 小时等效。币安取 `lastFundingRate`、Bybit 取 `fundingRate`、OKX 取当期 `fundingRate`（都是 8 小时一期）；
  Hyperliquid 每小时结算，×8。Δ1h / Δ4h / Δ24h 是 8 小时等效费率的差值（百分点），需要服务连续运行相应时长才有值。
- **OI**：全部换算成 BTC 数量与美元，并统一成**单边口径**（一张合约只算一次，不是多空两侧之和）。币安 U 本位 = 币数量 × 标记价；
  币安币本位 = 张数 × 100 美元面值，再 ÷ 标记价得 BTC；Bybit 用接口的单边字段 `singleOpenInterest` / `singleOpenInterestValue`
  （缺失时取双边值 ÷ 2 并记日志）；OKX 用 `oiCcy` / `oiUsd`；Hyperliquid 的接口值是两侧之和，÷ 2 后 × 标记价。合计行是当前有值的场所相加：
  **缺哪几家就在 `missing_venues` 里点名**，五家全缺才是 null；Δ4h / Δ24h 只在计入合计的每一家两端都有值时给出，合计与变化量始终是同一组场所。
  合计行的 24h 归因只含有主动买卖量的场所（币安 U 本位与币本位、Bybit、OKX）。
- **OI 24h 归因**：逐整点小时，按该小时价格方向（**该小时开盘价 → 收盘价**）× OI 方向归到开多 / 平多 / 开空 / 平空，累计 |ΔOI|（币数量）；该小时 CVD 与价格反向记不明。
  要求该小时 60 根 1 分钟 K 线价格齐全、至少 55 根有主动买卖量（规则 `min_hour_minutes`，净量不放大），并且可归因小时不少于 `min_hours`；否则为 null。
  币安 U 本位与币本位的买卖量来自 K 线（可回补）；Bybit / OKX 来自成交流。OKX 某个小时有买卖量的分钟不足 55 根时，改用交易所公布的官方小时值
  （写入前与 K 线成交量、与分钟齐全的小时各核对一次，差超过 1% 不用；日志 `oi_flow_uses_official_hours`）。Bybit 没有可补的历史。
  Hyperliquid 没有成交流，恒为 null（页面标「无成交流」）。
  币本位的 ΔOI 按**张数**的变化算，再用小时末价折成币：张数没动、只是涨价时不会算成平仓。所以它各类之和与 24h 变化对不上是正常的。
  币安 U 本位、Bybit、OKX 的 OI 历史会自动回补（见下一条）。币本位没有 OI 历史可补、Bybit 没有买卖量历史可补，这两家要**连续运行约 20 小时**
  归因才会出现，之前显示「积累中」。
- **OI 历史回补**：启动时与每小时各查一遍断档，用交易所的历史接口补：近 25 小时按 5 分钟，更早到 31 天按 1 小时。
  写入前先和最近的实时点比，偏差超过 1% 就整批不用，24 小时后再试。币安币本位的历史比实时系统性高 2.6%–4.7%，所以一直不用；
  Hyperliquid 没有历史接口。已有的实时点从不覆盖。补到套单已经算过的 4H 收盘时，结构状态会在后台从零重建一次
  （日志 `p2_oi_filled_behind_cursor`），否则那几根 K 线上的套单永远认不出来；这个安排记在库里，重启也不会忘。
- **现货主动净买卖**：净量 = 主动买入 − 主动卖出（BTC）。币安来自现货 K 线自带的主动买入量，回补后立即可用；
  Coinbase 靠成交流实时累计，断线、重启与接入之前缺的分钟用公开逐笔成交补回（默认最多 30 天，见「[行情采集](#行情采集)」），
  窗口覆盖度不够时显示「积累中」。7 日 / 30 日基线 = 完整小时的平均每小时净量 × 24；速率 = 净量 ÷ 小时数。
- **集中区**：把每分钟的主动净量按该分钟收盘价归入 500 美元价格桶，取 |净量| 前三。
- **挂单墙**：现货订单簿中间价 ±3% 内按 50 美元聚合，每侧取量最大的三档。
  买墙标在桶的下沿、卖墙标在桶的上沿（墙内所有挂单都不比标注价更靠近现价）。「持续」= 上一轮订单簿（须在 2.5 个主周期以内）同一价位的量
  不少于本轮的 10%（规则 `spot.wall_stable_min_ratio`，自定基线），与上一轮它排不排得进前三无关；否则标「新」。
  订单簿快照超过 3 个主周期没更新时不出挂单墙。
  币安 REST 订单簿每侧最多 5000 档，挂单密的时候看不满 ±3%。卡片标题旁写明「本次只看到 ±x%」（字段 `wall_covered_pct`，取较近的一侧），
  更远处有没有墙并不知道；升级前留下的旧快照写「范围未知」。
- **基差**：永续标记价 ÷ 同所现货最新价 − 1（主场所币安；Bybit、OKX 各用本所的标记价与现货价）。
  24h 折线与 30 日均值 / 标准差 / z 值用币安**标记价 1 分钟 K 线**（`/fapi/v1/markPriceKlines`，可回补）与现货 1 分钟 K 线的收盘价之比，
  与当前值同为标记价口径。历史每 5 分钟取一点（规则 `basis.series_step_min`），均值、标准差、z 值与折线用同一份；
  卡片上的 24h 区间是这些点的最低与最高，不是逐分钟极值：急涨急跌时标记价慢半拍，逐分钟会出现很大的假尖峰。
  **告警档**另要求永续**最新价**算出的基差也达到同一档（取两者中较低的一档，方向相反不告警）：急涨急跌时标记价跟得慢，
  只看它会报出下一分钟就消失的「极端档」。
- **成交量分布**：币安、Bybit、OKX 永续三所的 1 分钟 K 线合成；每根的量在它 [low, high] 覆盖的价格档之间等额摊分；
  档宽日 10 / 周 25 / 月 50 美元；POC 为量最大的档，价值区从 POC 向两侧扩到累计 70%。任一场所该周期覆盖不足，该周期为 null。
- **裸 POC**：历史周期（日 30 / 周 12 / 月 6 个以内）的 POC，此后任何一根 1 分钟 K 线的 [low, high] 都没有进入该 POC 所在的价格档
  （POC 标注价是档的下沿，判定按整档 [下沿, 下沿 + 档宽)，不是只看下沿这一个价）。
- **DVOL**：超过 3 个期权周期没更新时 KPI 里的 DVOL 为 null。
- **期权**：Deribit 的 `currency=BTC`（币本位反向期权）全链。OI 以 BTC 计（合约乘数 1）；希腊值用 Black-76 由 `mark_iv` 自算，远期价取各交割日的 `underlying_price`。
  GEX(strike) = Γ × OI × S² × 0.01 ×（看涨 +1 / 看跌 −1），即「现价变动 1% 时做市商需要对冲的美元名义」，以百万美元输出；
  方向假设（做市商净多看涨、净空看跌）是自定基线，写在块的 `dealer_assumption` 里并显示在卡片上。
  页面 KPI 条的「正 / 负 Gamma 区」按净 GEX 的符号判定，Gamma Flip 只用来说明现价在它的上方还是下方。
  Max Pain = 使买方总内在价值最小的行权价；Call / Put Wall = 该交割日 OI 最大的行权价；
  预期波动区间 = S ± S × 平值 IV × √T，给的是价位；25Δ 偏度 = IV(25Δ put) − IV(25Δ call)，在交割日之间插值到 7 日。
- **痛点磁吸** = `dist_atr × decay_w × oi_share`，只对 168 小时内交割且 OI 最大的交割日计算；`decay_w = 1 − rem_h/168`。
- **梯度图**：汇集成交量分布三线、裸 POC、期权位、币安与 Coinbase 的现货挂单墙（标签写明是哪一家，两家同价位各列一条，不合并金额）；现价上方记阻力、下方记支撑（挂单墙按订单簿的买 / 卖侧定：买墙恒为支撑、卖墙恒为阻力）。优先级是自定基线。
- **稳定币总市值**：DefiLlama `stablecoincharts/all` 最新一个日度点各锚定币种之和（十亿美元），7 日变化对比 7 天前的日度点。
- **自定基线**（费率水位与状态表、基差告警、桶宽、价值区占比、裸 POC 回看、梯度图优先级、Gamma Flip 网格、各类覆盖度门槛）
  全部在 `services/market/src/market/rules/v1.json`，块里带 `rule_version`，页面小字注明。数值是我们自己定的默认值，**需要你确认**。

### P1 集成联调记录（2026-12-19，本机，非 Docker）

- 全仓 `pytest` 1855 通过 / 1 跳过（沙箱内不能绑端口的既有用例），覆盖率 99.01%；`ruff check`、`ruff format --check`、`mypy --strict` 通过；
  前端 `eslint`、`tsc`、`vitest`（437 项，行覆盖率 98.99%）、`vite build` 通过；`make test-ops`、`make lint-ops` 通过。
- 真实起中继（只监听回环，托管 `web/dist`）→ 管理 CLI 发码 → 登录。
- **回补**：`python -m market backfill --days 3` 用时 22 秒（5 个序列、21,600 根）；随后全量 35 天用时 **236 秒**，
  新拉 235,745 根（库里共 252,035 根 = 5 个序列 × 约 50,400），共 853 个请求（币安永续 66、币安现货 66、Bybit 66、OKX 491、Coinbase 164），
  0 失败、0 告警，没有触发任何限流；行情库 34 MB。再次执行只做条数检查，几秒内结束。
- **常驻**：`python -m market run` 跑了 10 分 30 秒：11 轮全部成功（每轮 0.8–1.7 秒），六个块 48 次发布全部一次成功
  （market / derivatives / structure / ladder 各 11 次，options 3 次，macro 1 次）；实时价推送 623 次，中继每分钟收到 59–60 条，SSE 实测 8 秒 9 条 `event: price`；
  三条成交流各落库 11 个分钟桶（10 个完整，首个不完整属预期），共 45,460 笔成交；12 个数据源健康全部正常；
  日志里唯一的告警是保留期默认值低于下限（已把默认值改为 220 天）。SIGTERM 后 5 秒内退出，退出码 0，成交流落库后才关闭。
- **人工对照**（同一分钟内直接读交易所公开接口）：

  | 项目                            | 本系统                            | 直接读数                                        | 说明                                                                                                         |
  | ------------------------------- | --------------------------------- | ----------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
  | 现价（实时价通道）              | 46,922.3                          | 币安 U 本位最新价 46,922.30                     | 同一秒，一致                                                                                                 |
  | 24h 涨跌                        | +4.49%                            | 币安 24hr ticker +4.44%                         | 滚动窗口起点差几十秒                                                                                         |
  | MA55（日线）                    | 62,616.36                         | 自算 62,616.36                                  | 一致                                                                                                         |
  | ATR 1h / 4h                     | 533.4 / 1,128.6                   | 自算 531.9 / 1,127.0                            | 差 0.3%（Wilder 平滑起点不同）                                                                               |
  | 费率 8h：币安                   | 0.007358%                         | `lastFundingRate` 0.00007358                    | 一致                                                                                                         |
  | 费率 8h：Bybit                  | 0.0100%                           | `fundingRate` 0.0001，8h                        | 一致                                                                                                         |
  | 费率 8h：OKX                    | 0.004288%                         | `fundingRate` 0.00004368                        | 预测值逐秒变化，相隔约 30 秒                                                                                 |
  | 费率 8h：Hyperliquid            | 0.0100%                           | `funding` 0.0000125 / 小时 ×8                   | 一致                                                                                                         |
  | OI：币安 U 本位                 | 115,116.9 BTC / $5.41B            | 115,114.2 BTC                                   | 相隔约 30 秒                                                                                                 |
  | OI：Bybit                       | 67,071.3 BTC / $3.152B            | 67,085.4 BTC / $3.152B                          | 同上                                                                                                         |
  | OI：OKX                         | 31,604.2 BTC / $1.485B            | `oiCcy` 31,613.2 / `oiUsd` $1.485B              | 同上                                                                                                         |
  | OI：币安币本位                  | 15,585.5 BTC / $731.7M            | 7,316,947 张 × $100 = $731.7M                   | 一致                                                                                                         |
  | OI：Hyperliquid                 | 47,389.5 BTC                      | 47,391.2 BTC                                    | 相隔约 30 秒                                                                                                 |
  | 基差：币安                      | −0.0438%                          | 标记价 46,977.7 ÷ 现货 46,998.88 − 1 = −0.0451% | 相隔约 30 秒                                                                                                 |
  | Coinbase 溢价                   | −$43.3                            | 46,894.61 − 46,940.03 = −$45.4                  | 相隔数秒                                                                                                     |
  | 币安现货 24h 成交量             | 买 + 卖 = 28,186 BTC              | 24hr ticker 28,196 BTC                          | 一致（窗口边界差一分钟）                                                                                     |
  | DVOL                            | 67.38                             | Deribit `btcdvol_usdc` 67.42                    | 相隔约 1 分钟                                                                                                |
  | Max Pain / Call Wall / Put Wall | 12 个交割日                       | 用 Deribit 汇总接口独立重算                     | 12 个交割日全部逐项相同（最近的 12-19：45,500 / 48,000 / 41,000；OI 最大的 12-25：62,000 / 80,000 / 40,000） |
  | 期权 OI 合计 / P/C              | 各交割日相加 486,314 BTC / 0.7957 | 486,313.9 BTC / 0.7957                          | 一致                                                                                                         |
  | 全链 GEX                        | −$5.70M / 1%                      | 独立 Black-76 重算 −$5.46M                      | 现价与时刻相差约 1 分钟；逐行权价的前六大值相差不到 1%                                                       |
  | 稳定币总市值                    | $281.12B，7 日 −0.54%             | DefiLlama 最新日度点 $281.12B，−0.54%           | 一致                                                                                                         |

  没有发现超出合理范围的偏差。

  > 表中 Bybit 与 Hyperliquid 两行 OI，以及下面终端页的 OI 合计 `$13.00B`，是 2026-12-23 改成单边口径**之前**的读数（多空两侧之和），
  > 按现在的口径这两行都是一半，合计相应变小；见「持仓量统一成单边口径」一节。

- 用本机 Chrome 打开真实数据下的 `/terminal`：各卡数值与块一致、单位显示正确（如 OI `$13.00B`、GEX `−$5.7M`）。
  联调中改了一处显示：有成交流的场所在 OI 归因历史不足时原来也标「无成交流」，现在标「积累中」。
- Playwright 端到端 10 条全部通过（P0 的 7 条 + 终端页 3 条，见 `web/e2e/terminal.spec.ts`）：登录进终端页看到 KPI 与四卡数据、
  实时价随推送变化、停推后出现「价格延迟」、梯度图条目与类别开关、推过期块后卡片标「数据延迟 / 数据过期」并在恢复后消失。

### P1 未核实项

下面这些**没有被实际验证**。各模块更细的清单见
`services/market/src/market/collectors/cex/README_rest.md`、`services/market/src/market/collectors/alt/README.md`、`services/relay/README.md`、`web/README.md`。

运行时长相关（联调只连续跑了约 10 分钟）：

- **需要历史才出现的字段没有在真实数据下看到过**：费率 / OI 的 Δ1h / Δ4h / Δ24h、费率状态、OI 24h 归因与结论、
  Coinbase 的现货净量与基线、Bybit / OKX 的 CVD 归因。它们只有合成数据的单元测试；真实环境要连续运行 1–24 小时后再人工看一遍。
- 真实环境下的 WS 断线重连、订阅被拒、OKX 升级通知、币安 24 小时强制断开、实时价的 REST 兜底，都只用假传输回放验证过。
- 行情库攒到几个月后的体积、每轮计算耗时与内存（结构块每轮从原始 1 分钟 K 线重算；35 天数据量下整轮 0.8–1.7 秒；默认回补改为 98 天后没有重测）。
- 限流、主机封禁、采集超出时间预算，没有对真实交易所触发过。

交易所接口（官方文档没写明、按实测判断的）：

- 币安 `openInterest` 的单位（U 本位按币数量、币本位按张数）、币本位 `contractSize` 的含义（按每张 100 美元）；
  `lastFundingRate` 是已结算值还是预测值；`/fapi/v2/ticker/price` 与 `aggTrade` 的文档页没能读到，字段靠实测。
- Bybit ticker 持仓量字段的单位（单边 / 双边的定义有官方文档）与成交 `v` 字段单位（靠与 K 线对账确认）；OKX `history-candles` 同时带 `after` 与 `before` 的用法；
  OKX `tradeId` 的连续性（官方没有承诺，不连续时会被判成缺口，偏保守）。
- Hyperliquid `openInterest` 的单位（按币数量）与口径（按多空两侧之和，入库前已换算成单边），币安与 OKX 持仓量的口径（按单边）；Deribit 未鉴权请求与 DefiLlama 免费接口的具体限流数值。
- **Deribit 期权 `open_interest` 可能有约 8 小时延迟**（该说明出自 ticker 接口的文档，汇总接口没单独写）。若属实，
  期权 OI、Max Pain、期权墙、GEX、P/C 都基于几小时前的持仓。
- `market.config.DEFAULT_VENUE_LIMITS` 里各场所的限流默认值是保守的自定数字（都低于查到的官方上限），没有压测。
- 经 SOCKS 代理的 HTTP 与 WS 连接没有测过（联调走的是 HTTP 代理）。

运维：

- 容器里的启动、只读根文件系统、停止与探活、实时价经 Caddy 不被缓冲，已在 2026-12-24 实测，见「[部署验证记录](#部署验证记录2026-12-24本机-docker-desktop)」。
  手动回补（先 `dc stop market` 再 `dc run`）没有在容器里跑过。
- `ops/tests/test_compose.sh` 只在 Docker Compose v5.7.0 上跑过；shellcheck 本机未安装。

前端：

- P1 时只在 Chromium 内核里看过，P6 起另有 Firefox 与 WebKit 的端到端；`MOCK_PRICE` / `MOCK_SCENARIO` 的各种组合只有单元测试。
- 条目很多或价格跨度很大时梯度图的长度、行权价很多时 GEX 图的可读性没有压测
  （真实数据下 54 条梯度条目、107 个行权价、12 个交割日，显示正常）。

### P1 已知限制

- **历史只能实时累计的字段要等**：费率的变化量至少要运行 1 / 4 / 24 小时；费率状态要用到 4 小时前的价格，那一刻没有快照（停过机）时
  改用本所 1 分钟 K 线，Hyperliquid 没有 K 线，仍要等约 4 小时；OI 变化量在币安 U 本位、Bybit、OKX
  首次回补后就有，币安币本位、Hyperliquid 与五所合计仍要等同样的时长；OI 归因在币安 U 本位与 OKX 回补后就有，币本位与 Bybit 约 20 小时；
  Coinbase 现货净量随后台回补逐步出现；周 / 月成交量分布与裸 POC 受回补深度限制——默认回补 98 天
  （12 个完整周、至少两个完整自然月），更早的月线裸 POC 要靠继续运行积累。停机期间 Bybit / OKX 的逐分钟买卖量补不回来（OKX 有官方小时值可用）。
- **停机超过一天**：采集循环每轮最多续补 1440 分钟，更早的缺口在下次启动的回补里补上；期间依赖完整窗口的字段为 null。
- **成交流断线**：涉及的分钟标为不完整，不计入买卖量；断线前 2 秒内刚结束的那一分钟也算，因为最后几笔可能还没推到。
  一小时里缺的分钟超过 5 个，Bybit 就丢掉这一个小时的 OI 归因，OKX 改用官方小时值。
  启动时与之后每小时，还会拿 1 分钟 K 线核对一遍：标着完整、成交量却比 K 线少超过 1%（且超过 0.01 BTC）的分钟，
  改标为不完整（日志 `short_buckets_found`）；Coinbase 的随后由逐笔回补补齐。
- **币安现货订单簿**（REST）每侧最多 5000 档，挂单密的时候覆盖不到完整的 ±3%；卡片上写明这次实际看到的范围。
- **基差**：标记价 K 线只接了币安（主场所），Bybit / OKX 行只有当前值。
- **OI 合计**：某个场所不可用时，合计是其余场所之和并点名缺了哪几家；看合计的绝对值前先看有没有缺。
- **成交量分布的 POC / 价值区标注价是档的下沿**，与真实的档中心最多差半个档宽（日 5 / 周 12.5 / 月 25 美元）。
- **发布预算**：一轮的发布阶段最晚到「本轮开始 + 主周期 × 0.95」，没发完的块被取消并记 `publish_over_budget`，下一轮重发最新内容。
- **周期性回补**：有永久缺口的分片（交易所本身没有数据）24 小时内只重拉一次，服务重启后会再试一次；数量见 `backfill_done` 日志的 `incomplete` / `deferred`。
- **最新快照过期即为 null**：费率 / OI 的最新快照距当前超过容差时整行为 null，不拿旧值冒充。
- **梯度图**没有在服务端合并相邻条目，同一价位可能有多条，由前端分桶。
- **实时价**不落盘：中继重启后到下一次推送之前 `/api/price` 返回 503，页面显示快照价 / 价格延迟。
  发布端与中继的时钟相差超过 60 秒时，价格会被拒收（签名时间窗同样会失败）。币安价格流内部与运行时各有一层 REST 兜底，重复但无害。
- **顶部全局告警条**只汇总当前页面用到的块：妖币页看 `squeeze` 与 `core`，终端页看终端各块的延迟 / 过期与行情、链上两侧的数据源。
  终端各块的延迟 / 过期也标在各自卡片上；数据源断开久了，还会标到用它的卡片上。
  停在妖币页时前端不请求终端页的块（打开哨兵提醒后例外：会另外同步 `sentinels` 与 `chain_sentinels`；打开妖币提醒后，终端页也会另外同步 `squeeze`），进了终端页才开始（P2 起有端到端用例守着）。
  已经打开的页面不会把这两张卡的时间往回拨（生产环境里生成时刻不会倒退）。
- ETF 流量仍是「未接入」。

## P2：结构引擎与哨兵

接口约定见 [docs/05-P2-实现规格.md](docs/05-P2-实现规格.md)。P2 在 P1 之上增加，全部跑在行情服务 `market` 的同一个进程里：

- **结构引擎**：4H / 1H 动态箱体、破位确认位与两级目标位、波段 6 阶段与助推因子、小 / 中 / 大三级已确认拐点、
  CVD 背离、套单识别。计算只用已收盘的 K 线，由库里的 1 分钟 K 线聚合而来。
- **哨兵**：15 条规则盯着上面这些结果与 P1 的行情 / 衍生品 / 期权数据，条件成立时生成一条事件
  （标题 + 要点行 + 一句当前 4H 箱体 / 破位状态的上下文），经去重、冷却、限量后落库并发布到页面的哨兵流。
  另有 4 条宏观规则（重要数据公布前 30 分钟提醒、公布满 15 分钟后总结行情反应，以及 P6 加的链上实现亏损与稳定币净增减），
  规则文件与版本独立，见下面的规则表。
- **推送**：事件同时推到 Telegram、飞书群、企业微信群（配了哪个推哪个，都不配就只在页面上看）。
- **历史回放**：拿库里的历史数据把结构引擎与哨兵从头跑一遍，用来检验规则与阈值，不发布也不推送。P6 起基差、强平与期权痛点也能回放。
- **强平流采集**：币安与 Bybit 的公开强平流，按 1 分钟聚合多空强平额，供「强平放量」规则使用。
- **前端**：终端页新增箱体卡、波段状态灯、三级拐点卡、哨兵流；梯度图接入「已发生」一侧。

| 块          | 契约版本        | 更新间隔                  | 内容                                                                |
| ----------- | --------------- | ------------------------- | ------------------------------------------------------------------- |
| `range`     | `range-1.1`     | 60 秒                     | 4H / 1H 箱体、破位与目标位、波段阶段与助推因子                      |
| `pivots`    | `pivots-1.2`    | 900 秒                    | 三级已确认拐点（P6 起带确认那一刻的盘面）与各级当前未确认的极值     |
| `sentinels` | `sentinels-1.1` | 60 秒，有新事件时立即发布 | 最近 40 条事件、近 24 小时重要事件（最多 60 条）与每类 24 小时计数  |
| `ladder`    | `ladder-1.2`    | 60 秒                     | 在 1.0 之上加箱体价位、「已发生」侧（背离与套单、拐点、破位）与规则版本 |

箱体识别、波段阶段、背离、套单与全部哨兵阈值都是**自定基线**（我们自己定的默认值，不是行业标准）：
全部写在规则文件里、带 `rule_version`、页面小字注明口径，并且可以用历史回放检验。
只有破位确认位 / TP1 / TP2 相对箱宽的三个系数（0.25 / 0.75 / 1.15）是已验证的固定值。

### 新命令

P0 / P1 的步骤照旧；结构引擎与哨兵随 `make market-run` 一起运行，不需要额外起进程。P2 新增两个命令：

| 命令                                                        | 作用                                                                       |
| ----------------------------------------------------------- | -------------------------------------------------------------------------- |
| `make history-replay HISTORY_FROM=<日期> HISTORY_TO=<日期>` | 历史回放（`python -m market history-replay`），可选参数见[历史回放](#历史回放) |
| `make notify-test CHANNEL=<telegram\|feishu\|wecom>`        | 向已配置的渠道发一条测试消息（`python -m market notify-test`，会访问外网） |

两个命令都从 `.env.dev` 读环境变量；缺参数时只打印用法，不执行任何东西。

### 规则文件与调阈值

三份规则文件都在 `services/market/src/market/rules/`，启动时读入并校验：

| 文件                | `rule_version`       | 管什么                                                                            | 换成自己的文件                |
| ------------------- | -------------------- | --------------------------------------------------------------------------------- | ----------------------------- |
| `structure_v1.json` | `structure-rules-v1` | 箱体、破位、波段、拐点、背离、套单、梯度图的 P2 条目                              | `MARKET_STRUCTURE_RULES_PATH` |
| `sentinels_v1.json` | `sentinel-rules-v2`  | 15 条哨兵规则的开关 / 严重度 / 去重 / 冷却 / 阈值，引擎限额，推送重试与按渠道过滤 | `MARKET_SENTINEL_RULES_PATH`  |
| `macro_sentinels_v1.json` | `macro-sentinel-rules-v2` | 4 条宏观规则的开关 / 严重度 / 去重 / 阈值，以及这一组自己的限额 | `MARKET_MACRO_SENTINEL_RULES_PATH` |

另有一份 P1 的规则文件 `rules/v1.json`（费率水位、基差告警档等，现在是 `market-rules-v2`），用 `MARKET_RULES_PATH` 换成自己的；哨兵的「基差极端」直接沿用其中的基差告警档。

**调阈值的步骤**（本地）：

1. 把要改的那份复制到别处（例如 `data/rules/structure_mine.json`），改数值，并把文件里的 `rule_version` 换成自己的名字
   （例如 `structure-rules-v1-mine`）。版本号会随块与事件一起下发、显示在页面的口径小字里，是分辨「这是哪套规则算出来的」的唯一依据，
   改了数值不改版本号等于给自己埋雷。只有四处结构口径开关例外：打开后版本号会自动加后缀，见「[结构口径开关与对照](#结构口径开关与对照)」。
2. 在 `.env.dev` 里加一行 `MARKET_STRUCTURE_RULES_PATH=data/rules/structure_mine.json`
   （哨兵规则对应 `MARKET_SENTINEL_RULES_PATH`，宏观事件规则对应 `MARKET_MACRO_SENTINEL_RULES_PATH`）。路径相对仓库根。
3. 先回放再上线：`make history-replay HISTORY_FROM=… HISTORY_TO=…`，看事件数量与分布是否符合预期。
4. 满意后重启 `make market-run`。

规则文件写错（缺键、类型不对、约束不满足）时服务拒绝启动，并在日志里指出是哪一项。下面这些约束是硬性的：

- `breakout.confirm_w` / `tp1_w` / `tp2_w` 只能是 0.25 / 0.75 / 1.15，`range.tol_w` 必须等于 `confirm_w`。
- 箱体只支持 `4h` 与 `1h` 两个周期；拐点三级固定跑在 4H / 1D / 1W 上（可调的只有确认倍数）。
- `min_width_atr < max_width_atr`，`vol_warm < vol_hot`，`golden_from_h < golden_to_h ≤ track_h`，
  `wave.breakout_h < wave.expansion_h ≤ breakout.track_h`，`traps.strength_mid < strength_strong`，`divergence.min_gap_bars ≤ lookback`。
- `sentinels_v1.json` 必须恰好是下表前 15 条规则（不能增删，只能用 `enabled` 关掉），每条规则的 `params` 里该有的键不能少；
  `engine.max_per_round ≤ max_per_hour`，`engine.block_events ≤ 40`。
- `macro_sentinels_v1.json` 必须恰好是 `macro_upcoming`、`macro_reaction`、`onchain_loss`、`stablecoin_shift` 四条，`rule_version` 不能与 `sentinels_v1.json` 相同；
  `macro_reaction` 的 `dedup_s` 必须长于 `max_late_min − settle_min`（换算成秒），否则同一次公布会总结两遍。
- P6 给 `price_spike`、`liq_burst` 加了新参数，给宏观规则加了两条新规则：P6 之前复制出去的规则文件要补上，否则服务拒绝启动。
  `structure_v1.json` 不用补：新加的口径开关不写就是默认值。

`structure_v1.json` 里常调的项：

| 键                                                                       | 默认值             | 含义                                                                              |
| ------------------------------------------------------------------------ | ------------------ | --------------------------------------------------------------------------------- |
| `range.timeframes.4h.min_bars` / `1h.min_bars`                           | 6 / 12             | 判定箱体所需的连续已收盘 K 线根数                                                 |
| `range.timeframes.<周期>.min_width_atr` / `max_width_atr`                | 1.0 / 3.5          | 箱宽的下限 / 上限，以 ATR14 的倍数计                                              |
| `breakout.vol_warm` / `vol_hot`                                          | 1.5 / 2.5          | 破位那根 K 线的量能（对比同周期 30 日均量）分档：低于 1.5 记缩量、高于 2.5 记放量 |
| `breakout.golden_from_h` / `golden_to_h`                                 | 8 / 24             | 破位后的「黄金窗口」起止小时                                                      |
| `breakout.track_h`                                                       | 48                 | 破位后最长跟踪多少小时                                                            |
| `wave.breakout_h` / `expansion_h`                                        | 8 / 24             | 「破位确认」「流畅延伸」两个阶段的时间边界                                        |
| `pivots.levels.small` / `mid` / `large` 的 `n_atr`                       | 2.0 / 2.0 / 1.5    | 从极值回撤多少倍 ATR14 才确认拐点                                                 |
| `divergence.lookback` / `tentative_vol` / `confirm_bars` / `confirm_vol` | 24 / 1.0 / 6 / 1.8 | 背离的回看根数、缩量门槛、确认期根数、确认所需的放量倍数                          |
| `traps.oi_pctl` / `oi_base_days` / `oi_min_samples`                      | 90 / 30 / 60       | 套单的 OI 增量分位、基线天数、最少样本数                                          |
| `traps.strength_strong` / `strength_mid` / `track_h`                     | 0.8 / 0.35 / 72    | 套单强度分档与跟踪小时数                                                          |
| `bars.min_coverage`                                                      | 0.9                | 聚合 K 线至少要有多少比例的 1 分钟条；套单在买卖量有缺口时判方向，也用这个下限    |
| `ladder.view_pct`                                                        | 15                 | 梯度图默认只显示现价上下多少百分比以内的条目                                      |

另有四处口径开关（`breakout.track_with_new_box`、`breakout.count_from_next_bar`、`range.timeframes.<周期>.max_drift_ratio`、
`divergence.min_gap_bars`），默认都保持原来的算法，见「[结构口径开关与对照](#结构口径开关与对照)」。

`sentinels_v1.json` 里每条规则都有这几个字段：

| 字段         | 含义                                                                  |
| ------------ | --------------------------------------------------------------------- |
| `enabled`    | 是否启用                                                              |
| `severity`   | 默认严重度：`info` / `warn` / `alert`（个别规则会按情形升档，见下表） |
| `dedup_s`    | 同一件事在这么多秒内只出一条事件                                      |
| `cooldown_s` | 同一条规则、同一方向两次事件之间的最小间隔，0 表示不限；反方向不受约束 |
| `notify`     | 是否推到外部渠道；`false` 的只进页面的哨兵流                          |
| `params`     | 这条规则自己的数值阈值                                                |

| 规则                   | 类别   | 默认严重度 | 触发条件                                                                     | `params` 里的阈值（默认值）                                                                  |
| ---------------------- | ------ | ---------- | ---------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `box_breakout`         | 结构   | warn       | 4H / 1H 箱体破位确认                                                         | `hot_severity_alert`（1：放量破位升为 alert）                                                |
| `breakout_failed`      | 结构   | warn       | 破位后收盘回到箱内                                                           | —                                                                                            |
| `target_hit`           | 结构   | info       | TP1 / TP2 命中                                                               | —                                                                                            |
| `wave_phase`           | 结构   | info       | 波段阶段切换                                                                 | —                                                                                            |
| `pivot_confirmed`      | 结构   | warn       | 任一级别拐点确认（大级别升一档）                                             | —（确认倍数在结构规则里）                                                                    |
| `price_spike`          | 行情   | warn       | 15 分钟涨跌幅不小于 1.5 倍的 1H ATR                                          | `window_min` 15、`atr_mult` 1.5、`base_short_days` 7、`base_long_days` 30、`min_base_days` 5、`vol_hot` 1.5、`vol_thin` 1.0 |
| `liq_burst`            | 行情   | alert      | 近 5 分钟强平额不小于 7 日同长度窗口均值的 3 倍                              | `window_min` 5、`mult` 3.0、`base_days` 7、`min_base_days` 2、`min_usd` 1000000、`base_long_days` 30、`min_base_long_days` 27、`lead_share` 0.65 |
| `basis_extreme`        | 衍生品 | warn       | 基差进入 regular / super 告警档，或由 regular 升到 super（super 升为 alert） | —（告警档在 P1 的 `rules/v1.json`）                                                          |
| `spot_cvd_extreme`     | 衍生品 | warn       | 4H 现货主动净量相对 30 日同时段的 z 值绝对值不小于 2.5                       | `window_h` 4、`abs_z` 2.5、`base_days` 30、`min_base_days` 20                                |
| `new_trap`             | 持仓   | info       | 出现新的套单                                                                 | —（识别阈值在结构规则的 `traps`）                                                            |
| `trap_state`           | 持仓   | warn       | 套单状态变化（被套 / 浮盈 / 待确认）                                         | —                                                                                            |
| `cvd_divergence`       | 持仓   | warn       | 出现 CVD 背离                                                                | —（识别阈值在结构规则的 `divergence`）                                                       |
| `divergence_confirmed` | 持仓   | warn       | 背离被确认或到期作废                                                         | —                                                                                            |
| `maxpain_shift`        | 期权   | info       | 某交割日痛点变动不小于 3% 或持仓变动不小于 15%（对比 24 小时前），刚越线时报一次 | `lookback_h` 24、`tolerance_min` 30、`mp_change_pct` 3.0、`oi_change_pct` 15.0               |
| `data_health`          | 系统   | info       | 某个数据源由正常变为异常并持续超过 5 分钟；持续异常期间不重复，恢复后再断才重报；自己中断超过 3 分钟（休眠、停机）或系统时钟往回校正过的，从恢复时重新计时 | `down_min` 5；默认 `notify=false`，不外推                                                    |
| `macro_upcoming`       | 行情   | warn       | 高重要度宏观事件公布前 30 分钟（同一分钟公布的几个事件合并成一条）；改期后按新时刻再提醒 | `lead_min` 30 |
| `macro_reaction`       | 行情   | info       | 公布满 15 分钟后总结涨跌幅、相当于几倍 ATR、成交量是平时的几倍；**不含公布的数值** | `settle_min` 15、`max_late_min` 60、`base_days` 30、`min_base_days` 5 |
| `onchain_loss`         | 行情   | info       | 比特币链上某一天的已实现亏损不低于 5 亿美元，且处在此前 90 天的前 5%；默认 `notify=false`，每个数据日至多一条 | `base_days` 90、`min_base_days` 45、`pctile` 95、`min_usd` 500000000、`max_age_days` 3 |
| `stablecoin_shift`     | 行情   | info       | 稳定币总市值 7 天净增减不小于 1.5%；默认 `notify=false`，同一方向 7 天内只出一次 | `change_days` 7、`abs_pct` 1.5、`publish_delay_h` 6、`max_age_days` 3 |

`price_spike` 与 `liq_burst` 后来加的参数不影响触发，只决定提醒里多说什么：前者写这次是放量还是缩量，后者写被强平的主要是多头还是空头
（一边占到 65% 才说「为主」），以及相对 30 日均值的倍数（最近 30 天里两所都要有 27 天的完整强平数据才会出现）。`pivot_confirmed` 会多写确认那一刻的盘面，
见「[历史回放与拐点确认时的盘面](#历史回放与拐点确认时的盘面)」。

最后四条在 `macro_sentinels_v1.json` 里，字段含义与其他规则相同，都依赖 P4 的宏观数据：关掉 P4 就没有这几类事件。`macro_*` 两条看经济日历；
议息会议、GDP 与 PCE 的日程每天取一次（`MARKET_CALENDAR_INTERVAL_S`），临时改期最多晚一天左右才反映出来，重启行情服务会马上重取。非农、CPI、PPI 默认用内置日程表，临时改期不会自动反映，要按公告改表，办法见[宏观来源说明](services/market/src/market/p4/macro/README.md)。提醒里会写明日程有没有与官方核对过。

`sentinels_v1.json` 里还有两组全局参数：

- `engine`：每轮最多 8 条、每小时最多 30 条事件（超限时保留严重度高的并记日志），事件保留 30 天，`sentinels` 块放最近 40 条、按类别统计最近 24 小时。
  每小时的名额按严重度分层：一条事件只和近一小时内**同级及更高级**的事件抢这 30 个名额，
  所以 `info` 记满一小时挤不掉 `warn` / `alert`，`warn` 记满挤不掉 `alert`（`info` 自己最容易被挤掉）。
  宏观事件规则另算（每轮 4 条、每小时 8 条，写在它自己的文件里），两组互不占用；事件保留期与推送设置共用这一份。
- `notify`：推送失败后快速重试 3 次（`retries`，指数退避，1 秒起、30 秒封顶），单次请求超时 10 秒
  （其中建立连接最多占一半），待发队列上限 200 条（`queue_max`，满了丢最旧的）；
  `redeliver_window_s`（1800）是一条事件的推送时效：连不上、被限频、对方 5xx 这类「换个时间再发就可能成功」的失败，
  在时效内不记为失败，整条渠道暂停后再发，过了时效才放弃；`pause_max_s`（600）是渠道一次暂停的上限
  （下限是 `backoff_max_s`，对方给了 `Retry-After` 就按它等，但不超过这个上限）；
  `uncertain_retries`（1）是「请求已经发出、没等到回应」时最多再发几次，见下面「推送渠道」。
  `notify.channels.<渠道>` 可以给每个渠道单独设 `min_severity`（`null` 表示用环境变量 `NOTIFY_MIN_SEVERITY`）
  与类别白名单 `cats`（`null` 表示全部类别，例如只要结构与行情两类就写 `["structure", "market"]`；
  类别代号：`structure` / `market` / `derivatives` / `positioning` / `options` / `system`）。

生产环境调阈值见下面「P2 部署与运维变更」。

### 推送渠道

三个渠道互相独立，用哪个配哪个。**令牌与 webhook 地址等同于密码**：拿到的人可以冒用你的机器人往群里发消息。
只把它们填进 `.env.dev`（本地）或 `ops/.env`（生产），这两个文件都被 `.gitignore` 忽略；**不要把令牌提交进仓库**，
不要填回 `*.example` 模板，也不要贴进聊天、截图、工单。下面的界面步骤取自各平台官方文档（2026-12 查阅），界面改版时以官方文档为准。

一条事件要同时满足三个条件才会被推到某个渠道：该规则的 `notify` 为 `true`；严重度不低于该渠道的最低严重度
（默认取 `NOTIFY_MIN_SEVERITY`，缺省 `warn`）；类别在该渠道的白名单里（默认全部）。
按默认配置，`info` 级的规则（目标位命中、波段切换、新套单、痛点变动、宏观公布后的总结）只出现在页面上；
想收到它们就把 `NOTIFY_MIN_SEVERITY` 设成 `info`，或者在哨兵规则文件里把对应规则的 `severity` 提到 `warn`。
链上亏损、稳定币增减（`macro_sentinels_v1.json`）与数据源异常（`sentinels_v1.json`）默认 `notify=false`，还要另外把 `notify` 改成 `true` 才会推。
同一条事件在每个渠道只发一次（投递结果落库，重启后不重发）；发送在后台队列里进行，不拖慢计算。

发送失败时怎么处理（都由哨兵规则文件的 `notify` 段控制）：

- **渠道暂时不通**（连不上、HTTP 429、5xx）：先快速重试 3 次；还不行就把整条渠道暂停一会儿再接着发同一条
  （至少 30 秒；对方回了 `Retry-After` 就按它等，最长 10 分钟），后面排队的事件跟着等，不逐条各撞一遍。
  事件发生后 30 分钟内一直会再试，超过 30 分钟还没发出去才记为失败——过期的行情提醒不值得再打扰人。
- **对方明确拒绝**（令牌不对、消息格式不被接受等）：不重试，直接记为失败。
- **结果未知**（请求已经发出，但读超时、连接中断或对方回 504，不知道对方收没收到）：最多再发 1 次，仍然未知就记为失败、
  不再补发——宁可漏一条，也不在群里刷出一串相同的消息。连接阶段就失败的（请求根本没发出去）不算这一类，可以放心重发。
- **重启**：服务启动时会把最近 30 分钟内落库、但某个已配置渠道还没有投递记录的事件重新排进队列
  （上次停机时还在队列里、或正等着重发的那些）；历史重建出来的事件不在此列。
- **看状态**：某个渠道连续发送失败时，行情服务的数据源健康里会出现一条 `notify.<渠道名>`（`telegram` / `feishu` / `wecom`），
  页面顶部的告警条与 `data_health` 规则都看得到；下一条发送成功后消失。每条事件的最终结果在库里的 `notify_deliveries` 表。

#### Telegram

官方文档：[Bot 功能说明（BotFather）](https://core.telegram.org/bots/features#botfather)、[Bot API](https://core.telegram.org/bots/api)。

1. 在 Telegram 里打开官方账号 `@BotFather`，发 `/newbot`，按提示给机器人起一个显示名和一个用户名。
   用户名 5–32 个字符，只能用拉丁字母、数字、下划线，必须以 `bot` 结尾，之后不能再改。
2. BotFather 会回一串令牌，形如 `<一串数字>:<一长串字母数字>`。它就是 `NOTIFY_TELEGRAM_BOT_TOKEN`。
3. 决定消息发到哪里，并先让机器人「见到」这个会话：
   - 发给自己：打开和机器人的对话，点 Start。
   - 发到群：把机器人拉进群，然后在群里发一条 `/start@<机器人用户名>`。
     机器人默认开着隐私模式，群里的普通聊天它收不到，只收得到点名给它的命令。
4. 取会话 id。Bot API 的 `getUpdates` 会返回机器人最近收到的消息，其中 `message.chat.id` 就是要填的值。
   在自己的终端里执行（令牌会出现在请求地址里，所以用 `read -s` 输入，别把这条命令和它的输出贴给别人）：

   ```bash
   read -rs TG_TOKEN        # 粘贴令牌后回车，屏幕上不会显示
   curl -s "https://api.telegram.org/bot${TG_TOKEN}/getUpdates"
   unset TG_TOKEN
   ```

   在返回的 JSON 里找到 `"chat":{"id":…}`，把 `id` 原样填进 `NOTIFY_TELEGRAM_CHAT_ID`（群的 id 一般是负数，负号也要带上）。
   `result` 是空数组时，回到上一步再发一条消息后重查：更新最多保留 24 小时，而且机器人如果另外设置过 webhook，`getUpdates` 不可用。

5. 两个变量必须**同时填写或同时留空**，只填一个行情服务会拒绝启动。

注意：普通群升级成超级群后会话 id 会变，届时要重新取一次；Telegram 对机器人限频（同一会话每秒约 1 条、同一个群每分钟 20 条），
超出会被暂时拒绝，推送会按上面的重试参数补发。令牌泄露后到 `@BotFather` 用 `/token` 重新生成。
机器所在网络连不上 `api.telegram.org` 时这个渠道发不出去。

#### 飞书

官方文档：[自定义机器人使用指南](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)。

1. 打开要接收消息的群，点右上角「更多」（⋯）→「设置」→「群机器人」→「添加机器人」，选「自定义机器人」，
   填头像、名称、描述后点「添加」。不需要企业管理员审核；一个自定义机器人只能在添加它的那个群里用。
2. 复制页面上的 webhook 地址（形如 `https://open.feishu.cn/open-apis/bot/v2/hook/<一串标识>`），填进 `NOTIFY_FEISHU_WEBHOOK`，再点「完成」。
3. 安全设置里三选一或组合（建议至少开一项）：
   - **签名校验**（推荐）：开启后把页面显示的密钥填进 `NOTIFY_FEISHU_SECRET`。签名带时间戳，与飞书服务器相差超过 1 小时会被拒，机器时钟要准。
   - **IP 白名单**：填部署机器的出口公网 IP（最多 10 个地址或网段）。
   - **自定义关键词**：不建议用。事件的标题与要点行随规则变化，不保证含有你设的关键词，缺了会被整条拒收。
4. 没开签名校验就让 `NOTIFY_FEISHU_SECRET` 留空；填了密钥却没填 webhook，行情服务会拒绝启动。

飞书的限制：每个机器人每分钟 100 次、每秒 5 次，请求体不超过 20 KB；官方建议避开整点与半点（高峰期可能被限流，错误码 11232）。
常见错误码：19021 签名不对或时间戳超出 1 小时，19022 来源 IP 不在白名单，19024 没有命中关键词，9499 请求体格式有误。
要停用或地址泄露时：群「设置」→「群机器人」里删掉这个机器人，再重新添加一个、换用新地址。

#### 企业微信

官方文档：[消息推送配置说明](https://developer.work.weixin.qq.com/document/path/91770)、[帮助中心：消息推送（原群机器人）](https://open.work.weixin.qq.com/help2/pc/14931)。
新版企业微信把「群机器人」改叫「消息推送」，是同一个东西。

1. 电脑端：打开**内部群**→ 右上角「…」→「消息推送」→「添加」，新建一个。手机端：群聊右上角三个点 →「消息推送」→「添加」。
   只支持内部群，外部群暂不支持；看不到入口时，可能是管理员没把你加进「可创建消息推送的成员」（管理后台 → 应用管理 → 消息推送），
   或者群开了「仅群主管理」。
2. 在创建完成页或该「消息推送」的详情页复制 Webhook 地址（只有创建人看得到），
   形如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<一串标识>`，整条填进 `NOTIFY_WECOM_WEBHOOK`（连同 `?key=` 后面的部分）。

企业微信的限制：每个机器人每分钟最多 20 条；文本消息不超过 2048 字节、markdown 不超过 4096 字节。
这个地址本身就是全部凭证，泄露后把该「消息推送」从群里移除，重新添加一个、换用新地址。

#### 填写与自检

本地：把值填进仓库根的 `.env.dev`。P1 时期生成的 `.env.dev` 里没有这几行，把 `ops/dev.env.example`「哨兵推送」一节抄进去再填。然后：

```bash
make notify-test CHANNEL=telegram     # 或 feishu / wecom
```

生产：填进 `ops/.env`，重建容器后在容器里自检：

```bash
dc up -d
dc exec market python -m market notify-test --channel telegram
```

对应的会话或群里应该收到一条说明自己是自检消息的通知；没收到就看命令输出的日志（每行一个 JSON 对象）。
没配置的渠道不能自检。配置规则：webhook 必须是 `https://` 开头的完整地址；`NOTIFY_MIN_SEVERITY` 只能是 `info` / `warn` / `alert`；
值仍是 `CHANGE_ME…` 占位符会被拒绝。**任何一项不合规，行情服务整体拒绝启动**（日志指出变量名，不回显取值）——
生产环境改完 `ops/.env` 后用 `dc ps` 确认 `market` 没有在反复重启。
排查时不要把 `docker compose config` 的输出贴给别人：里面是展开后的全部变量，包括令牌。

### 历史回放

```bash
make market-backfill          # 库里没有那段历史时先回补（会访问外网）；已有就跳过这一步
make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01
make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01 HISTORY_OUT=data/replay.jsonl
make history-replay HISTORY_FROM=2026-12-24 HISTORY_TO=2026-12-25 HISTORY_STEP_MIN=5   # 看强平放量时用 5 分钟一步
```

等价于 `python -m market history-replay --from <时刻> --to <时刻> [--out <jsonl>] [--step-min <分钟>]`。
时刻写成 `YYYY-MM-DD` 或 `YYYY-MM-DDTHH:MM`，按 UTC 解释。

- **做什么**：用行情库（`MARKET_DB_URL`，本地默认 `data/market.db`）里的历史 K 线，以及库里有的持仓量、基差、强平与期权持仓，
  按时间一步步往前走，每一步调用的计算器与哨兵引擎和线上是同一份代码；时钟是注入的，任何一步都读不到那一刻之后的数据。
- **步长**：默认 15 分钟一步。`liq_burst` 只看每一步之前的 5 分钟，默认步长会漏掉两步之间的放量，要连续看就设 `HISTORY_STEP_MIN=5`
  （只能取能整除 60、且不大于 15 的分钟数）。步长越小越慢。
- **不做什么**：不发布到中继、不推送到任何渠道，所以不需要先起中继，也不会打扰群里的人。
- **输出**：哨兵事件流，以及箱体 / 波段 / 拐点的状态变化；给了 `HISTORY_OUT`（即 `--out`）就写成 JSON Lines 文件（每行一个 JSON 对象）。
  最后一行是汇总，写明哪些规则没能参与。**看到某条规则 0 次触发，先看这几栏**：
  - `skipped_rules`：整段都缺数据。数据源健康、经济日历、日度宏观没有历史，所以 `data_health`、`macro_upcoming`、`macro_reaction`、
    `onchain_loss`、`stablecoin_shift` 五条总在这里；
  - `partly_skipped_rules`：只在一部分步缺数据，缺的是哪几段写在 `skipped_ranges`；
  - `starved_rules`：有这类数据，但历史太短、不可能触发，并写明差多少。例如套单要 60 根 4H 的持仓量样本，强平至少要 2 天的完整分钟。
- **范围**：回放区间必须落在库里有数据的范围内，默认回补 98 天。
- **拿来调阈值**：改规则文件（见上）→ 回放同一段区间 → 对比事件的数量与类别分布 → 满意后再让常驻服务用新规则。
  规格要求两条性质由自动化测试保证：同一段数据回放两次，结果逐字节相同；把数据截到某个时刻再回放，
  得到的事件是全量回放里那个时刻之前事件的前缀（没有未来函数）。
- **对生产库回放**：不要在线上容器里跑（会和常驻服务抢 CPU）。把备份出来的 `market.db` 拷到本机，复制一份 `.env.dev`
  并把其中的 `MARKET_DB_URL` 指向它，再执行 `make history-replay ENV_FILE=<那份文件> HISTORY_FROM=… HISTORY_TO=…`。
- **也读 P1 的规则文件**：基差告警档在里面，用 `MARKET_RULES_PATH` 换过的，回放同样照它算。
- **会升级旧库**：回放本身不写库，但库的表结构版本落后时会先升级它（包括把持仓量历史折成单边），升级后旧版程序就打不开它了。
  旧版服务还开着这个库时回放会拒绝执行；不想动原库就对副本回放。见「[持仓量统一成单边口径](#持仓量统一成单边口径2026-12-23)」。

### P2 部署与运维变更

升级方式见「[更新版本](#更新版本)」。**`ops/.env` 不需要新增任何必填项**——
六个 `NOTIFY_*` 变量在 compose 里都有空的缺省值，一行都不加也能启动（等于不启用推送）。

- **中继与行情服务要一起升级**（那里的命令就是一起）：`ladder-1.1` 的「向后兼容」只在块内容与前端解析这一层成立，
  中继按 `schema_version` 整块校验。只升了行情服务、中继还是旧版时，中继会拒收 1.1 的梯度图（HTTP 422，其余块不受影响）；
  反过来，升级后的中继与前端也不再接受旧的 `ladder-1.0`——中继重启时磁盘上旧的 `ladder.json` 被丢弃，
  梯度图要等行情服务下一次发布（约一分钟）才重新出现。
- **计算状态会自动重建一次**：评审修复改了拐点换腿等计算口径，落库的计算状态带了新的修订号；
  升级后第一次启动会丢弃旧状态、用全部历史从零重建（本机 20 秒到 3 分钟，重建出的历史事件只落库不推送），不需要手工清表。

- **compose**：`market` 服务的 `environment` 新增六个 `NOTIFY_*` 变量，只传给 `market` 一个容器。它本来就在 `egress` 网络上，推送经这张网出站；
  没有新增服务、端口与数据卷。
- **启用推送**：按上一节把值填进 `ops/.env`，`dc up -d` 重建 `market`，再 `dc exec market python -m market notify-test --channel <渠道名>`。
- **生产环境调阈值**：把规则文件复制到 `ops/rules/` 再改，在 `ops/.env` 里写一行路径，不用改代码也不用重建镜像。
  步骤见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」。
- **备份**：P2 的新表（强平分钟桶、哨兵事件、投递记录、计算状态等）都在行情库 `market.db` 里，现有的 `ops/backup.sh` 已经覆盖，不用改。
- **日志**：推送与哨兵的日志和行情服务在一起：`dc logs -f --tail 200 market`。

### P2 新环境变量

规格第 8 节，全部可选：

| 变量                        | 说明                                                                                       |
| --------------------------- | ------------------------------------------------------------------------------------------ |
| `NOTIFY_TELEGRAM_BOT_TOKEN` | Telegram 机器人令牌（密钥）。与下一项必须同时填写或同时留空                                |
| `NOTIFY_TELEGRAM_CHAT_ID`   | 接收消息的 Telegram 会话 id                                                                |
| `NOTIFY_FEISHU_WEBHOOK`     | 飞书群自定义机器人的 webhook 地址（密钥），必须 `https://` 开头                            |
| `NOTIFY_FEISHU_SECRET`      | 飞书机器人的签名密钥（密钥）；只在开了「签名校验」时填，且要求同时配置了 webhook           |
| `NOTIFY_WECOM_WEBHOOK`      | 企业微信「消息推送」的 webhook 地址（密钥），必须 `https://` 开头                          |
| `NOTIFY_MIN_SEVERITY`       | 推送的默认最低严重度：`info` / `warn` / `alert`，缺省 `warn`；可在哨兵规则文件里按渠道覆盖 |

规格之外新增的可选项（都有默认值）：`MARKET_STRUCTURE_RULES_PATH`、`MARKET_SENTINEL_RULES_PATH`、
`MARKET_MACRO_SENTINEL_RULES_PATH`（三份规则文件的路径，缺省用包内文件；compose 会传）、`MARKET_PIVOTS_INTERVAL_S`
（`pivots` 块的发布间隔，默认 900 秒；部署时写进 `ops/.env.market`）。

只有 Makefile 用的变量：`HISTORY_FROM` / `HISTORY_TO` / `HISTORY_OUT` / `HISTORY_STEP_MIN`（历史回放的起止时刻、输出路径与步长）、
`CHANNEL`（要自检的渠道）。
它们是 `make` 的参数，不是服务读的环境变量，不要写进 `.env.dev`。

### 规则口径说明

除了破位确认位 / TP1 / TP2 的三个系数（0.25 / 0.75 / 1.15，已验证，加载规则时强制校验），下面的数字全是自定基线，
都在 `structure_v1.json` / `sentinels_v1.json` 里，改了要同步改 `rule_version`。

- **只看已收盘的 K 线**：所有周期按 UTC 对齐，由币安永续的 1 分钟 K 线聚合；当前还没走完的那一根不参与任何判断。
- **箱体**：4H 连续 6 根、1H 连续 12 根的最高与最低构成上下沿；箱宽在 1.0–3.5 倍同周期 ATR14（Wilder）之间才成立。
  成立之后只看**收盘价**：收盘还在「上下沿各外扩 0.25 倍箱宽」以内就算箱体延续，影线刺穿不外扩边沿、也不算破位。
  成箱窗口不能压着上一个箱体或它破位的那一根（新箱体最早从破位后的下一根算起）。
  成箱条件实际只约束宽度，一段单边走势也可能成箱；要挡掉它，可以打开口径开关 `max_drift_ratio`（默认关）。
- **破位与目标位**：收盘越过确认位（边沿外 0.25 倍箱宽）记一次破位；TP1 / TP2 在边沿外 0.75 / 1.15 倍箱宽。
  量能 = 破位那一根的成交量 ÷ 之前 30 天同周期均量：≥ 2.5 倍记明显放量，≥ 1.5 倍记温和放量，其余记缩量；
  基线不足（4H 少于 90 根、1H 少于 360 根）时不分档。破位后跟踪 48 小时，期间收盘回到箱内记为破位失败；
  **同周期的新箱体一成立，这次破位的跟踪就结束**（结束那一根上的失败 / 到达目标照常出事件，之后不再跟踪；开关 `track_with_new_box` 可改）。
  目标位命中看影线，破位那一根自己的影线也算：收盘确认破位时价格可能已经碰过 TP1，
  这种情况事件标题写「破位那根 K 线内已触及」，明细里的「触及时点」同样注明（开关 `count_from_next_bar` 可改成从下一根数起）。
  判了破位失败之后，跟踪期内仍会看有没有到目标位；失败之后才到的，提醒里写明「此前已判破位失败，价格是失败之后才到的」，
  梯度图的状态写「已失败（失败后才到达）」。
- **波段阶段**只跟 4H 箱体：形成中 → 成熟（箱龄超过历史中位数）→ 破位确认（破位后前 8 小时）→ 流畅延伸（8–24 小时未失败）
  → 目标达成 / 窗口结束（到 TP1，或破位满 24 小时仍未到）/ 破位失败（收盘回到箱内）。没有 4H 箱体时是「等待新箱体」。
- **三级拐点**：小 / 中 / 大分别用 4H / 日线 / 周线，从极值起某一根的**收盘**回撤达到 2.0 / 2.0 / 1.5 倍该周期 ATR14 时确认，
  确认时刻是那一根的收盘时刻；提醒里写的「极值所在的 K 线始于多久前」是那根 K 线的开盘时刻，不是极值出现的准确时刻。
  还没确认的极值只在卡片上显示，不产生事件、不进梯度图。
  确认一个拐点后，下一段的候选极值只在**它之后**的 K 线里找（含影线，一直找到触发确认的那一根）；
  确认与极值落在同一根 K 线时，K 线内高低的先后无从得知，下一段从这一根的收盘价起算。
  已确认的拐点另有一行「确认时」的盘面，口径见「[历史回放与拐点确认时的盘面](#历史回放与拐点确认时的盘面)」。
- **CVD 背离**在 1H 上识别（回看 24 根）；出现后 6 根内等放量确认：确认的记 warn，到期没确认的记 info。
  两个极值默认可以紧挨着，开关 `min_gap_bars` 可以要求至少隔几根。
- **套单**按场所分别识别（币安 / Bybit / OKX，单边口径）：某根 4H 内的 OI 增量不低于该所自己近 30 天 4H 增量的 P90 才算，
  至少有 60 个 4H 样本（约 10 天连续的 OI 快照）才开始识别。
  多空看那一根的永续主动净买。Bybit / OKX 缺了几分钟买卖量时，只有缺口改变不了方向才判：有买卖量的分钟不少于九成，
  且已知净买的绝对值大于缺口那几分钟的总成交量。这样判出来的，明细里写明「买卖量覆盖率」；其余照旧跳过。
- **哨兵的三条行情规则**：`price_spike` 看最近一根已收盘的 15 分钟 K 线，首开到尾收的涨跌 ≥ 1.5 倍 1H ATR14
  （ATR 只用这根 15 分钟 K 线开盘之前已收盘的 1H K 线）；`spot_cvd_extreme` 看 4 小时现货净买卖量相对近 30 日同一时段的 z 值
  （绝对值 ≥ 2.5，基线至少 20 天）；`liq_burst` 看 5 分钟强平额 ≥ 近 7 日同时段均值的 3 倍且不少于 100 万美元。
- **事件时刻**是「发现它的那一轮」的时刻，不是触发它的 K 线的收盘时刻：线上每 60 秒一轮，回放默认每 15 分钟一步。
  事件 id 由去重键与事件时刻算出，所以同一件事在回放里与线上库里的 id 不同，对账要用去重键（`dedup_key`）。
- **限量**：同一去重键在 `dedup_s` 内只出一次；`cooldown_s` 按「规则 + 方向」计（急涨之后 15 分钟内的急跌照样报）；
  每轮最多 8 条、每小时最多 30 条（宏观事件规则另算：4 条与 8 条），多出来的按严重度取舍，其中每小时的名额按严重度分层
  （低级别的事件占满名额不会挤掉高级别的）。被上限挤掉的事件不会补报，只留一条 `sentinel_event_capped` 日志。
- **持续成立的条件只在刚成立时报一次**：`maxpain_shift`（对比 24 小时前，一次变动会连续成立约一天）与 `data_health`
  （数据源长期不通）都是「上一轮还不满足、这一轮满足」才出事件；服务刚启动的第一轮没有上一轮可比，不出。
- **梯度图（ladder-1.1）**：箱体的上下沿、POC、价值区上下沿与两个方向的确认位 / 目标位在「参考价位」一侧
  （已命中的目标位不再列；这一侧是仍在参考的价位，只有裸 POC 与未命中的目标位是此后没再碰过的）；
  破位位与已命中的目标位、已确认拐点、背离与套单在「已发生」一侧，最多留 30 天（`ladder.past_max_age_h`）。其中拐点每级只列最近 5 个（`pivots.show`），
  背离出结论后留 72 小时（`divergence.keep_h`），套单进场满 72 小时归档后不再列（`traps.track_h`）；
  按价格从高到低、同价新的在前。1H 的条目优先级统一减 14；同一价位的多级拐点只列最大的一级；已失效的背离不列；
  套单取成本区中点，方向是价格离开成本区的方向。

### P2 集成联调记录（2026-12-23，本机，非 Docker）

> 这一节是评审修复**之前**的实测记录，原样保留。修复之后变了的数字（回放行数、三条规则的次数、截断前缀的行数、
> 端到端用例数、推送失败时的行为）见下一节「P2 评审修复记录」。

数据是 `data/market.db` 的副本（原库只读）：币安永续 1 分钟 K 线 91,489 根，2026-10-17 07:10 – 12-19 19:58 UTC，共 63.3 天；
库里的 OI 快照只有 12.7 小时、DVOL 约 2 天、没有周线。

- **旧库迁移**：`user_version` 0 → 2，原有 10 张表的行数与逐行内容摘要都不变，新增 5 张表；再打开一次不重复迁移。
- **全量回放**：`python -m market history-replay --from 2026-10-01 --to 2026-12-31`，6,099 步（15 分钟一步），耗时 16.8 秒，
  输出 746 行；跑两次逐字节相同；事件 id、去重键均无重复。

| 项目                 | 4H                                   | 1H                                    |
| -------------------- | ------------------------------------ | ------------------------------------- |
| 箱体数               | 19（已结束 18）                      | 41（已结束 40）                       |
| 持续时长（小时）     | 最短 28 / 中位 56 / 最长 184         | 最短 13 / 中位 24 / 最长 133          |
| 箱宽占价格           | 1.8% – 11.8%（中位 5.7%）            | 0.9% – 10.1%（中位 2.4%）             |
| 破位次数（上 / 下）  | 18（6 / 12）                         | 40（14 / 26）                         |
| 到过 TP1 / 到过 TP2  | 11 / 6                               | 27 / 12                               |
| 判定失败             | 9（其中 3 次是先到 TP1 再失败）      | 22（哨兵可见 20，其中 11 次先到 TP1） |
| 缩量破位的失败率     | 2 次里 1 次                          | 14 次里 10 次                         |

- **波段阶段**（进入次数）：形成中 19、成熟 5、破位确认 11、流畅延伸 2、目标达成 11、破位失败 9；
  时间占比依次约 43% / 20% / 5% / 1% / 16% / 10%，其余 4% 没有 4H 箱体。
- **拐点**：小级别 30 个、中级别 7 个、大级别 0 个（库里没有周线；线上会向交易所取周线，实测有 5 个）。
- **哨兵事件** 467 条（平均每天 7.4 条，单日最多 23 条）：

| 规则                   | 次数 | 说明                                              |
| ---------------------- | ---- | ------------------------------------------------- |
| `cvd_divergence`       | 93   | 约 1.5 条 / 天，偏多，见已知限制                  |
| `divergence_confirmed` | 93   | 确认 36（warn）、到期失效 57（info）              |
| `box_breakout`         | 58   | warn 41、alert 17（明显放量的破位升一级）         |
| `wave_phase`           | 57   |                                                   |
| `target_hit`           | 56   |                                                   |
| `pivot_confirmed`      | 37   |                                                   |
| `price_spike`          | 31   | 单日最多 5 条                                     |
| `breakout_failed`      | 29   |                                                   |
| `spot_cvd_extreme`     | 13   |                                                   |
| 没有参与的 6 条        | 0    | `basis_extreme` `data_health` `liq_burst` `maxpain_shift` 缺历史数据；`new_trap` `trap_state` 的 OI 历史只有 12.7 小时（要 240 小时） |

  没有哪条规则一天几十条，也没有哪条「有数据却 63 天一次不触发」，所以**没有调整任何默认阈值**。
- **人工核对**（另写脚本只读 1 分钟 K 线，自己聚合、自己算 ATR，不调用仓库里的计算器）：3 个箱体（4H 两个、1H 一个）的上下沿、
  箱宽倍数（2.76 / 2.25 / 3.31 倍 ATR）、成箱时刻与破位那一根的收盘价都对得上，破位之后的 K 线与箱体数值无关；
  4 条事件（4H 向下破位、15 分钟急跌、小级别低点确认、现货净卖出极值）的触发条件都只用到事件时刻之前已收盘的数据，
  且前一根都还不满足条件。
- **截断前缀**：把库截到 2026-11-12 10:37 UTC 与 2026-12-05 00:00 UTC 两个时刻分别回放，输出（263 行 / 553 行）
  与全量回放里对应时刻之前的部分逐字节相同。
- **本地真实起一遍**（只监听回环，密钥现场生成，库是临时副本）：起中继 → 发码 → `python -m market run` 跑了 20 分 25 秒，
  21 轮全部发布成功，没有异常栈；九个块都能用订阅码从中继读到，并且全部通过前端的 zod 契约解析。
  启动时用全部历史重建状态（6,424 步），重建出的 2,998 条历史事件只落库，没有一条推送记录；
  强平流 20 分钟累计 42 个分钟桶（币安 17 笔、Bybit 10 笔）。推送用回环上的假接收端验证
  （为了让事件自然出现，把一份临时规则副本里 `price_spike` 的阈值调到极低）：接收端在线时一条事件在飞书、企业微信两个渠道
  各收到恰好一次，之后的轮次不重发；关掉接收端后下一条事件重试 3 次（间隔 1 / 2 / 4 秒）记为失败，主循环照常每分钟出块；
  日志里没有出现 webhook 地址。SIGTERM 后约 5 秒退出，各数据流都先把内存里的桶落库。同一份库再启动走的是补算路径，没有重发事件。
  `notify-test` 对同一个假接收端，飞书、企业微信各送达一次；没配置的渠道给出要填哪些变量并以非零退出。
  （假接收端用现场生成的自签证书提供 HTTPS，验证时在仓库之外套了一层启动脚本让推送客户端信任它；仓库里的代码没有为此改动。）
- **联调中发现并修掉的问题**：
  1. 梯度图的 P2 条目生成函数没有实现（线上每轮退回 1.0 版本）——已补上，`ladder-1.1` 的已发生一侧现在有数据。
  2. 停机超过 24 小时后重启，状态重建会抢在历史缺口补齐之前开始，缺口里的 K 线从此进不了状态
     （实测与完整历史重建的结果有 23 处不同，包括 1H 破位跟踪的箱体上下沿）——改为等启动后的第一遍回补跑完再重建，
     修复后同样的对比 0 处不同。
  3. 回放汇总里看不出「套单规则因为 OI 历史太短而不可能触发」——新增 `starved_rules`。
- **端到端**：14 条 Playwright 用例全部通过（原有 11 条 + 本次 3 条：梯度图已发生一侧、新事件不刷新出现并高亮、
  停在妖币页时不请求终端页的块）。

### P2 评审修复记录（2026-12-23）

代码评审提了 34 条问题，这里记修复后**行为上的变化**与复测结果；口径本身写在上面「规则口径说明」「推送渠道」「P2 已知限制」里。

改了行为的地方：

- **拐点**：确认一个拐点后，下一段的候选极值改为只在它之后的 K 线里找，并且把中间更极端的影线算进去
  （原来从触发确认的那一根才开始找，价位会偏 0.04%–0.16%；极值与确认落在同一根时还会确认出时间倒置的拐点）。
- **破位**：同一根 K 线上「旧破位结束 + 新箱体成立」时，结束那一根上的失败 / 到达目标现在会出事件；
  破位那根 K 线内已触及目标位的，事件里注明；阶段 5 的名称改为「目标达成 / 窗口结束」。
- **哨兵引擎**：每小时名额按严重度分层；冷却按「规则 + 方向」计；`maxpain_shift`、`data_health` 改成只在刚越线时报一次。
  哨兵那一步出错（规则求值或事件写库失败）时，这一轮不再被当成「已经比较过的上一轮」，下一轮会重新比较并补报
  （原来这一轮里的变化会永久丢掉）；写到一半失败时，已经写进库的那几条照常交给推送。
- **重启与历史晚到**：重启补算的第一步不再吞掉停机期间晚到的 K 线引出的事件；游标之前被补进来的 K 线会触发一次从零重建；
  每轮重读最近 5 根 1 分钟 K 线，晚几秒才入库的买卖量（Bybit / OKX 的 1 分钟 K 线靠成交桶补买卖量）与事后修订的最近几根都能跟上。
- **推送**：渠道暂时不通时不再「重试 3 次就永久放弃」，改为事件时效（30 分钟）内暂停后再发；尊重 `Retry-After`；
  区分「没发出去」与「结果未知」；重启时补发没发完的；渠道连续失败会出现在数据源健康里。
- **页面**：发生已久才出现的事件（重启补算带出来的）、提醒关着时或回放期间产生的事件不再高亮、响提示音、弹通知；
  实时价延迟时箱体 / 波段卡不再拿旧价算「距现价」；窄屏下梯度图的明细浮层占满整行；
  拐点卡写明未确认极值的时间是「所在 K 线的开盘时刻」、梯度图里拐点的时间是确认时刻；时长一律向下取整。

没有改、需要人定口径的（都列在「P2 已知限制」里）：新箱体成立即结束破位跟踪、成箱条件偏松（只加了默认关闭的可选项）、
破位那一根内触及目标位算不算命中、CVD 背离两个极值的最小间隔、每轮 8 条的硬上限。

**同一份库（63.3 天）修复前后的全量回放对比**（`history-replay --from 2026-10-01 --to 2026-12-31`，6,099 步，约 17.5 秒）：

| 规则                   | 修复前 | 修复后 | 说明                                                             |
| ---------------------- | ------ | ------ | ---------------------------------------------------------------- |
| `cvd_divergence`       | 93     | 93     |                                                                  |
| `divergence_confirmed` | 93     | 93     |                                                                  |
| `box_breakout`         | 58     | 58     |                                                                  |
| `wave_phase`           | 57     | 57     | 41 条的明细键名、其中 11 条的标题或要点行变了（阶段 5 改名等）   |
| `target_hit`           | 56     | 57     | 多 1 条：1H 旧破位在结束那一根上到达 TP1；56 条明细多了「触及时点」 |
| `pivot_confirmed`      | 37     | 37     | 条数不变，其中 3 个拐点的极值换成了更早或更晚的一根（去重键随之变） |
| `price_spike`          | 31     | 31     | 冷却按方向分开计之后，这段数据里没有多出来的                     |
| `breakout_failed`      | 29     | 31     | 多 2 条：1H 旧破位在结束那一根上收回箱内                         |
| `spot_cvd_extreme`     | 13     | 13     |                                                                  |
| 合计                   | 467    | 470    | 输出 746 行 → 749 行                                             |

已结束的箱体数量与持续时长分布（4H 18 个、1H 40 个）、状态变化条数（箱体 183、波段 58、拐点 37）、没能参与的 6 条规则都与修复前相同。
这段数据里没有哪一轮触到每小时 30 条的上限，所以分层限量没有改变任何条数。

- **重复运行**：修复后回放两次，输出逐字节相同（749 行）。
- **截断前缀**：把库截到 2026-11-12 10:37 UTC 与 2026-12-05 00:00 UTC 分别回放，输出（去掉汇总行后 265 行 / 555 行）
  与全量回放里对应时刻之前的部分逐字节相同。
- **端到端**：17 条 Playwright 用例全部通过（原有 14 条 + 本次 3 条：窄屏 375px 下梯度图明细、
  发生已久的未见事件不高亮、离开终端页期间产生的事件回来后不高亮）。

### 持仓量统一成单边口径（2026-12-23）

原来 Bybit 与 Hyperliquid 存的是多空两侧之和，与币安、OKX 的单边值直接相加，这两行各偏高一倍，「全所 OI」合计偏高约四分之一。
现在五个场所一律单边：用行情库副本核对同一时刻，合计由 276,202 BTC / $13.06B 变为 219,867 BTC / $10.39B，币安与 OKX 三行不变。

- **历史自动换算**：表结构版本 2 → 3，把 `oi_snaps` 里 Bybit 与 Hyperliquid 的历史行 ÷ 2。改数据与改版本号在同一个事务里，
  中途被打断、两个进程同时打开都不会除两次（都有测试）。历史与新采的数据同口径，OI 变化量不会在升级那一刻跳变。
- **计算状态自动重建一次**：修订号 `r2` → `r3`，升级后第一次启动从零重建（本机 20 秒左右），不需要手工清表。
- **升级顺序：先停旧的行情服务，再启动新版本**。任何打开行情库的新版命令（`run` / `once` / `backfill` / `history-replay`）都会先升级版本落后的库；
  已经在跑的旧进程察觉不到升级，会继续写入双边值，那几行之后不会再被换算。所以**只要还有别的进程开着这个库，新版命令就拒绝升级**：
  最多等 5 秒，然后以退出码 1 结束，日志里是 `db_upgrade_blocked`，库一行不改；停掉那个进程再重跑即可。
  判断靠 SQLite 自己的锁，空闲的旧进程、开着这个库的 `sqlite3` 命令行都算；库已是当前版本时没有这个限制。
  `dc up -d` 本来就是先停后起，不受影响。
- **万一已经混进了双边行**：上面的锁只在同一台机器内有效，例如宿主机与容器虚拟机共用同一个库文件时就看不见对方。
  症状是 Bybit、Hyperliquid 的持仓量在某一刻突然翻倍。先停掉所有进程并备份，查出翻倍的起止时刻
  （起点就是日志 `oi_history_halved` 的时刻），确认这段时间里没有新版进程写入的单边行，再手工折半：

  ```sql
  UPDATE oi_snaps SET oi_base = oi_base / 2.0, oi_usd = oi_usd / 2.0
   WHERE venue IN ('bybit', 'hyperliquid') AND ts_ms BETWEEN <起点，UTC 毫秒> AND <终点，UTC 毫秒>;
  DELETE FROM calc_states;  -- 套单状态下次启动时按改正后的历史重建
  ```

- **读取方不要再折一次**：从表结构版本 3 起，`oi_snaps`（即 `Store.oi_snaps`）里五个场所的历史与新数据都已是单边，没有「生效时刻」要处理。
  P4 规格给 `P_funding_8h` 定的 `oi_side_factor`（Bybit 0.5、Hyperliquid 0.5）针对的是接口原值，取自 `Store` 的数据应一律用 1.0，
  否则这两所的权重只剩真实值的一半，而且不会报错；不经过 `Store` 的长历史，按实际取用的接口字段另定系数。
- **不能直接回退**：旧代码遇到版本 3 的库会拒绝启动（报「拒绝降级运行」，不改动库）。升级前先备份；要回退就恢复那份备份。
  反过来，用新版本打开升级前的备份会照常自动换算一次。
- **没有改动的阈值**：费率状态的 `oi_flat_pct` 是百分比，套单的 `oi_pctl` 只与该所自己的历史比，归因的 `dominant_share` 是占比，都与口径无关；
  唯一的绝对量 `oi.flat_oi_base` 默认为 0，不受影响，自己设过非零值的要按单边口径重新取。
  合计行的变化百分比与 24h 归因会变：前者里 Bybit 与 Hyperliquid 的权重减半，后者里 Bybit 的权重减半（Hyperliquid 没有归因）。
- **不回写的旧文字**：已落库的哨兵事件原样保留。换算前若有 Bybit 的 `new_trap` / `trap_state` 事件，正文里的 OI 增量仍是双边数字。

### P2 未核实项

- **三个推送渠道都没有向真实地址发过消息**（联调规则不允许）。飞书与企业微信的请求格式、成功判定只对照了官方文档与回环上的假接收端；
  Telegram 的地址是固定域名、指不到回环，只有单元测试。真实环境下的频率限制、消息长度上限、飞书签名校验
  （`NOTIFY_FEISHU_SECRET`）是否如文档所述，要等填了真实配置后用 `make notify-test` 确认。
- **6 条规则当时没有历史可回放**：`basis_extreme`、`data_health`、`liq_burst`、`maxpain_shift`、`new_trap`、`trap_state`。
  之后线上已经积累了数据（基差从 12-19、强平从 12-23 起），其中多数触发过，`liq_burst` 还没有；样本都还少，阈值是否合适仍未知。
  P6 起除 `data_health` 外都能回放，前提是那段时间库里有数据。
- **强平流的金额没有和第三方对过账**。
- **大级别拐点**：线上实测有 5 个已确认的大级别拐点，没有人工核对。
- **评审修复后的推送行为只有自动化测试**：暂停后再发、`Retry-After`、结果未知、重启补发、渠道健康条目都用模拟的 HTTP 与假时钟验证，
  没有对真实渠道、也没有对回环上的假接收端重新跑一遍；历史晚到触发的自动重建同样只有自动化测试，没有在真实停机场景里复现。
- **长时间运行**：真实进程只跑了约 25 分钟。跨日 / 跨月、事件 30 天保留期的清理、连续多天后的内存与库体积，都只有自动化测试。
- 端到端测试在本机用的是装好的 Chrome（`E2E_BROWSER_CHANNEL=chrome`）；Playwright 自带的 Chromium 从 P6 起由 GitHub 上的检查来跑。

### P2 已知限制

- **首次启动要等回补**：P2 的三个块要等启动后的第一遍回补跑完才开始计算——空库要先补完最近 63 天，实测约 8 分半
  （视网络而定），这段时间终端页的箱体 / 波段 / 拐点 / 哨兵显示无数据，P1 的块不受影响。
- **K 线晚到时的自动重建只查「根数」**（持仓量晚到另有一套，见上文「OI 历史回补」）：状态旁边记着「建它时主序列（币安永续 1 分钟 K 线）有多少根」，常驻服务每 60 秒
  （`Tuning.p2_history_audit_s`）对一次，发现已处理过的区间里多出了 K 线（回补分片失败后重试才补上等）就整体从零重建一次
  （本机 20 秒到 3 分钟，在后台做，期间沿用旧状态照常出块；重建出的历史事件只落库不推送）。查不出来的情况：根数没变、只是数值被修订；
  其他序列（现货、其他交易所）的缺口。另外每轮只重读最近 5 根 1 分钟 K 线（代码里的运行时参数 `Tuning.bar_reread_min`，不是环境变量），
  更早的 K 线事后被修订，本进程不会跟进。`python -m market once` 没有回补任务，在停更超过一天的库上直接跑仍会留下带缺口的状态。
  怀疑状态不对时的手工办法不变：先 `make market-backfill`，再清空状态表
  （`sqlite3 data/market.db "DELETE FROM calc_states"`）后重启。
- **启动时的重建期间没有 P2 的块**：库里没有能接着用的状态时（首次启动、规则或计算口径变了）要走完全部历史，期间 P1 的块照常发布。
- **新箱体一成立，上一次破位的跟踪就结束**：跟踪期名义上是 48 小时，但 63 天里 4H 的 18 次跟踪有 14 次
  在 24 小时处被新箱体截断，之后的 TP 命中 / 失败不再记录，`breakout.track_h` 与「破位满 24 小时进入阶段 5」基本用不到。
  结束那一根 K 线上发生的失败 / 到达目标现在会出事件（63 天里 1H 有 2 次失败、1 次到达 TP1），页面上仍只显示新箱体。
  P6 起可以用开关改成「与新箱体并存、跟满 48 小时」，默认不改。
- **箱体的成箱条件偏松**：只约束宽度，单边走势也会成箱。P6 起可以用开关 `max_drift_ratio` 挡掉，默认不启用：
  启用会改变箱体数量与后面所有破位 / 波段事件。
- **破位那一根内就碰到 TP1 的破位，波段会从箱体阶段直接跳到「目标达成 / 窗口结束」**（63 天里 4H 的 18 次破位有 7 次），
  中间的破位确认、流畅延伸两个阶段不出现。事件里已注明「破位那根 K 线内已触及」；P6 起可以用开关改成从下一根 K 线数起，默认不改。
- **被每轮 / 每小时上限挤掉的事件不补报**：每小时的名额已按严重度分层，但每轮最多 8 条仍是硬上限，
  同一轮里超过 8 条时级别最低、顺序靠后的会被丢弃，只留日志。
- **CVD 背离偏吵**：约 1.5 条 / 天，其中约一半的两个极值紧挨着。P6 起可以用开关 `min_gap_bars` 要求两个极值至少隔几根，默认不设限；
  嫌吵也可以在规则文件里把 `cvd_divergence` 的 `notify` 关掉（页面上仍然显示）。
- 上面四处开关怎么拨、拿历史对照的结果如何，见「[结构口径开关与对照](#结构口径开关与对照)」。
- **套单冷启动**：需要约 10 天连续的 OI 数据，三所的历史回补（最多 31 天）可以抵掉这段等待；回放里这类规则列在 `starved_rules`。
- **高波动期的 4H 箱体可以很宽**（实测最宽占价格的 11.8%），TP 也随之很远。
- **梯度图已发生一侧的总条数不设上限**：破位与目标位按 30 天保留，拐点每级最近 5 个，背离与套单留 72 小时；线上实测 72 条（破位 64、拐点 8）。
  链上侧最多列近 72 小时，另有条数上限：聪明钱动向 40 条、大户强平 20 条、已扫的估算带 60 条，满了只留最近的。页面每档每侧有条数上限，多出的折叠成「+N」；
  嫌多可以调小 `ladder.past_max_age_h`。
- **推送是「尽量送达一次」，不是保证送达**：渠道不通时会在事件发生后 30 分钟内反复再试，过期才记为失败
  （库里 `notify_deliveries` 可查）；「结果未知」的那一类最多再发 1 次，所以极端情况下群里可能出现 2 条相同的消息，
  也可能对方其实没收到而我们不再补发。记为失败的事件之后不会补发。重启时的补发扫描只在启动那一刻做一次，
  只看最近 30 分钟；待发队列在内存里，满 200 条丢最旧的。
- **回放与线上的事件 id 对不上**（事件时刻的粒度不同），对账用去重键。

## P3：链上持仓层

接口约定见 [docs/06-P3-实现规格.md](docs/06-P3-实现规格.md)。P3 新增一个独立进程、独立库的服务 `chain`，回答三个问题：
真实的大仓位在哪里、强平价堆在哪里、最近谁在动。

- **Hyperliquid 持仓层（实测）**：从排行榜文件与成交流里发现地址，按仓位大小分层轮询，得到覆盖率、清算地图、盈亏四象限、
  成本带、聪明钱动向与大户强平。
- **交易所估算层（估算）**：币安、Bybit、OKX 只公开总量与比例，没有逐户数据，所以给的是「估算批次」（方向、成本区、规模下限、留存、状态）
  和「大户倾向」（比例）。
- **清算估算带（模型）**：由 OI 增量与假设的杠杆分布推算哪里可能堆着强平。上线时一律未校准，只给相对强度、不给金额。
- **主战区全景图**：六个时间视图的 K 线、足迹热图（主动净量 / 四象限 / 被追踪大户 / 大额主动成交）、清算与持仓剖面、CVD / OI / 强平泳道。
- **哨兵**：11 条自己的规则，事件与 P2 的哨兵流合并显示，推送走同一组渠道。
- **共享包 `sentinelkit`**：从 `market` 抽出来的哨兵引擎与推送，两个服务共用；`market` 的行为不变。

| 块                | 契约版本              | 更新间隔                  | 内容                                                            |
| ----------------- | --------------------- | ------------------------- | --------------------------------------------------------------- |
| `hl_positions`    | `hl_positions-1.1`    | 60 秒                     | 覆盖率、清算地图与磁力、四象限、成本带、五个群体的多空对照与净变化、聪明钱动向、大户强平 |
| `cex_positions`   | `cex_positions-1.0`   | 300 秒                    | 三所估算批次、大户倾向与跨所共识                                |
| `liq_est`         | `liq_est-1.1`         | 300 秒                    | 短线 / 大级别两档清算估算带、已扫的带、校准状态                 |
| `panorama`        | `panorama-1.1`        | 60 秒                     | 全景图六个视图的 K 线、四层足迹与时间泳道（不超过 600KB）       |
| `chain_ladder`    | `chain_ladder-1.1`    | 60 秒                     | 链上与估算来源的梯度图条目，前端与 `ladder` 合并显示            |
| `chain_sentinels` | `chain_sentinels-1.1` | 60 秒，有新事件时立即发布 | 链上哨兵的同样内容，前端与 `sentinels` 合并；另带近 24 小时的重要事件（最多 60 条） |
| `chain_sentinel_stats` | `chain_sentinel_stats-1.1` | 900 秒 | 链上哨兵触发后 1 / 4 / 24 / 72 小时的表现，前端与 `sentinel_stats` 合并 |

除了各数据源自己给的数值，这一层的门槛全部是**自定基线**：写在规则文件里、带 `rule_version`、页面小字注明。
「聪明钱」标签与清算估算带另外标了「实验规则」和「模型估算 · 未校准」。

### P3 新命令

P0–P2 的步骤照旧。链上服务是单独的进程，要另开一个终端：

| 命令                                                            | 作用                                                                                       |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `make seed-chain`                                               | 把七个块的样例夹具灌进本地中继，不连外网。`make seed` 不含它们，要看链上卡片就再执行这一条 |
| `make chain-run`                                                | 常驻：按周期发布七个块（会访问外网，需先起中继）                                           |
| `make chain-once`                                               | 跑一轮、发布后退出：最多花 400 权重，不接成交流、不补历史、不推送                          |
| `make chain-backfill`                                           | 回补三所的 OI、多空比与主动买卖量历史，可重复执行（常驻服务启动时会自己补，平时用不到）    |
| `make chain-smoke`                                              | 对用到的每个外部接口各发一次最小请求并检查解析结果（约 44 权重），发版前与告警后各跑一次   |
| `make chain-budget-report [BUDGET_HOURS=24]`                    | 近若干小时 Hyperliquid 权重占用：平均、任意 60 秒峰值、各类别用量、429 次数                |
| `make cex-replay [CEX_REPLAY_DAYS=30]`                          | 用本地历史回放三所估算批次：基线、批次数量、方向不明占比、留存衰减                         |
| `make liq-calibrate [LIQ_CALIBRATE_DAYS=67]`                    | 手动校准清算估算带，**结果写进 `chain.db`**。P6 起常驻服务每天自己试，平时用不到，见[自动校准](#清算估算的自动校准) |
| `make chain-sentinel-replay ARGS="…"`                           | 用两份库的副本回放链上哨兵（P6 新增），见[链上哨兵](#链上哨兵上下文重启补报与回放)         |
| `make chain-seed-import SEED_FILE=<文件>`                       | 导入冷启动种子地址；默认关，见[冷启动种子](#冷启动种子可选默认关)                          |

- 报告是 JSON，默认打印到标准输出；`chain-budget-report`、`cex-replay`、`liq-calibrate` 可以加 `REPORT_OUT=<路径>` 另存文件。
  表里大写的都是 `make` 的参数，不要写进 `.env.dev`。
- 等价的直接写法是 `python -m chain <run|once|replay|backfill|seed-import|cex-replay|sentinel-replay|liq-calibrate|smoke|budget-report>`。
  日志写标准错误；退出码 0 成功、1 运行失败、2 配置或规则文件有错。
- **不要在 `chain-run` 跑着的时候执行 `chain-once`**：两个进程各记各的预算，加起来会超过 Hyperliquid 的每分钟额度。`chain-smoke` 量小，可以。
- `make e2e` 多了一组链上用例，它另起一套中继，在原来的两个端口之外再占用各加 10 的端口（默认 18090 / 18091）。

连真实数据源的推荐顺序：`make dev-relay` → `make market-backfill`（库里已有就跳过）→ `make market-run` → `make chain-run`。
链上服务只读行情库里的 1 分钟 K 线、成交流分钟桶、强平桶与一句箱体上下文；**交易所估算、清算估算带与全景图都要靠它**，Hyperliquid 持仓不依赖。

P2 及更早生成的 `.env.dev` 里没有 `CHAIN_MARKET_DB_URL`，而它的默认值是空（不读行情库）。
请把 `ops/dev.env.example` 里「链上服务（P3）」那一段抄进 `.env.dev`，否则上面三样会一直没有数据。

启动后多久能看到东西（本机实测或按参数推算）：

| 内容                     | 需要多久                                                                                   |
| ------------------------ | ------------------------------------------------------------------------------------------ |
| 覆盖率                   | 第一轮就有                                                                                 |
| 清算地图、四象限、成本带 | 覆盖率到 30% 才出图，之前显示「地址普查中」；清算磁力要到 70%。本机实测首小时约 62%–79% |
| 估算批次、大户倾向       | 自动回补完成后的下一轮（回补实测 95 秒）；基线至少要 15 天的 1 分钟 K 线，不足时显示「积累中」 |
| 聪明钱标签               | 首批地址的画像约 15 分钟后开始出现，全部排完要更久                                         |
| 大额主动成交足迹         | 从启动那一刻起累积，**历史补不回来**                                                       |
| 清算估算带               | 自动回补完成后有相对强度；金额要等校准通过，至少 30 天强平数据                             |
| OKX 的 5 分钟 OI         | 接口只给约 5 天，更早的部分用 1 小时增量按成交量分摊                                       |

### P3 数据来源与署名

全部是公开只读接口，**不需要任何交易所密钥**。

| 来源                                                                    | 用来做什么                                                       | 限制                                                                          |
| ----------------------------------------------------------------------- | ---------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Hyperliquid `POST https://api.hyperliquid.xyz/info`                     | 逐个地址的仓位（`clearinghouseState`）、标的上下文、成交明细     | 每 IP 每分钟 1200 权重；仓位 2、上下文 20、成交明细 20 起                     |
| Hyperliquid `wss://api.hyperliquid.xyz/ws`                              | 成交流（带买卖双方地址）、标记价、最多 10 个地址的仓位推送       | 每 IP 10 条连接                                                               |
| Hyperliquid 排行榜文件 `https://stats-data.hyperliquid.xyz/Mainnet/leaderboard` | 地址来源与画像初筛                                       | 官方前端用的静态文件，约 40MB，**没有文档**，地址与格式随时可能变             |
| 币安 `https://fapi.binance.com`                                         | 5 分钟 OI 历史、大户持仓 / 大户账户 / 全体账户多空比             | `/futures/data/*` 每 IP 每 5 分钟 1000 次；只保留近 30 天                     |
| Bybit `https://api.bybit.com`                                           | 5 分钟 OI 历史（单边）、全体账户多空比、维持保证金档位           | 每 IP 每 5 秒 600 次；没有大户口径，也没有主动买卖量的历史                    |
| OKX `https://www.okx.com`                                               | OI 历史、精英 / 全体多空比、主动买卖量、强平单、维持保证金档位   | 多数统计最多回溯 1440 条；强平单约保留 1 天且不是全量                         |
| 三所的成交 WebSocket                                                    | 大额主动成交分档                                                 | 历史不可回补                                                                  |
| 本地 `market.db`（只读）                                                | 1 分钟 K 线与买卖量、强平桶、一句箱体上下文                      | 只读四张表，要求 `user_version ≥ 2`；最新一根超过 180 秒即报 `market.db` 异常 |
| Hydromancer Reservoir 持仓快照（可选，默认关）                          | 冷启动种子                                                       | 页面标注 CC BY 4.0，**必须署名**，见下一节                                    |

地址变了或要走自己的转发时，用环境变量覆盖，见「P3 新环境变量」。

**对外展示前要先弄清楚的条款**（工程不替你决定）：

- OKX 的 API 协议把行情数据限定为个人非商业用途，禁止未经书面同意向第三方展示。收费或公开之前要么取得许可，
  要么设 `CHAIN_CEX_VENUES=binance,bybit`：OKX 的各行保留，数值为空并注明原因。
- 币安、Bybit、Hyperliquid 的数据能不能再分发，条款没有核实。
- 块里不放完整地址，只有「前 6 位 + 后 4 位」与 `addr_id`（地址 sha256 的前 12 位十六进制）；也不提供逐户原始数据的导出。
  完整地址只在 `chain.db`、它的备份与日志里，**备份与日志不要外发**。

### 冷启动种子（可选，默认关）

不启用也能工作：按 2026-12-20 的一份快照统计，榜单上的地址约占全部 BTC 持仓的八成，其余靠成交流慢慢补。想第一天就有较高的覆盖率，可以导入一次公开的全量持仓快照。

- 数据集：[Hydromancer/hyperliquid-reservoir](https://huggingface.co/datasets/Hydromancer/hyperliquid-reservoir)，
  文件形如 `snapshots/positions_YYYY-MM-DD.parquet`（十几 MB）。
- 许可：页面标注 CC BY 4.0，要求署名 Hydromancer 并链接 `hydromancer.xyz`。我们只读过页面标注，**启用前请你再看一遍当时的许可文本**。

步骤：

1. 从数据集页面手动下载最新的一份快照，转成「每行 `地址[,BTC 仓位]`」的文本（UTF-8，`#` 开头是注释）。只取 1 BTC 以上的仓位，约 2,700 个地址。
   下面这段用一次性环境里的 `pyarrow`，不进本仓库的依赖：

   ```bash
   mkdir -p data
   uv run --no-project --with pyarrow python - positions_YYYY-MM-DD.parquet data/hl-seed.txt <<'PY'
   import sys

   import pyarrow.parquet as pq

   source, target = sys.argv[1:3]
   table = pq.read_table(source, columns=["user", "market", "size"], filters=[("market", "=", "BTC")])
   rows = [(row["user"].lower(), float(row["size"])) for row in table.to_pylist()]
   with open(target, "w", encoding="utf-8") as out:
       out.writelines(f"{user},{size}\n" for user, size in rows if abs(size) >= 1)
   PY
   ```

2. 启用并写明署名：把 `services/chain/src/chain/rules/hl_universe_v1.json` 复制到 `data/chain-rules/`（文件名不变），
   把 `seed.enabled` 改成 `true`、`seed.attribution` 填成 `持仓种子数据：Hydromancer Reservoir（hydromancer.xyz，CC BY 4.0）`，
   并把 `rule_version` 换成自己的名字；然后在 `.env.dev` 里设 `CHAIN_RULES_DIR=data/chain-rules`。
   署名为空时服务拒绝启动。署名文案随 `hl_positions` 块下发，显示在 Hyperliquid 卡组的页脚。
3. `make chain-seed-import SEED_FILE=data/hl-seed.txt`，然后**重启** `make chain-run`——导入只登记地址，核对由常驻服务启动时排队去做。
   快照里的仓位不会被采用，一律以实时查询为准；2,700 个地址约花 5,400 权重，按默认速率最快六七分钟，和日常轮询一起排队会更久。

文件里有任何一行不合格，整份都不导入，并指出前几处的行号与原因。

### P3 规则文件与调阈值

八份规则文件都在 `services/chain/src/chain/rules/`，启动时读入并校验：

| 文件                      | `rule_version`            | 管什么                                                                       |
| ------------------------- | ------------------------- | ---------------------------------------------------------------------------- |
| `hl_universe_v1.json`     | `hl-universe-rules-v2`    | 权重预算与各类别配额、地址分层与轮询间隔、新鲜度、种子、链上数据的保留期     |
| `hl_calc_v1.json`         | `hl-calc-rules-v2`        | 覆盖率分档、清算地图、磁力、成本带、强平识别                                 |
| `profiles_v1.json`        | `hl-profile-rules-v1`     | 聪明钱 / 弱手 / 做市 / 鲸标签的门槛，动向事件的门槛（**实验规则**）          |
| `cex_v1.json`             | `cex-rules-v3`            | 三所估算批次、状态机、大户倾向                                               |
| `liq_est_v1.json`         | `liq-est-rules-v1`        | 清算估算带的杠杆分布、半衰期、成带、校准门槛（**未校准的先验**）             |
| `panorama_v1.json`        | `panorama-rules-v2`       | 全景图的视图、足迹口径、大额成交分档、体积上限                               |
| `chain_ladder_v1.json`    | `chain-ladder-rules-v1`   | 链上来源的梯度图类别与优先级                                                 |
| `chain_sentinels_v1.json` | `chain-sentinel-rules-v3` | 11 条哨兵规则、引擎限额、推送重试与按渠道过滤                                |

**调阈值**：把要改的那几份复制到一个目录（文件名不变，例如 `data/chain-rules/cex_v1.json`），改数值，
同时把 `rule_version` 换成自己的名字，再设 `CHAIN_RULES_DIR` 指向这个目录并重启。目录里没有的文件继续用包内默认。
从 P6 起哨兵规则多了一条 `hl_smart_adjust`，`hl_universe_v1.json` 的 `retention_days` 多了一个键 `fills_mm_detail`：
以前复制出去的 `chain_sentinels_v1.json`、`hl_universe_v1.json` 要补上，否则服务拒绝启动。
这个目录里还可以放 `outcomes_v1.json`（事后表现的口径）；行情服务也统计事后表现，要让两边一致，那边也要换，
但两个目录的规则相反：`MARKET_P4_RULES_DIR` 不会退回包内默认，缺哪一份就停用依赖它的那部分（缺 `feeds_v1.json` 则整个 P4 都停），
所以要先把那边要的规则文件整套复制过去再替换这一份（清单见 P4 的「[规则文件](#规则文件)」）。
目录不存在、文件缺键、多键或违反约束时，服务拒绝启动并指出是哪一项（退出码 2）。
估算批次的门槛可以先用 `make cex-replay` 看效果再上线。

容易踩到的约束：

- `profiles.moves.merge_window_s` 必须等于 `hl_universe.event.debounce_s`；`hl_universe.retention_days.fills` 不能短于 `profiles.window_days`。
- `hl_universe.retention_days.fills_mm_detail`（默认 7 天）不能短于 `profiles.short_window_days`，也不能长于 `fills`。
- 预算里「突发 + 每分钟速率」不能超过服务端额度（1200），各类别配额之和不能大于速率。
- 每层的新鲜度必须大于该层的轮询间隔；`cex.lots.window_h` 不能小于 `cex.status.expire_h`。
- `panorama.big.tiers_usd`（大额成交的三档门槛）**改了不能追溯**：历史补不回来，要改就在正式上线前改。

常调的项：

| 键                                                            | 默认值                            | 含义                                                             |
| ------------------------------------------------------------- | --------------------------------- | ---------------------------------------------------------------- |
| `hl_universe.budget.target_share` / `external_reserve_per_min` | 0.75 / 40                         | 稳态速率 = 1200 × 0.75 − 40 = 860 权重 / 分；任意 60 秒不超过 1060 |
| `hl_universe.tiers.hot_n` / `warm_n` / `min_usd`              | 300 / 1200 / 50000                | 热层、温层的地址数；仓位不足 5 万美元的不常规轮询                |
| `hl_universe.tiers.hot_s` / `warm_s` / `tail_s`               | 120 / 600 / 1800                  | 各层兜底轮询间隔（秒）；有成交的地址会提前重查                   |
| `hl_calc.liq_map.min_pos_usd` / `bin_usd` / `range_pct`       | 50000 / 250 / 20                  | 进清算地图的最小仓位、价格桶、现价上下多少百分比                 |
| `hl_calc.magnet.threshold` / `min_usd` / `min_coverage_pct`   | 0.15 / 20000000 / 70              | 磁力偏向一侧的门槛、两侧合计的最低金额、最低覆盖率               |
| `profiles.smart`                                              | 回合 ≥ 10、胜率 ≥ 60%、净盈亏 ≥ 10 万美元、0 次强平 | 近 30 天满足全部条件才标「聪明钱」             |
| `profiles.moves.min_usd`                                      | 250000                            | 动向流的最小变动名义额                                           |
| `cex.baseline.percentile` / `min_oi_pct`                      | 90 / 0.5                          | 显著小时的门槛：近 30 天正向 ΔOI 的分位，且不低于 OI 的 0.5%     |
| `panorama.big.tiers_usd`                                      | 10 万 / 50 万 / 100 万            | 大额主动成交的三档                                               |

十一条哨兵规则（字段含义与 P2 的规则文件相同，见[规则文件与调阈值](#规则文件与调阈值)）：

| 规则                 | 类别 | 默认严重度          | 外推 | 触发条件                                                                         |
| -------------------- | ---- | ------------------- | ---- | -------------------------------------------------------------------------------- |
| `hl_smart_move`      | 持仓 | warn                | 是   | 带标签或鲸标记的地址开仓 / 反手 / 平仓，变动 ≥ 100 万美元，且已由轮询确认；同一地址连着几个动作时，只有最近一个查到了实际仓位，更早的写明是推算 |
| `hl_smart_adjust`    | 持仓 | info                | 否   | 同一批地址加仓 / 减仓，变动 ≥ 300 万美元；同一轮同一方向只报最大的一笔，同方向一小时至多一条 |
| `hl_whale_liq`       | 持仓 | warn，≥ 1000 万 alert | 是 | 被追踪大户的强平得到成交明细确认，单条名义额 ≥ 100 万美元；分步强平各报各的，文案写明合计 |
| `hl_liq_magnet`      | 持仓 | info                | 是   | 清算磁力的偏向变化，且新偏向连续 3 轮成立                                        |
| `hl_liq_wall_near`   | 行情 | warn                | 是   | 现价距清算地图某侧前 3 大档位不足 0.5%，且该档 ≥ 2000 万美元                     |
| `cex_batch_new`      | 持仓 | info                | 否   | 出现新的显著批次（方向不明的不发）                                               |
| `cex_batch_state`    | 持仓 | warn                | 是   | 批次进入疑似止损 / 获利止盈中 / 回本解套中 / 已出清                              |
| `cex_tilt_consensus` | 持仓 | info                | 是   | 币安与 OKX 的大户倾向变为同向偏多、同向偏空或分歧                                |
| `liq_est_sweep`      | 行情 | info                | 否   | 高强度的估算带被扫到；标题注明「模型」                                           |
| `big_taker_trade`    | 行情 | info                | 否   | 刚收完的 15 分钟（按 UTC 对齐）里，某方向最高档（单笔 ≥ 100 万美元）的主动成交合计 ≥ 500 万美元；每方向每窗口至多一条。窗口里断流 3 分钟以上时写明只收到约几分钟 |
| `chain_data_health`  | 系统 | info                | 否   | 覆盖率低于 60% 满 10 分钟、出现 429、排行榜 3 小时取不到、行情库异常超过 5 分钟；自己中断超过 3 分钟（休眠、停机）的，从恢复时重新计时 |

「外推」为是只表示允许推送，实际还要过 `NOTIFY_MIN_SEVERITY`（默认 `warn`），所以 info 的默认只在页面上看得到。
推送渠道与 P2 共用同一组 `NOTIFY_*` 变量，自检仍用 `make notify-test`。
**`.env.dev` 里填了渠道的话，本地 `make chain-run` 产生的事件也会真的发出去。**

### P3 部署与运维变更

升级命令见「[更新版本](#更新版本)」。**`ops/.env` 不需要新增任何必填项**，`CHAIN_*` 全部有默认值。

**升级顺序**：中继必须先换成认识新块的版本，再起 `chain`。

1. 那里的命令已经保证先后：`chain` 要等新的中继健康才启动。
2. 分步升级时：换好 `IMAGE_TAG` 并 `dc build` 之后，先 `dc up -d --no-build relay`，等 `dc ps` 显示健康，再 `dc up -d --no-build chain`（会一起拉起 `market`）。
3. 顺序反了不损坏数据：中继以 `unknown_block` 拒收，`chain` 记为健康异常并写日志，下一轮照常再发，中继升级后自动恢复。
4. 前端先升、后升都行；块还没有数据时卡片显示「暂无数据」。
5. 回退：`dc stop chain` 即可，其余服务不依赖它；中继会留着最后一次的块，页面随后标为过期。

具体变化：

- **新服务 `chain`**：与其他 Python 服务共用镜像，接 `ingest`（固定地址 `CHAIN_INGEST_IP`，默认 `172.30.20.22`）与 `egress`，不映射端口。
  中继的写入白名单由 compose 自动加上这个地址。**改过 `INGEST_SUBNET` 的部署**要把 `CHAIN_INGEST_IP` 一并设到新网段里。
- **数据卷**：自己的 `chain_data`（库在 `/data/chain.db`）；另把 `market` 的 `market_data` 以**只读**方式挂到 `/market`。
  `chain` 不写行情库；行情库暂时读不到时，估算批次、估算带与全景图没有数据，Hyperliquid 持仓照常，恢复后自动接上。
- **健康检查**：做法与 `market` 相同，由 `ops/chain-healthcheck.py` 读状态文件里「上次成功采集 / 发布」的时刻，
  任一超过 `CHAIN_HEALTH_MAX_AGE_S`（默认 300 秒）即 `unhealthy`。覆盖率与近一小时权重只打印出来供人看，不参与判定。
- **优雅停止**：`CHAIN_STOP_GRACE_PERIOD` 默认 45 秒。
- **备份**：`ops/backup.sh` 把 `chain.db` 也备上，一共四个库。
  - 新增必填变量 `CHAIN_DB_PATH`（compose 已自动设置；在 compose 之外直接调用脚本的要自己补上）。
  - `chain` 从没启动过、库文件不存在时，该项记为失败（退出码 1），其余项照常备份。
  - 四个库的备份都改为先固定一个读快照再拷贝。原来的写法遇到别的进程一直在写库时会不停从头重来，
    `chain.db` 每 5 秒落一次库，体积上来以后就备份不完。
  - 恢复步骤见「[恢复](#恢复)」。库丢了也能重来，但大额成交、覆盖率曲线、动向与强平记录补不回来。
- **容器里跑工具**用 `exec`，不用停服务：`dc exec chain python -m chain budget-report --hours 24`，`smoke`、`liq-calibrate`、`cex-replay` 同理。
  不要用 `dc run`（会抢 `chain` 的固定地址），也不要在容器里跑 `once`（会与常驻服务抢额度）。
- **生产环境调阈值**：把要改的规则文件放进 `ops/rules/chain/`，在 `ops/.env` 里写 `CHAIN_RULES_DIR=/rules/chain`（容器里的路径），
  再 `dc up -d`。见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」。
- **日志**：`dc logs -f --tail 200 chain`。

**与其他服务共用的出口额度**：Hyperliquid 按出口 IP 限流。`chain` 任意 60 秒不超过 1060，`market` 约 20，
还剩约 100 给同机的其他用途。再加别的采集任务就要调低 `budget.target_share`，或者给它单独的出口 IP。

### P3 新环境变量

规格第 12 节，全部可选。生产环境写进 `ops/.env`，本地写进 `.env.dev`：

| 变量                                                                        | 默认值                       | 说明                                                                               |
| --------------------------------------------------------------------------- | ---------------------------- | ---------------------------------------------------------------------------------- |
| `CHAIN_DB_URL`                                                              | `sqlite:///data/chain.db`    | 自己的库；compose 已设好                                                           |
| `CHAIN_MARKET_DB_URL`                                                       | 空                           | 行情库，只读打开；空 = 不读。compose 已设好，**本地要自己填**                      |
| `CHAIN_SYMBOL`                                                              | `BTC`                        | 标的；只验证过 BTC                                                                 |
| `CHAIN_INTERVAL_S` / `CHAIN_CEX_INTERVAL_S`                                 | 60 / 300                     | 主周期、交易所估算周期（秒）                                                       |
| `CHAIN_CEX_VENUES`                                                          | `binance,bybit,okx`          | 参与估算的交易所；去掉的一所各行为空并注明原因。在 `ops/.env` 里留空等于默认三家   |
| `CHAIN_HL_ENABLED`                                                          | `true`                       | `false` 时不访问 Hyperliquid，也不发布 `hl_positions`                              |
| `CHAIN_RETENTION_DAYS`                                                      | 220                          | 只管交易所侧原始数据；其余表的保留期在规则文件里                                   |
| `CHAIN_RULES_DIR`                                                           | 空                           | 规则文件覆盖目录                                                                   |
| `CHAIN_LIQ_CALIBRATE_INTERVAL_S`                                            | 86400                        | 多久自动校准一次清算估算带（秒）；`0` 关闭（P6 新增）                              |
| `CHAIN_CONTEXT_MAX_AGE_S`                                                   | 600                          | 哨兵附带的箱体上下文最多允许旧多少秒，更旧的不附；必须为正（P6 新增）              |
| `CHAIN_STATUS_PATH`                                                         | `data/chain.status.json`     | 运行状态文件；compose 已设好                                                       |
| `CHAIN_HTTP_PROXY` / `CHAIN_HTTP_USER_AGENT`                                | 空 / `chain-collector/0.1`   | 出站代理（`http(s)://` 或 `socks5(h)://`）与自报的 User-Agent。代理要用户名时必须带密码，没有密码写成 `用户名:@`；格式不对会拒绝启动，报错里不带内容。代理留空时仍会用 `HTTPS_PROXY` 等环境变量与 macOS 的系统代理 |
| `CHAIN_HL_BASE_URL`、`CHAIN_HL_WS_URL`、`CHAIN_HL_LEADERBOARD_URL`          | 空 = 官方地址                | Hyperliquid 三个地址的覆盖项                                                       |
| `CHAIN_BINANCE_FAPI_BASE_URL`、`CHAIN_BINANCE_FAPI_WS_URL`                  | 空 = 官方地址                | 币安的覆盖项                                                                       |
| `CHAIN_BYBIT_BASE_URL`、`CHAIN_BYBIT_WS_URL`、`CHAIN_OKX_BASE_URL`、`CHAIN_OKX_WS_URL` | 空 = 官方地址     | Bybit、OKX 的覆盖项                                                                |

只在 compose 里用的：`CHAIN_INGEST_IP`、`CHAIN_HEALTH_MAX_AGE_S`、`CHAIN_STOP_GRACE_PERIOD`。
复用已有的：`RELAY_INGEST_URL`、`RELAY_INGEST_SECRET`、`NOTIFY_*`、`LOG_LEVEL`。

规格之外新增、都有默认值、compose 不传的：发布重试与超时 `CHAIN_PUBLISH_*`、HTTP 超时与重试 `CHAIN_HTTP_*`，清单见 `services/chain/src/chain/config.py`，
部署时要改就写进 `ops/.env.chain`。
预算、分层与各种门槛不做成环境变量，都在规则文件里。

### P3 数据口径说明

单位约定与 P1 相同。先记住一条：**「实测」只有 Hyperliquid 一家，其余都是估算**，页面上两类内容的图例与底纹是分开的。

- **OI 的单双边**：Hyperliquid 接口给的 OI 是**多空两侧之和**，块里写着 `oi_basis="two_sided"`；`chain.db` 里三所的 OI 一律是单边。
  两者相加或对比之前，Hyperliquid 的要先除以 2。
- **P1「全所 OI」是单边口径**：2026-12-23 起五个场所都已换算成单边（见「[持仓量统一成单边口径](#持仓量统一成单边口径2026-12-23)」），
  与这里 Hyperliquid 卡片上的两侧之和不是一个口径。
- **覆盖率** = 被追踪地址的多空仓位之和 ÷ 全市场 OI（同为两侧之和）。它决定下面几项能不能信：低于 70% 时磁力不出数。
- **清算地图**：被追踪、仓位 ≥ 5 万美元的地址，按接口给的强平价归入 250 美元的桶，只看现价上下 20%。
  统一账户、组合保证金或低杠杆多头没有强平价，不进图，占比单独显示。
- **清算磁力**：现价上下 10% 内两侧待清算额之差 ÷ 两侧之和，绝对值 ≥ 0.15 才算偏向一侧；合计不足 2000 万美元时不出数。
  它说明哪边堆得多，不预测价格会往哪边走。
- **群体对照**：已追踪的地址按「全部、常盈利、常亏损、做市、鲸」分成五组，各自给出多空仓位与户数。「鲸」只看仓位大小，与其他标签有重叠，各行不能相加。
  近 1 小时、24 小时的净变化拆成两部分：**加减仓**是这些地址自己买卖（含被强平）；**追踪范围**是新纳入追踪、标签变化、
  太久没刷新而不再计入带来的，说不清时刻的变化也归在这里。两部分之和等于净仓位的变化。数据没攒满整个窗口，或窗口起点服务没在运行时写「未知」，不写 0。
- **清算价位**：磁力、梯度图、哨兵里的档位价都是 250 美元一档的中点，且一定在现价的对应一侧。
- **成本带**：按开仓均价分 1000 美元一档，现价上下 15%。「原班剩仓」对减仓后掉出追踪名单的地址用最后一次的仓位；
  现状不明的占比超过 20% 时不出数。现价那一档的「近 1 小时加减仓」要这一小时一直没断过才显示：
  停机、休眠或断线超过 3 分钟之后，要再连续看满 1 小时。
- **聪明钱标签**：近 30 天已平仓回合 ≥ 10、胜率 ≥ 60%、净盈亏 ≥ 10 万美元、没有被强平过。**实验规则**，没有回测过跟随收益。
- **聪明钱动向**：列表只有最近 40 条、且不早于 72 小时，活跃时可能只覆盖一两个小时，列表上方写明最早一条在多久前。
  同一地址连着几笔时只核对最后一笔，前面几笔的杠杆、整仓均价、强平价写「未查」，动作后仓位按成交推算；「接口未给」只用于查过、但接口没有返回强平价的。
- **大户强平**分两步：仓位减少 ≥ 19%（减少的部分 ≥ 50 万美元）、且强平价落在期间的价格区间附近时先列为疑似，再查这个地址的成交明细；
  明细里被强平方确实是它才算强平。查不到强平标记的按主动平仓处理，不显示、不出事件。
  大仓位常分几步强平，第一步只平 20%，所以同一地址可能连着出现几条，金额不重复。单步不足 50 万美元的看不到。
  显示的时刻是发现的时刻，实际强平更早：平时早几秒到两分钟，查得慢的地址早十分钟以上，休眠或断线之后可能早几小时。
- **迟到的强平与聪明钱动作**：确认时最后一笔成交已经过去超过 30 分钟的（多半是休眠、断线之后才查到），算迟到，只进页面，
  不推送，不计入事后表现，也不占用刚发生的提醒的名额；正文写明实际成交时段。没到 30 分钟、但比发现时刻早 5 分钟以上的强平照常提醒，同样写明实际时段。
  成交时刻只在内存里：确认之后、提醒之前恰好重启的那一条，没有这一行，也不标迟到。重启后的补发会跳过迟到的（日志 `notify_recover_late_skipped`）。
- **估算批次**：某所一小时的 OI 增量排进近 30 天的前 10%、且不低于 OI 的 0.5%，记一个批次；方向由价格与主动净量共同决定，两者相反或缺主动净量时标「方向不明」。
  - 规模写「不少于」：一小时内的对冲开平已经抵消，这是下限。
  - 成本区取该小时内按主动成交量加权的 15%–85% 分位，不是整小时的高低点。
  - 留存、盈亏与状态（止损、止盈、扛单等 12 种）都是推断，**不是真实持仓**；满 72 小时归档。
  - 减仓的小时缺主动买卖量时，分不清平的是哪一边，按各批次剩余量摊到多空两侧，留存标「按 OI 净变化」。
  - OKX 的成交流缺了任何一分钟，这个小时的净量就用交易所公布的小时值，整点后最多等 10 分钟；晚到的补上后自动重算，结果与先到时一样。
    Bybit 没有官方小时值，有买卖量的分钟满 55 分钟才用自己的成交流。
  - 与 P2 的「套单」是同一类信号的两个周期、两套算法，数字对不上是正常的。
- **大户倾向**只有比例：币安「大户」是保证金余额前 20% 的用户，OKX「精英」是持仓价值前 5%，Bybit 只有全体账户。
  三者定义不同，不能直接比大小，所以跨所共识比的是各自相对历史的 z 值。这个群体包含做市与期现套利盘。
- **数据断更**：某所的行情或 OI 超过一小时没更新，就标「数据断更」：在场汇总、对应的小时读数为空，它也不参与清算估算带的合成；
  多空比某一行超过三个周期没更新，标「数据停在几点」，分位、z、派生指标与跨所共识为空。补齐后自动重算，结果与从头算一遍相同。
- **清算估算带**：把 OI 增量当作新开仓，按假设的杠杆分布（短线 25 / 50 / 100 倍，大级别 5–100 倍）推算强平价并累加，价格触及即移除。
  没有校准过，倾向高估；强度只在同一张图内可比。Hyperliquid 不进这个模型。
  - 已扫的带由相邻几档合成：时间是开始扫的时刻，价位是最重的一档，价格到那一档可能晚十来分钟；跨了几个 5 分钟的，下面写扫到几点与整段价位。
    实际强平算整条带，从开始扫到扫完、前后各加 5 分钟；收得不全或含抽样流时写「≥」。
- **校准门槛**：强平数据满 30 天、其中至少 5 个单日振幅超过 3% 的交易日，样本外命中提升 ≥ 1.5 倍且秩相关 ≥ 0.3，才翻成「已校准」并显示金额。
  结论 45 天后过期。P6 起由常驻服务自动尝试，见「[清算估算的自动校准](#清算估算的自动校准)」。
- **全景图**：K 线与「主动净量」用币安永续与现货的 1 分钟数据，每分钟的净量在当分钟高低点之间等额摊分；
  其中一条停更超过 10 分钟就整条剔除、图例写明缺了哪一类，某一列分钟不全（不足 90%）时那一列留空；
  强平泳道用同一个门槛：没收到强平的那一侧留空并画底纹，已收到的金额照画，只是下限；
  「四象限」用三所 5 分钟 ΔOI，配合币安的价格涨跌与主动买卖；强平泳道只含币安与 Bybit，不含 OKX（写这段时约占三所的 37%）；
  「被追踪大户」是真实成交，只含仓位 ≥ 100 万美元的被追踪地址；
  「大额主动成交」先把同一毫秒同方向的成交合成母单再分档，拆单识别不出来，做市对冲会算进去，所以不叫「巨鲸」。
  - 最右边虚线描边的是还没收盘的那根 K 线，只供参考；1 小时视图没有（每根只有 1 分钟）。
  - **加仓均价**：窗口内被追踪地址加仓的平均价位，以及按 Hyperliquid 标记价算处在亏损一侧的金额。只看加仓，**不扣之后的减仓**，
    所以不是当前持仓的成本；断线与停机期间的加仓、冷层地址刚开的第一笔都没有计入，所以加仓量是下限（实测断线与停机少约一成，均价差约 0.1%）；
    某一侧不足 5 户不给。追踪开始得比视图左边界晚时，图例写明从什么时候算起；整项没有时写明原因
    （Hyperliquid 已停用、取不到新鲜的标记价、两侧户数都不足）。
  - **箱体框**：可选 1H、4H、双、关，默认关，数据就是箱体卡的那份；虚线框是已经破位的上一个箱体。
  - 时间轴缩到头以后再往外滚三次，换到更长的周期；价格范围有 ±3 / 5 / 10 / 20 / 35% 五个预设。
- **强平方向**：币安 `SELL` = 多头被平，Bybit `Buy` = 多头被平（两家相反），OKX 看持仓方向。三家都用真实报文核对过，见联调记录。
- **现价**：`hl_positions` 用 Hyperliquid 标记价，`cex_positions` 与 `liq_est` 用币安永续最近一根已收盘 1 分钟 K 线的收盘价，
  全景图的现价线用 P1 的实时价。来源不同，数值会有小差别。

### P3 集成联调记录（2026-12-23，本机，非 Docker）

**样例往返**：真实的中继进程 + `make seed-chain`，六个块全部上报成功，登录后逐块读回都通过契约校验；
体积 5–55KB，六个块里都没有完整地址。

**真实行情、三个进程（`relay`、`market`、`chain`）一起连续跑 2 小时 4 分钟**：

- **额度压低了**：多个任务共用一个出口 IP，所以每分钟 70 权重、任意 60 秒最多 92（默认是 860 与 1060），
  热层 30 个、温层 300 个，新鲜度时限也相应放宽。冷启动用排行榜账户价值最高的 1,500 个地址作种子。
  下面的覆盖率**不代表默认配置**，也不能拿去对照上线观察项。
- **覆盖率**：

  | 分钟 | 10   | 20   | 30   | 40   | 50   | 60   | 70   | 80   | 90   | 100  | 110  | 120  |
  | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- | ---- |
  | %    | 14.9 | 26.9 | 36.7 | 41.4 | 49.1 | 58.4 | 65.3 | 66.9 | 67.6 | 66.0 | 64.1 | 65.2 |

  80 分钟后走平：低额度下复查已知仓位就占满了额度。没到 70%，所以净磁力一直为空，与规则一致。
- **地址**：总库 22,440 个；结束时热 42、温 320、尾 98，其余为冷层；查过 2,637 个，其中 463 个有 BTC 仓位。
- **权重**：平均每分钟 70，60 秒峰值 90，429 为 0 次。低额度下成交触发的刷新每分钟只有 4 次，2 小时丢弃约 2,300 次，由分层轮询兜底。
- **发布**：四个快块每 60 秒一次（最大间隔 60.2 秒），两个慢块每 300 秒一次（最大 361 秒），上报失败 0 次。

  | 块                | 体积（KB） |
  | ----------------- | ---------- |
  | `hl_positions`    | 2–11       |
  | `cex_positions`   | 约 5       |
  | `liq_est`         | 约 14      |
  | `panorama`        | 62–72      |
  | `chain_ladder`    | 1–29       |
  | `chain_sentinels` | 1–22       |

- **资源**：`chain` 内存约 240MB，`market` 约 300MB，`relay` 约 95MB；`chain.db` 从 7MB 涨到 18MB。
- **日志**：没有 error；warning 只有启动时的数据源未就绪与上面说的事件丢弃。SIGTERM 后 5.5 秒退出，数据库完整。

**停机重启两次，又跑了约 59 分钟**（同样是低额度，只把画像的配额调到默认的每分钟 20）：

- 状态全部接上：第二轮覆盖率就回到停机前的水平，回补分片全部跳过，排行榜得到「未变化」，整点读数没有被覆盖或重复写。
- 第一次拿到真实画像：一个做市账户翻了 7 页、共 13,166 条成交，花掉约 800 权重；另一个账户 207 条，花掉约 31。
- **发现并修掉一个问题**：画像翻页花的权重原来不受配额约束，那 11 分钟里热层、温层和成交刷新几乎一次都没轮到，
  覆盖率从 60% 掉到 34%。现在画像在桶里没有富余时严格按配额放行；修好后重跑，各类别照常拿到配额，覆盖率不再下跌。
- 第一次真实的强平排查：一个地址的多头在强平价附近消失，查成交明细后判定不是强平，不上报。

**独立核对**（另写脚本，不调用项目里的计算代码）：

- 3 个被追踪地址现查接口：仓位、均价、杠杆全部一致，强平价最大差 0.006%。
- 2 个估算批次（币安多头、OKX 空头）：方向、规模、成本区间、高低点、留存、基线最大差 0.006%。
- 全景图六个视图的 K 线对行情库逐根一致，主动净量各列之和等于 CVD；1 小时大户足迹逐格一致；大户清算图逐档一致。

**自动回补与回放**：

- 回补 95.8 秒取回约 6.4 万个点，0 失败；再次启动时全部跳过。
- 权重预算的合成回放（24 小时）：任意 60 秒峰值 1043（上限 1060），平均每分钟 767。这是模拟，不是真实跑满。
- 排行榜文件约 4.9 万行，5.6 秒读完，峰值内存 112MB。
- 估算批次回放（30 天，720 小时；下表是评审修复之后重跑的结果）：

  | 场所  | 基线 BTC（占 OI） | 批次 | 同时在场中位 | 方向不明占比 | 留存 6 / 24 / 72 小时 |
  | ----- | ----------------- | ---- | ------------ | ------------ | --------------------- |
  | 币安  | 951（0.82%）      | 15   | 2            | 15.6%        | 87% / 65% / 18%       |
  | Bybit | 519（1.58%）      | 14   | 2            | 93.1%        | 89% / 3% / 0%         |
  | OKX   | 432（1.35%）      | 14   | 3            | 16.2%        | 97% / 44% / 10%       |

  Bybit 的接口没有历史主动买卖量，方向基本判不出来；`market` 的成交流积累起来以后才会改善。
- 前缀性质（同一份真实数据，把两个库物理截断到 4 个时刻）：三所批次与清算模型的状态都与全量回放在该时刻的状态逐字节相同；
  一次喂完、逐小时、随机分批并经存取往返三种喂法结果相同。
- **强平方向核对**（首批真实报文）：币安 `SELL` 217 笔、`BUY` 164 笔，方向与同期价格走势全部相符，数量取累计成交量；
  Bybit `Buy` 41 笔、`Sell` 41 笔，与币安的语义相反，同样全部相符。
- **清算估算带校准**：工具能跑，结论是「未校准」——行情库里的强平数据不足一天。

**前端**：Playwright 28 条全部通过（22 条旧用例 + 6 条新用例）；全景图最坏样例连续缩放拖动，单帧 P95 16.8 毫秒，
整图重绘最大 4.7 毫秒（开发机、Chrome）。

### P3 未核实项

条款与外部接口：

- 币安、Bybit、Hyperliquid 的数据再分发条款没有核实；OKX 的协议禁止未经书面同意向第三方展示。
- Hyperliquid：限流的统计方式、持续触发 429 后会不会封 IP、`userFills` 按返回条数附加的权重（按每 20 条加 1 估算）都没有官方数值；
  用户级订阅没有试过满 10 个地址；排行榜文件没有任何文档。
- 币安 `sumOpenInterest` 与 OKX `oiCcy` 是单边还是双边，没有文档写明，按单边处理（`cex_v1.json` 的 `oi_side_factor` 可改）。
- 币安维持保证金率 0.40% 只有二手来源（官方接口要密钥）。
- OKX 强平单的 REST 接口已从官方文档页下架但仍可用，限流数值未知，随时可能停。
- 冷启动种子：转换脚本与导入都没有用真实文件跑过，列名取自数据集页面。

真实数据上核对到什么程度：

- 标签与强平判定已经有真实案例（2026-12-24，本机）：画像 695 个，其中常盈利 43、常亏损 122、做市 103、中性 427；
  疑似强平里确认 9 起、否定 14 起。没有逐个人工复核。
- 动向夹具里的期望值还没有人工逐条核对过（规格第 14 节要求核对一次）。
- 默认的 860 权重 / 分只在本机真实跑过 9 分钟（2026-12-24）：平均每分钟 872，任意 60 秒最高 1048，没有触发 429，
  覆盖率从 29% 升到 63%。随后连续跑了约 7.5 小时：没有触发 429，覆盖率 85.6%。之后跑满过 24 小时，429 仍为 0 次；连续 72 小时还没有测。
- 校准工具只在合成数据上还原过预设的权重。

部署与运行：

- 容器里只读打开正在写的行情库、探活、停止、数据卷权限、固定地址与白名单，以及备份与恢复，已在 2026-12-24 实测，见「[部署验证记录](#部署验证记录2026-12-24本机-docker-desktop)」。
- 运行超过 8 小时之后的内存、`chain.db` 体积、WebSocket 反复重连、过期数据清理。
- 链上哨兵没有向任何真实推送渠道发过消息。
- 前端没有在真机触屏与读屏软件上看过；Firefox 与 WebKit（Safari 用的内核）只在自动化测试里跑过，见「[多浏览器端到端](#多浏览器端到端)」。
- 本机没有 shellcheck，运维脚本在本机只做了语法检查与黑盒测试（P6 起 GitHub 上的检查会用它）。

### P3 上线观察项

下面这些要长时间运行才能判断。已填的是 2026-12-24 在本机（非 Docker、中途有重启）看到的，不能当成服务器上的结论；上线后请逐条补到右列：

| 观察项                                               | 期望（自定基线）                           | 怎么看                                                        | 实测 |
| ---------------------------------------------------- | ------------------------------------------ | ------------------------------------------------------------- | ---- |
| 启动 24 小时内的覆盖率                               | ≥ 70%                                      | 下面第一条查询                                                | 本机首小时约 62%–79%，之后在 70% 以上 |
| 稳态覆盖率                                           | ≥ 85%                                      | 同上，连续记 72 小时；各层地址数用第二条查询                  | 本机 85%–87%；连续 72 小时待测 |
| 稳态 24 小时的 429 次数                              | 0                                          | `dc exec chain python -m chain budget-report --hours 24`      | 本机 0 |
| 权重占用                                             | 按小时平均 ≤ 服务端额度（1200 / 分）的 75%，任意 60 秒 ≤ 1060 | 同上                                                          | 本机约 24 小时：平均每分钟 697，最忙的一小时平均 811（约 68%），任意 60 秒最高 1058；部署机待测 |
| 热层最旧状态（P95）                                  | ≤ 3 分钟                                   | 第三条查询，隔一分钟采一次、采够一天                          | 待测 |
| 只读挂载行情库                                       | `market.db` 健康项一直正常                 | 页头的数据源健康；重启 `market` 后能否自动恢复                | 待测 |
| 清算估算带校准                                       | 强平数据满 30 天后自动通过                 | 卡片上的进度；日志 `liq_calibration_tried` 里的提升与相关     | 待测 |
| `chain.db` 体积与内存                                | 没有基线，先记录                           | 数据卷大小、`docker stats`                                    | 瘦身之前本机约一天 774 MB；瘦身后的体积与内存待测 |
| 每日备份                                             | 四个库都成功                               | 备份命令的退出码与日志                                        | 待测 |
| 真实推送                                             | 每个事件每渠道只到一次                     | 群里的消息对照页面哨兵流                                      | 待测 |

```bash
# 每小时的覆盖率与被追踪户数（最近 72 小时）
dc exec chain sqlite3 -readonly -header /data/chain.db \
  "SELECT datetime(ts_ms / 3600000 * 3600, 'unixepoch') AS hour_utc, round(avg(coverage_pct), 1) AS pct, max(tracked_n) AS tracked
   FROM hl_agg_samples WHERE symbol = 'BTC' GROUP BY 1 ORDER BY 1 DESC LIMIT 72"
# 各层地址数
dc exec chain sqlite3 -readonly -header /data/chain.db "SELECT tier, count(*) AS n FROM hl_addresses GROUP BY tier"
# 热层里最旧的一份状态距今多少秒
dc exec chain sqlite3 -readonly /data/chain.db \
  "SELECT strftime('%s', 'now') - min(last_ok_ms) / 1000 FROM hl_addresses WHERE tier = 'hot'"
```

覆盖率长期达不到时有三条路：加第二个出口 IP、启用种子、外购数据。选哪条由你定。

### P3 已知限制

- **只做 BTC**：换标的能启动，但门槛都是按 BTC 定的。
- **覆盖率到不了 100%**：小于 5 万美元的仓位不常规轮询，没有成交、也不在榜单上的地址发现不了。
- **热层不是逐分钟全量**：额度不够。做法是地址一有成交就重查，另加 2 分钟兜底。热层自己的配额够约 450 个地址，
  再多要靠其他类别没用完的额度；额度全满时仍会赶不上新鲜度。
- **Bybit 的批次方向多半是「不明」**：没有历史主动买卖量可用，只能靠 `market` 的成交流慢慢积累。
- **清算估算带的 5 倍档很难校准**：强平价离现价约 20%，30 天里很少被触及。
- **聪明钱的标签会变**：每 24 小时刷新，窗口滑动后同一地址可能掉标签；带「常盈利」「常亏损」标签的，空仓时也照样刷新。休眠过或排队的多，会更久才轮到，
  看日志 `hl_profile_queue_replaced`：`tagged_due` 是带标签而超期的有几个，`oldest_h` 是排队的里面最旧一份有多少小时。做市类账户成交太多，明细接口只给最近一万条，首次画像很难判成做市。
- **停机超过 30 分钟，期间的变化不补报**：哨兵靠「上一轮与这一轮的差别」触发。30 分钟以内的，重启后会接着比、补报一次；更久的只当新的起点。
- **刚从备份恢复的行情库，要先启动一次 `market` 才能只读打开**：P6 起正常停下会留着只读打开所需的文件，见「[自恢复与只读打开](#自恢复与只读打开)」。
- **大额成交识别不了拆单与冰山单**，做市对冲会计入。
- **首次画像很慢**：每分钟 20 权重的配额一天是 28,800，而成交多的账户一个就要约 800（规格估的是 50–120）。
  联调时排队的有约 400 个地址，额度紧张时一天做不完；冷启动结束、有富余额度后会快很多。没做完的地址标签为空。
- **「大额主动成交」按 15 分钟聚合**：以前逐笔报，每小时约 14 条，两三个小时就占满哨兵流；用同一段真实成交重算，聚合后约 3 条。
  嫌多就调大 `chain_sentinels_v1.json` 里它的 `min_usd` 或 `window_min`，不要调 `cooldown_s`。这条规则默认不推送。
- **`cex.lots_*` 的整点读数要等批次推进到该整点才写**：最多等 15 分钟，超时的那一所写 null。
  这样写的行，规则版本带 `+lots-at-hour`；更早的旧行约有一半滞后一小时，不回写，做研究时按版本区分。
- **链上哨兵的事后表现**以触发后第一根币安永续 1 分钟 K 线的开盘价为入场价，不用事件自带的价格
  （那是 Hyperliquid 标记价或交易所块里的价格，和用来算涨跌的 K 线不是同一来源）。链上哨兵事件保留 400 天，供它统计。
- **走代理时的连接池**：HTTP 代理在 TLS 握手阶段断开时，`httpcore` 会漏掉一个连接池名额，漏光后只会报 `PoolTimeout`，
  K 线从此不再更新（联调期间 `market` 因此停更过 6 小时）。现在各服务共用的客户端（`netkit.RenewingClient`）在取连接超时，
  或建连失败与中途取消攒到池上限的一半时，会自动换一个新的连接池，日志里记 `http_pool_replaced`（`reason` 写明是哪一种）；
  断网期间出现属正常，网络好的时候持续出现说明代理有问题。
- **梯度图与哨兵流由前端合并**：任一侧没数据时只显示另一侧，不会报错。

### P3 待你确认

先按默认值做了，都能只改配置（第 10 条除外）。第 3、6、9、10 条已按默认值运行，本机数据见上面的观察项：

1. 聪明钱标签的门槛，是否接受先以「实验规则」上线。
2. 清算估算带「校准前只给相对强度」，以及校准门槛的数值。
3. 是否启用持仓快照作冷启动种子（要在页面署名）。
4. 对外提供时是否保留 OKX 来源的数据；其余三家的再分发条款收费前要书面确认。
5. ~~要不要修 P1「全所 OI」的口径~~：2026-12-23 已统一成单边。
6. 热层是否坚持每分钟全量（需要第二个出口 IP）。
7. 大额成交的三档门槛（10 万 / 50 万 / 100 万美元）：**历史不可回补，正式上线前要定**。
8. 币安维持保证金档位由谁提供：你用只读密钥拉一次，或从官网抄录。
9. 覆盖率目标（24 小时 ≥ 70%、稳态 ≥ 85%）是否接受。
10. 是否外购全市场持仓 / 清算数据（默认不买）。
11. 与同机其他任务共用出口 IP 时，对方每分钟只能用约 100 权重，是否接受。
12. 「大户倾向（比例）」这种表述是否接受。

## P4：因子、评分与历史研究

接口约定见 [docs/07-P4-实现规格.md](docs/07-P4-实现规格.md)。P4 在 P1 / P2 的行情服务上加了一层「因子 → 评分 → 事后检验」，
并给中继加了快照回放与管理后台：

- **因子面板与评分**：60 个因子（P6 起按 `factors_v2.json`，之前是 53 个），每 4 小时正式算一格、每小时一格预览，按规则文件合成 −100…+100 的分数。
  现在的 `scorer_v0_1` 是**先验等权**的实验版。P6 用 2020 年以来的历史检验过，**结果不显著**，页面上照此标注。
- **哨兵事后表现**：每类哨兵规则触发之后 1 / 4 / 24 / 72 小时的统计，带样本数与区间；两份哨兵规则文件的现行版本都统计，各记各的。
  链上哨兵的事后表现由链上服务自己统计（`chain_sentinel_stats` 块），页面上合并显示。
- **疑似拐点**：四个模型与条件组合库，连同基准率一起显示。
- **宏观**：纳指代理、链上盈亏与币天销毁、经济日历。
- **研究（`research`）**：一次性的离线任务，单独一个库。回补 2020 年以来的历史、重算面板、做因子与事件研究、定权。不常驻、不发布、没有密钥。
- **快照回放**：中继归档每个块，终端页可以回看当时页面上显示的内容。
- **管理后台**：订阅码、会话、审计、数据健康、规则版本的网页版，只在内网端口上。命令行管理照旧可用。
  P5 起还能改设备上限、标签与备注，恢复误吊销的码；疑似共享会写明原因；数据健康页显示进行中与最近恢复的运维告警、上次备份时间、
  磁盘剩余和用户端请求统计（最近 60 分钟，重启清零）。命令行的改动同样写进审计，来源为命令行。

| 块               | 契约版本             | 发布间隔           | 内容                                         |
| ---------------- | -------------------- | ------------------ | -------------------------------------------- |
| `score`          | `score-1.1`          | 3600 秒            | 正式格与预览格的分数、覆盖率、因子表、口径说明 |
| `sentinel_stats` | `sentinel_stats-1.1` | 900 秒             | 按规则、方向、窗口统计的事后表现             |
| `pivots`         | `pivots-1.2`         | 不变               | 新增疑似拐点的四个模型与组合库               |
| `macro`          | `macro-1.1`          | 不变               | 新增链上条目、日历倒计时、口径小字与署名     |

**分数不是胜率，也不是预测。** 先读下面的「[统计局限](#p4-统计局限)」再用它。

### P4 新命令

P0–P2 的步骤照旧；因子、评分与宏观随 `make market-run` 一起运行，不用另起进程。大写的是 `make` 的参数，写在命令行上，不要写进 `.env.dev`。

| 命令 | 作用 |
| --- | --- |
| `make seed-p4` | 把上表四个块的样例灌进本地中继，不连外网。`make seed` 不含它们，要在它之后单独执行 |
| `make dev-admin` | 起管理后台的开发服务器：`http://localhost:5174/admin/`（先 `make dev-relay`，口令是 `.env.dev` 里的 `RELAY_ADMIN_TOKEN`） |
| `make build-admin` / `test-admin` / `lint-admin` / `e2e-admin` | 管理后台的构建、vitest、tsc + eslint、Playwright。`make test` 与 `make lint` 已包含中间两项 |
| `make research-backfill [P4_SOURCE=bybit] [P4_FROM=] [P4_TO=]` | 回补长历史到研究库（会访问外网）。可以随时中断，重跑从断点继续 |
| `make research-status` | 各序列的覆盖范围与缺口，不联网 |
| `make research-panel P4_TO=<日期> [P4_FROM=] [P4_PANEL=<标识>]` | 用研究库重算长历史因子面板 |
| `make research-study P4_PANEL=<标识> [P4_WINDOWS=24,72]` | 因子研究；窗口必须是 4 小时的整数倍 |
| `make research-study P4_STUDY=events P4_PANEL=<标识> [P4_EVENTS=<文件>] [P4_SPLIT_BY=<因子>]` | 哨兵事件研究 |
| `make research-fit P4_PANEL=<标识> P4_VERSION=scorer_v1_1` | 定权：拟合一份新的评分规则文件。版本名不能与已有的重名（`scorer_v1_0` 已随包自带） |
| `make research-evidence P4_PANEL=<标识> P4_OUT=<文件>` | 把因子与三版评分的历史检验结论写成证据文件，页面上的「长历史检验」读的就是它。只用开发区 |
| `make research-scorer-diff P4_PANEL=<标识> [ARGS="--old … --new …"]` | 两版评分在同一份面板上逐格对比，有任何不同就算失败；换因子集时用来确认线上分数没有变 |
| `make long-replay P4_BARS=<目录> P4_OUT=<目录>` | 用研究库导出的长历史回放结构引擎与哨兵；不发布、不推送、不写库 |
| `make p4-export P4_FROM=<日期> P4_TO=<日期> P4_OUT=<文件>` | 导出线上因子面板给研究库 |
| `make p4-import-baseline P4_FILE=<文件>` | 把研究库算好的标准化基线回灌进行情库，**会写 `market.db`** |
| `make research ARGS="…"` / `make market-p4 ARGS="…"` | 其余子命令的通用入口，原样转给 `python -m research` / `python -m market.p4`（按空格拆参数，路径里不要带空格） |

- 等价的直接写法：`python -m research <backfill | status | export bars | export panel | import p2 | import market-panel | panel build |
  study factors | study events | fit scorer | eval scorer | pivots init> …`、`python -m research.evidence …`、`python -m research.scorer_diff …`、
  `python -m market.p4 <long-replay|replay-diff|export-panel|import-baseline|outcomes-import|rescore> …`，每条都有 `--help`。
  日期按 UTC 解释，`P4_FROM` 不给就取 `RESEARCH_FROM`。退出码 0 成功、1 运行失败、2 参数或配置不对。
- **留出集**：最近 20% 的历史封存不看。读它要自己敲完整命令并加 `--unseal-holdout`，每次开封都会登记、写在报告首页；
  `make` 里故意没有这个开关。事件研究也必须给面板：不给的话留出边界按事件自己的首末时刻切，会用到因子研究还封着的那一段。
- 报告是 JSON，写在 `RESEARCH_DATA_DIR/runs/<run_id>/report.json`。

### P4 文件交换管线

研究库与行情库互不直接读，只交换文件（格式标识 `p4-exchange-1`，带行数与校验和，写了一半或改过的文件会被拒收）。
导出目录与产物目录必须不存在或为空，重跑请换一个目录。一次完整的「长历史 → 新评分规则」：

```bash
make research-backfill                                                   # 1. 回补（全量约一小时）
make research-status                                                     #    看缺口，补齐再往下走
make research ARGS="export bars --to 2026-12-01 --out data/exchange/bars"  # 2. 导出 K 线
make long-replay P4_BARS=data/exchange/bars P4_OUT=data/exchange/p2        # 3. 回放出结构序列与哨兵事件
make research ARGS="import p2 data/exchange/p2"                          # 4. 导回研究库
make research-panel P4_TO=2026-12-01 P4_PANEL=a1                         # 5. 重算因子面板
make research-study P4_PANEL=a1                                          # 6. 因子研究
make research-study P4_STUDY=events P4_PANEL=a1                          #    与事件研究
make research-fit P4_PANEL=a1 P4_VERSION=scorer_v1_1                     # 7. 定权
make research ARGS="eval scorer --panel a1 --rules data/research/runs/<run_id>/scorer_v1_1.json"   # 8. 评估
```

- **面板的终点不要往后挪**：面板从 2020-01-01 开始时，终点晚于约 2026-12-23，按比例切出来的开发区就会越过登记过的终点
  （2025-07-31 12:00 UTC），研究命令会拒绝运行。遇到时换更早的 `P4_TO`，不要为此打开留出集。
- **新版评分先当影子**：`scorer_v1_0` 已经随包自带，设 `MARKET_SCORER_SHADOW=scorer_v1_0` 再重启行情服务就开始并行
  （默认不开）。自己新拟合的，先把第 7 步写出的文件放进 `packages/quant/src/quant/rules/` 并重建镜像。
  影子只计算、落库、对照，不影响线上分数。换成线上版本（`MARKET_SCORER_LIVE`）由人决定。
  扣掉留出集后不足 730 天时 `fit` 直接拒绝；入选因子太少时只出报告、不写规则文件，原因在报告里。
- **回灌基线**（可选，让新库更早有标准化值）：

  ```bash
  make research ARGS="export panel --panel a1 --seedable --out data/exchange/baseline.jsonl"
  make p4-import-baseline P4_FILE=data/exchange/baseline.jsonl
  ```

  面板的因子集版本要与服务当前用的一致，否则整份拒收：P6 换了因子集，之前算的面板不能用，要换一个面板标识重跑第 5 步再导出。
  只含 32 个可回灌的因子，只填空格，线上算过的格原样保留。旁边那份说明文件要一起带上，没有它会被拒收。
  回灌会改变之后的线上分数（标准化用的历史变长了），同一格再重算也会和之前不同；最近一次回灌的时刻与文件记在行情库里。
- **线上面板给研究用**：`make p4-export P4_FROM=2026-12-01 P4_TO=2026-12-08 P4_OUT=data/exchange/live.jsonl`，
  再 `make research ARGS="import market-panel data/exchange/live.jsonl"`。
- **核对两条回放**：`make market-p4 ARGS="replay-diff --bars data/exchange/bars --out data/exchange/diff.jsonl"`，
  把行情库的分钟数据与导出的小时数据在重叠区间各放一遍，逐条列出差异与原因。
- **初始组合库**：`make research ARGS="pivots init --panel a1 --out data/exchange/combos.jsonl"`，用长回放的拐点把每周一的组合重估从头补算一遍，
  只用开发区。文件与报告**只供查看，属于样本内**，不会导进行情库；线上的组合库由行情服务每周自己重估。
- **长回放样本的事后表现**：要另外导出、回放一份只到开发区终点的历史，不能用上面第 2、3 步的目录：

  ```bash
  make research ARGS="export bars --to 2025-07-31T12:00 --out data/exchange/bars-dev"
  make long-replay P4_BARS=data/exchange/bars-dev P4_OUT=data/exchange/p2-dev
  make market-p4 ARGS="outcomes-import --events data/exchange/p2-dev/events.jsonl --bars data/exchange/bars-dev"
  ```

  算完整份替换上一批回放样本，**会写 `market.db`**。终点以随包登记的 2025-07-31 12:00 UTC 为准，文件自己写的不算数：
  没写终点、自称的终点更晚、或内容越过它的，整份拒收，原有样本不动（日志 `holdout_seal_refused`）；窗口跨过终点的样本不算。
  页面上它们归「回放」一栏，与线上样本分开，只和自己那段历史的同期基准比。
- **用新规则补算历史分数**：`make market-p4 ARGS="rescore --rules <目录>/scorer_v1_0.json --from 2026-12-01 --to 2026-12-08"`，
  只追加标着「回放」的行，线上算过的分数不动；文件名必须是「版本名.json」。评分卡用虚线画这些分数，并注明是事后补算。
  升级到新因子集之前落库的格没有新因子，会被跳过，所以刚升级时补不出多少。
- 回补前请让 15 分钟与 1 小时的 K 线从同一天开始；15 分钟较晚时，早段的事件没有现价，汇总里的 `limits` 会写明。

**在服务器上跑**：两个容器共用 `/exchange` 卷，上面的 `data/exchange/` 换成 `/exchange/`：

```bash
dc run --rm research python -m research backfill --source all
dc run --rm research                                   # 不带命令就是看覆盖范围
dc run --rm research python -m research panel build --to 2026-12-01 --panel a1   # 结束日期自己定
dc run --rm research python -m research export panel --panel a1 --seedable --out /exchange/baseline.jsonl
dc exec market python -m market.p4 import-baseline --file /exchange/baseline.jsonl
```

`research` 不随 `up -d` 启动，点名执行才会跑。它和行情服务共用出口 IP，回补默认只用各来源公开限额的两成；
有单独出口时填 `RESEARCH_HTTP_PROXY`，没有就不要调高 `RESEARCH_BACKFILL_RATE_SHARE`。
长回放、面板与定权吃 CPU，建议在自己的电脑上跑，只把导出的文件拷来拷去（`dc cp market:/exchange/<文件> .`）。

### P4 部署与运维变更

升级方式见「[更新版本](#更新版本)」。**`ops/.env` 不需要新增任何必填项**，
新变量都有默认值；管理后台默认不启动。

- **中继与行情服务必须同批升级**（那里的命令就是同批）：`pivots` 与 `macro` 的契约版本从 1.0 升到 1.1，写入口按版本号精确匹配，
  先升哪一边都会有一段时间拒收（HTTP 422）。升级窗口里出现几条拒收是预期的，下一轮发布即恢复；`macro` 一小时发布一次，恢复得最慢。
- **共用的 Python 镜像多了一个前端构建阶段**：管理后台的静态文件打在镜像的 `/srv/admin` 里，第一次构建会慢一些、需要访问 npm。
- **新增三个数据卷**：`relay_archive`（归档库，`/archive`）、`research_data`（研究库）、`p4_exchange`（文件交换，`/exchange`）。
- **中继的停止宽限期改为 30 秒**：收尾要把归档队列写完，最坏约 23 秒，平时不到 1 秒。
- **备份**：P4 在行情库里的表已随 `market.db` 备份。归档库体量大、可以丢，默认不备；`BACKUP_ARCHIVE=1` 时每七天带上一份。
  研究库可以重建，不备份。
- **日志**：`dc logs market` 里看 `p4_runtime_built`（启用了哪些来源与任务）与 `p4_part_disabled`（哪一部分没起来、为什么）；
  `dc logs relay` 里看 `archive_*` 与 `admin_*`。

#### 规则文件

规则随镜像打包。改规则有两种做法：改仓库里的文件重建镜像；或者把一整套规则放进 `ops/rules/` 下的一个目录，用 `MARKET_P4_RULES_DIR` 指过去
（做法见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」）。
后者**只读那个目录、不会退回镜像自带的**，下表里的文件都要放进去；缺了哪个，依赖它的部分就停用，服务本身照常启动：

| 文件 | 包内位置 | 缺了会停用 |
| --- | --- | --- |
| `feeds_v1.json` | `services/market/src/market/p4/rules/` | 整个 P4 |
| `factors_v2.json` | `packages/quant/src/quant/rules/` | 因子面板、评分、疑似拐点，以及导出面板与回灌基线的命令 |
| `factors_v1.json` | 同上 | 绑定它的评分版本；现在的线上版本 `scorer_v0_1` 就是 |
| `scorer_<版本>.json` | 同上 | 评分（影子版本的文件缺了只停影子） |
| `evidence_v1.json` | 同上 | 什么都不停，只是页面上的「长历史检验」显示未知 |
| `outcomes_v1.json` | 同上 | 哨兵事后表现 |
| `pivot_models_v1.json` | 同上 | 疑似拐点 |
| `suspect_v1.json` | `services/market/src/market/p4/rules/` | 疑似拐点 |
| `macro_v2.json`、`macro_wiring_v1.json`、`calendar_fallback.json` | `services/market/src/market/p4/macro/rules/` | 宏观 |

规则文件一经上线就不再改内容，改了就换一个版本名：分数落库时记着版本与内容哈希。
研究任务只读包内自带的因子集与底稿，不认 `MARKET_P4_RULES_DIR`。

#### 快照归档与回放

中继把收到的每个块压缩后存进单独的归档库：7 天内全留，7–30 天每 5 分钟一份，再往前每小时一份，超过 365 天删除。
归档写不进时日志里有 `archive_not_writable`（带属主与权限位），其余功能不受影响；改好权限、或直接删掉归档文件，都会自动恢复，不用重启。
归档坏了、慢了都不影响块的接收，只会丢归档。终端页地址带 `?at=<毫秒>` 就是回放；它显示的是**当时页面上的内容**，不是按现在的规则重算的结果。
接口是 `GET /api/history/index` 与 `GET /api/history/<块名>?at=<毫秒>`，都要登录，默认能回看 30 天、每个会话每分钟 600 次。
卡片上标的是内容生成的时刻；看 7 天以前的时刻时，内容最多会早 5 分钟，页面横幅会说明。

本机实测，还没开始抽稀的头几天每天约 47–48 MB（含限频到 5 分钟一份的 `panorama`）。7 天后开始抽稀，**一年后稳定在多少待实测**。

#### 管理后台

默认不启动。它只监听自己的端口，Caddy 没有到它的转发；宿主机上只绑 `127.0.0.1`，从外面要走 SSH 隧道。
来源白名单在登录之前判定，白名单为空时只接受容器内的回环地址，所以第一次要先从日志里读出「中继看到的来源地址」：

1. `openssl rand -hex 32` 生成口令，填进 `ops/.env` 的 `RELAY_ADMIN_TOKEN`（去掉行首的 `#`），`dc up -d`。
   不用后台就保持注释，**不要留空值**：设成空串、占位值或不足 32 个字符，中继会拒绝启动。
2. 在服务器上执行 `curl -i http://127.0.0.1:8082/admin/`，应当得到 403。
3. `dc logs relay | grep admin_source_rejected`，记下日志里的 `peer`。
4. 把它填进 `RELAY_ADMIN_ALLOW_IPS`（单个 IP 或网段，逗号分隔），再 `dc up -d`。填写之后以填的为准，回环地址不再自动放行。
5. 在自己的电脑上执行 `ssh -N -L 8082:127.0.0.1:8082 <用户>@<服务器>`，浏览器打开 `http://localhost:8082/admin/`，用口令登录。

- 登录限速 5 次 / 10 分钟；会话默认 12 小时，只在内存里，中继重启就要重新登录。每个改动类操作都有审计行，审计写不进去时操作会被拒绝。
- 管理会话的 Cookie 没有 `Secure` 标记：经隧道访问的是 `http://localhost`，部分浏览器不在 http 上保存带这个标记的 Cookie。传输由 SSH 加密，不要改成直接对公网开放。
- 经端口映射进来的连接，来源地址通常都一样，白名单挡的是其他容器，挡不住同一台机器上的其他用户；真正的门是口令与 SSH。
- **请用 28.0.0 或更新的 Docker Engine**：官方文档写明，更早的版本里同一二层网络上的其他主机可能访问到映射在 `127.0.0.1` 上的端口。

### P4 新环境变量

全部可选，默认值见 `ops/.env.example` 里的 P4 几段。

| 变量 | 说明 |
| --- | --- |
| `MARKET_P4_ENABLED` | 总开关，默认开。关掉后行情服务的行为与 P2 相同 |
| `MARKET_SCORER_LIVE` / `MARKET_SCORER_SHADOW` | 线上与影子评分的规则文件名（不带 `.json`）。线上默认 `scorer_v0_1`；影子默认空，可填 `scorer_v1_0`，两者不能相同 |
| `MARKET_P4_RULES_DIR` | 规则覆盖目录，见上面的「规则文件」 |
| `MARKET_P4_PANEL_SETTLE_S`、`MARKET_LSRATIO_INTERVAL_S`、`MARKET_CALENDAR_INTERVAL_S` | 整点后多久算面板；多空比与日历的采集周期 |
| `MARKET_MACRO_SOURCES` | 启用的宏观来源：`qqq`、`bitview`、`bea`、`fed`、`bls`，默认前四个。留空等于全部关闭 |
| `MARKET_HTTP_CONTACT` | 运维联系方式，只放进要求自报联系方式的官方数据源的 User-Agent。只写在 `ops/.env` 里 |
| `RESEARCH_FROM`、`RESEARCH_SYMBOL`、`RESEARCH_HTTP_PROXY`、`RESEARCH_BACKFILL_RATE_SHARE` | 回补起点、标的、单独的代理、占公开限额的比例 |
| `RESEARCH_DB_URL`、`RESEARCH_DATA_DIR` | 研究库与报告目录；部署时由 compose 设置，不用填 |
| `RELAY_ADMIN_*`、`RELAY_ARCHIVE_*`、`RELAY_HISTORY_*` | 见 [services/relay/README.md](services/relay/README.md)。`RELAY_ARCHIVE_STEP_OVERRIDES` 留空等于默认，取消限频要写 `panorama=1` |
| `RELAY_ADMIN_PUBLISH_PORT`、`BACKUP_ARCHIVE` | 只在 `ops/` 里用：管理后台在宿主机上的端口、备份是否带上归档库 |

### P4 数据来源与署名

下表是展示给用户的来源。署名文字由规则文件携带、随块下发，页面直接显示，不要删。

| 数据 | 来源 | 署名与许可 |
| --- | --- | --- |
| 链上已实现盈亏、币天销毁 | Bitview | 「链上数据：Bitview (bitview.space)，CC BY 4.0」。必须署名；合计与分位是本站算的 |
| GDP、个人收入与支出（PCE）日程 | 美国经济分析局 | 「日程来源：…」，注明来源机构 |
| 议息会议日程 | 美联储官网 | 同上 |
| CPI、非农、PPI 日程 | 美国劳工统计局 | **默认不启用**：要在 `MARKET_MACRO_SOURCES` 里加 `bls` 并填 `MARKET_HTTP_CONTACT`。不启用时 CPI、非农与 PPI 用内置兜底表；2027 年的 36 个日期已对照官方年度日程原文，页面写明是内置日程和对照的日期，没对照过的行才标「日程未校验」 |
| 纳指代理 | 币安 QQQUSDT 永续，备用 Bybit 同名合约 | 小字写明「非纳斯达克官方行情」，周末与休市时段的读数来自永续盘口；波段卡上「比纳指强 / 弱几个百分点」按对数收益算，与两个涨跌幅直接相减略有出入 |
| 稳定币总市值 | 公开汇总接口 | **许可未确认**：因子 `E_stable_chg_7d` 照算但不计分（`license_cleared=false`） |
| 多空比、K 线、持仓量、费率、DVOL | 币安、Bybit、OKX、Coinbase、Deribit、Hyperliquid 的公开只读接口 | 用于收费产品的再分发条款未核实 |

- **没有接入**：ETF 每日净流（没找到免费且允许向订阅用户展示的来源）、预测市场隐含利率（要书面授权）。相应条目显示「未接入」。
- 端点、限额与口径的核对记录：宏观见 [services/market/src/market/p4/macro/README.md](services/market/src/market/p4/macro/README.md)，
  长历史见 [services/research/src/research/collectors/README.md](services/research/src/research/collectors/README.md)。
- 持仓量一律按单边口径，与「[持仓量统一成单边口径](#持仓量统一成单边口径2026-12-23)」一致。长历史的全市场持仓量用 Bybit 一家代表；
  线上的 `P_oi_chg_4h`、`P_oi_chg_24h`、`P_oi_px_quadrant` 为了与长历史同口径，也只算 Bybit，`P_oi_to_vol` 是 Bybit 持仓 ÷ 币安成交额。
  所以它们会和「全所 OI」卡的合计对不上，因子表里逐个标明。

### P4 统计局限

历史长度决定了最多能看出多小的效果。下面是 95% 置信下能分辨的最小 \|IC\|，以及真实胜率恰为 50% 时观察到的胜率会落在哪里：

| 历史长度 | 4 小时窗口 | 24 小时窗口 | 72 小时窗口 |     | 事件数 | 胜率区间 |
| -------- | ---------- | ----------- | ----------- | --- | ------ | -------- |
| 63 天    | 0.10       | 0.25        | 0.43        |     | 20     | 30%–70%  |
| 2 年     | 0.03       | 0.07        | 0.13        |     | 100    | 40%–60%  |
| 4 年     | 0.02       | 0.05        | 0.09        |     | 400    | 45%–55%  |

单个因子的 IC 常见量级是 0.02–0.08（经验判断，没有用本项目的数据验证）。所以 63 天证明不了什么，20 次事件里「胜率 65%」和抛硬币分不开。

- **`scorer_v0_1` 的权重与方向是预设的；拿历史检验过，不显著**。2020-01 至 2025-07 的长历史上，它对之后 24 小时收益的 IC 只有 0.011
  （\|t\| 0.73，11,875 格，有效样本约 1,979），和 0 分不开；4 小时是 −0.018，72 小时是 0.036，也都不显著。
- **P4 当时的定权没有产出新版本**：24 小时窗口上只有 3 个因子过了准入门槛，最多凑到 60 分，不满 80 分就不写规则文件。
  数字见「[P4 集成联调记录](#p4-集成联调记录2026-12-23本机非-docker)」。
- **P6 换了因子归级规则重新定权，产出了 `scorer_v1_0`，只供影子对照**：`F_cvd_px_gap`、`P_basis_z30`、`V_atr_pct_4h`、`S_div_active` 各 20 分，
  加 20 分沿用预设的小权重因子。24 小时 IC 0.069（t 4.47），但这是**样本内**的数字：权重就是在这段历史上定的，页面上也这样写明。
  有三处站不稳：`V_atr_pct_4h` 刚好压着多重检验的门槛（q 0.0925，门槛 0.10）；`P_basis_z30` 没过这道校正（q 0.18）；
  `S_div_active` 是换了归级规则才入选的，而归级规则是看过一部分结果之后定的。留出集一次都没有打开。
- **展示分级**：样本不足 30 不显示胜率，30–99 标「低置信」，100 及以上才正常显示；胜率旁边一定有样本数与区间。
  同期基准不满 30 个时点只显示个数，「相对同期基准」也不给。
- **疑似拐点目前没有显示出稳定的预测力**：在本机行情库副本（最近约两个月）上，M1 触发 52 次，精度 29%（区间 18%–42%），是基准率的 0.80 倍，
  比基准还低；M2–M4 一个真实样本都没有；240 个条件组合没有一个达到激活门槛。页面照实显示。
  M4 要费率、基差、DVOL 三个条件同时成立，长历史里高点只触发过 6 次、低点 4 次，按现在的定义很难攒够样本。
  长历史（2020-01 至 2025-07）的样本内结果好看一些：M1 高点 115 次、精度 43%（35%–53%），低点 124 次、52%（43%–60%），是基准率的 1.5 与 1.4 倍；
  但规则是看着历史定的；没有拿 2025-07-31 之后的历史去补样本，那会动用留出集。条件组合逐周重估，291 周里只有一个组合激活过（5 周），最后一周一个都没有。两边对不上，以线上累计的样本为准。
- **疑似拐点只数「收盘之后才确认」的拐点**：创新高（新低）的那根 K 线收盘时就被当场确认的，结论当时已经看得见，精度、基准率、重选阈值与组合统计都不计。
  长历史里两个方向各有 33 行属于这一类。早先把它们也算作命中，数字偏高：M1 高点是 54%（1.8 倍）、低点 58%（1.5 倍），
  M3 高点 47%（1.5 倍）；剔除后分别是 43%、52% 与 37%（1.3 倍）。组合库的多重检验把见顶与见底合在一起校正（一周 240 个假设）。
- **定权的显著性门槛偏松**：准入条件是有效样本 ≥ 250 且调整后 \|t\| ≥ 2。模拟里，变化慢的因子在名义 5% 的检验下实际误报约 9%–12%，
  看定权报告时请同时看假设个数与 FDR 结果。
- **影子并行不是证明**：60 天里 24 小时窗口只有约 60 个互不重叠的样本，只能发现实现与口径的问题。
- **回放样本属于样本内**，与线上样本分开展示，不合并。
- **线上与长历史口径不完全相同**：5 个因子标了 `proxy`（费率三个、价值区位置、裸 POC），用它们拟合的权重搬到线上要打折扣。
  2026-12-19 之前行情库里的 DVOL 是日度点，长历史是小时点，相关的分位值两边也不同。
- **留出集开封次数**：报告首页同时写「本份数据 N 次 / 全部数据 M 次」。前者按面板内容计，延长面板之后从 0 重新数；引用时以后者为准。

### P4 集成联调记录（2026-12-23，本机，非 Docker）

研究库从空库开始，行情库用 `data/market.db` 的副本（原库只读）；密钥与口令现场生成，服务只监听回环。

**长历史回补**（2020-01-01 至 2026-12-22，按默认的两成限额，各来源并行）：约 182 万行，最慢的 Hyperliquid 费率 58 分钟，币安 14 分钟，
Coinbase 12 分钟，其余 3 分钟以内。每条 A 级序列自它的可回补起点算起覆盖都在 99% 以上：

| 序列 | 起点 | 覆盖 | 最大缺口 |
| --- | --- | --- | --- |
| 币安永续、OKX 永续、Bybit 永续 K 线 | 2020-01-01（Bybit 2020-03-25） | 100% | — |
| 币安标记价 | 2020-01-01 | 99.999% | 15 分钟 |
| 币安现货、Coinbase 现货 K 线 | 2020-01-01 | 99.94%–99.98% | 5.75 小时 |
| 基差 | 2020-01-01 | 99.94% | 5.75 小时 |
| DVOL | 2021-03-24 | 99.998% | 1 小时 |
| 费率：币安 / Bybit / Hyperliquid | 2020-01-01 / 2020-03-25 / 2023-05-12 | 100% / 100% / 99.99% | 1 小时 |
| 费率：OKX | 2026-09-22 | 100% | 源头只给最近 3 个月 |
| Bybit 持仓量 / 账户多空比 | 2020-07-20 | 99.36% / 99.28% | 359 小时（2020-07-20 至 08-04） |
| 链上两条、稳定币总市值 | 2020-01-01 | 100% | — |
| 纳指代理：币安 / Bybit | 2026-04-06 / 2026-05-07（合约上线日） | 100% | — |

限流表现：Bybit 有 23 次返回 `retCode=10016`（服务端错误），退避重试后全部成功；其余来源没有告警。

**长回放与面板**：回放 244,609 步（15 分钟一步）4 分 51 秒，得到 16,649 条事件、1,349 个拐点；补齐 Hyperliquid 费率前后各跑一次，三个数据文件逐字节相同。
面板 15,289 格 × 53 个因子 3 分 48 秒，其中 12 个因子没有长历史、整列为空。

- **截断检验**：把历史截到 2021-08-13 10:00 重跑，事件、拐点、点序列与全量结果里对应时刻之前的部分逐行相同；
  重建的面板 187,779 个单元格零差异。
- **`replay-diff`**（与行情库重叠的 66 天）：两边各 499 条事件，差异 192 条，全部只在 `context` 字段（分钟与小时数据算出的价值区不同，预期之内）。
  点序列另有 1,596 条不同，原因是行情库 12-19 之前的 DVOL 是日度点（1,583 条）和持仓量来源不同（13 条）。

**研究结果**（开发区 2020-01-01 至 2025-07-28，12,214 个正式格；按 72 小时窗口折算的有效样本约 678；留出集没有打开）：

- **因子研究**，144 个假设，按 BH-FDR 10%：4 小时窗口 11 个通过，24 小时 5 个，72 小时 1 个。效果都很小：

  | 窗口 | 因子 | IC | 调整后 t | 有效样本 |
  | --- | --- | --- | --- | --- |
  | 4 小时 | `S_range_pos_4h` | −0.053 | −4.92 | 8,915 |
  | 4 小时 | `S_mom_24h` | −0.051 | −5.47 | 12,207 |
  | 4 小时 | `F_cvd_px_gap` | +0.046 | 4.79 | 12,088 |
  | 24 小时 | `F_cvd_px_gap` | +0.062 | 3.88 | 2,015 |
  | 24 小时 | `O_dvol_pct` | +0.063 | 3.11 | 1,408 |
  | 72 小时 | `O_dvol_chg_24h` | +0.084 | 3.72 | 514 |

  短线动量与区间位置的方向是**反的**（涨多了之后略偏跌），其中 `S_mom_24h` 在先验版里给的是正方向。没有计入手续费与滑点。
- **事件研究**，80 个假设、12,941 条事件：有胜率的 80 组里，95% 区间整体高于同期基准的有 6 组，整体低于的有 11 组（没有做多重检验校正，
  而且是规则的样本内）。高于基准的全部来自 CVD 背离这一族，例如看多背离之后 24 小时上涨 60.9%（56.5%–65.1%，805 次，同期基准 52.6%）；
  低于基准的多在 1 小时窗口。`divergence_confirmed` 与 `cvd_divergence` 同源，不能当成两份独立证据。
- **定权**，81 个假设、18 折滚动：入选 `F_cvd_px_gap`、`P_basis_z30`（没过 FDR）、`V_atr_pct_4h`，最多凑 60 分，不满 80，
  **没有产出新版本，因此没有影子版本**。影子评分的流程只由单元测试覆盖。
- **初始组合库**：93,690 行逐周统计。数字见「[统计局限](#p4-统计局限)」。

**本地真实起一遍**：中继（开归档与管理端）加 `python -m market run` 跑了 70 分钟，每分钟一轮，没有错误日志。

- `score`、`sentinel_stats`、`pivots-1.1`、`macro-1.1` 与其余七个行情块、四份历史快照全部通过前端的 zod 解析（妖币服务没起，那一块是「暂无数据」）。
  12:00 的正式格分数 −7、覆盖率 61%。
- 表结构版本与既有表不变。`opt.*` 14 点、`ls.*` 24–25 点、`p2.*` 每小时一点，都等于应有点数；没有箱体时箱体相关的点按设计不写。
- 落库的因子用库内数据重算：53 个里 52 个逐值相同，`E_stable_chg_7d` 因源头修订而不同（见「[P4 已知限制](#p4-已知限制)」）；分数重算相同。
- 管理后台：登录、发码、延期、吊销（用户会话随即失效）、审计、退出都走通；跨源写入 403，错误口令 401。
  公开端口上的 `/admin` 只会得到主站首页，写入口端口上是 404；订阅码明文与口令不在日志和审计里。
- SIGTERM：行情服务 6 秒后以 0 退出；中继不到 1 秒退出，归档队列写完，没有丢弃。
- **端到端**：主站 25 条、管理后台 3 条 Playwright 用例全部通过（本机 Chrome）。

### P4 未核实项

- **管理后台经 SSH 隧道访问没有实测**；经容器端口映射访问与来源地址白名单已在 2026-12-24 实测，见「[部署验证记录](#部署验证记录2026-12-24本机-docker-desktop)」。
  只用 Chrome 试过，Firefox 与 Safari 没试。
- **全量回补只在本机、本机的出口 IP 上跑过一次**（结果见上面的联调记录），部署机上与行情服务共用出口时的限流表现未知。
  Deribit 与稳定币接口没有公布限流数值。
- **留出集（2025-07-31 之后）没有打开过**，因子研究、事件研究、定权与初始组合库的数字全部来自开发区，样本外表现未知。
- **官方日程**：劳工统计局带上联系方式后是否放行、页面真实结构都没有见过；兜底表里 2027 年非农、CPI、PPI 的日期对照过官方原文，
  但那份原文不写时刻：36 行里只有 4 行的 08:30（美东）有出处，其余 32 行按同一固定时刻填；
  2027 年末次议息会议的日期各处说法不一；美联储的 `calendar.json` 没有文档，随时可能变。
- **许可**：各交易所行情与稳定币数据用于收费产品的条款没有核实；Bitview 的可用性没有承诺，许可文本上线前要重读一遍。
- **归档抽稀之后的稳定体量**没有量过，现在只有头几天未抽稀的数字。

### P4 上线观察项

这些只有部署后跑一段时间才能判断。逐条把实测结果写回这里，没达到的转成后续任务。

| 观察项 | 怎么看 | 何时 | 结果 |
| --- | --- | --- | --- |
| `opt.*`、`ls.*`、`p2.*` 的实际点数 ≥ 应有点数的 99% | 行情库的点序列表，缺口对照日志 | 连续 7 天 | 待填 |
| 归档库的实际体量 | `dc exec relay ls -l /archive` | 满 7 天 | 待填（本机未抽稀时每天 47–48 MB，头 24 小时 1.1 万份快照） |
| 管理后台看到的来源地址、隧道访问是否正常 | 上面的步骤 2–5 | 部署当天 | 待填 |
| 评分覆盖率何时越过 60% | 评分卡，或 `dc logs market` | 每天 | 本机用已有两个月数据的库：启动时补算的那一格 39%，4 小时后 85%，8 小时后稳定在 89%。全新的库待填 |
| 官方日程页是否放行 | 启用 `bls` 后看数据源健康与日历条目，第一次要人工核对日期 | 启用当天 | 待填 |
| 回补时各来源的限流表现 | `research backfill` 的日志与 `research status` | 部署机首次全量回补 | 待填（本机一次的参考数字见联调记录） |
| 数据源许可的书面确认 | — | 对外收费之前 | 待填 |
| 影子评分并行 ≥ 60 天 | 评分卡的影子对照 | 设了 `MARKET_SCORER_SHADOW` 之后才开始累计 | 待填 |

### P4 已知限制

- **上线初期评分多半显示「数据不足」**：全新库第一格的覆盖率只有 39%；结构序列就位后推算约 55%，仍低于 60% 的门槛，
  要等期权、费率、持仓与纳指几路积累起来，或回灌基线。门槛没有为此调低。稳定币因子不计分，所以覆盖率最高 96%。
- **裸 POC 因子要 12 周的 1 分钟历史**：P6 起默认回补 98 天，补完就有值；把 `MARKET_BACKFILL_DAYS` 调到 91 天以下，可能凑不满 12 个完整周，就要等行情库自己攒够。
- **行情服务停机或电脑休眠跨过整点时，恢复后会补上那几格 `p2.*`**（日志 `structure_feed_filled`），只补当时面板还没落库、也没写过的格，
  用的数据截到那个整点为止。仍会缺的是：从零重建期间的格、主序列 K 线没补齐的格、停机期间没采到的 DVOL 分位，
  以及醒着等满 58 轮（约 58 分钟）仍没恢复好的格；这些只能靠长回放补。
- **宏观块一小时才发布一次**：首次启动时没来得及取完的条目（联调时是两个链上条目）会显示「暂无数据」，最长约一小时，下一次发布就有。
- **长回放里套单类哨兵（`new_trap`、`trap_state`）永远不触发**：长历史里没有一家同时有持仓量与主动买卖量。0 次不等于没有套单。
- **延长面板要整份重建**：同名面板内容变了会拒绝续算，换一个标识重算（2020 年至今约 4 分钟）。`export-panel` 只导当前因子集里的因子，换因子集版本之前先导出。
- **整点前最后一根 15 分钟 K 线缺了任何一分钟，用到现价的因子（基差、动量、均线偏离、ATR 占比等）这一格就为空**，原因写「覆盖不足」：
  残缺 K 线的收盘价可能是十几分钟前的，不拿它当现价。行情库现有约两个月的数据里，币安、OKX、Coinbase 没有这种情况，Bybit 有 1 次。
- **稳定币市值的历史会被源头回头修订**：联调中一小时内就有三天的旧值变了（最多约 0.015%），行情库照新值覆盖。
  所以 `E_stable_chg_7d` 事后重算会和当时落库的值差一点（实测 −0.411 对 −0.417 个百分点），长历史面板里用的也是修订后的数。
  落库的因子值与分数只追加、不会跟着变；这个因子不计分，不影响分数。其余 52 个因子重算逐值相同。
- **2026-12-24 之前落库的 `F_zperp_24h`、`F_zperp_7d`、`F_spot_perp24` 少算了基线最早一小时**，与按整点重算最多差约 5e-4 个标准差；
  之后的已一致，旧的格不回写。
- **P4 的数据源进了数据源健康**：某一路不通时可能触发 `data_health` 哨兵（只进页面事件流，默认不外推）。
- **管理后台的审计表与规则版本表不会自动清理**，量很小。
- **评分卡的近 30 日区间写明格数**：后面写「· N 格」，刚上线时格数很小。4H 箱内位置、箱龄两个因子在没有箱体时写「当前没有箱体，或没有新读数」，不是数据源坏了。

## P5：准确性、提醒与运维补全

规格见 [docs/08-P5-实现规格.md](docs/08-P5-实现规格.md)。这一期不加新页面，改的是数字准不准、该提醒时有没有提醒、出了故障知不知道：

- **基差与合计**：基差要标记价与永续最新价两种算法都算出极端才报，急涨急跌时标记价跟得慢不再误报；持仓量合计写明缺哪几家；现货与合约净买入改成同一时间窗口对比。
- **重要事件不再漏**：哨兵块单独带一份近 24 小时重要事件清单，不会被普通事件挤掉。
- **全站提醒**：登录后在哪个页面都能收到哨兵提醒；新增到价提醒（只在页面开着时工作，最多 20 条，存在本机浏览器里）。
- **宏观数据**：公布前 30 分钟提醒，公布满 15 分钟后总结涨跌幅与成交量；只说行情反应，不写公布的数值。
- **链上**：大额成交按 15 分钟聚合成一条；链上哨兵有了自己的事后表现统计。
- **妖币雷达**：只在进入某个阶段时记一次信号，候选行显示停留多久，阶段表现按 7 / 90 天与多个窗口统计。
- **停机、断网、电脑休眠**：持仓量历史用交易所接口补回来，错过的整点结构因子事后补上；休眠见「[本机常驻](#本机常驻升级与休眠)」。
- **一处坏了不连累别处**：每张卡片单独兜错；数据源断开会标到受影响的卡片上。
- **运维告警**：数据块停更、数据源断开、登录异常、备份过期、磁盘不足，越线与恢复各发一条（见「[运维告警](#运维告警)」）。

### P5 升级须知

**升级时四个服务必须一起换**：写入口按契约版本精确匹配，本期一次升了 `squeeze`、`derivatives`、`ladder`、`sentinels`、`chain_ladder`、
`chain_sentinels` 六块，只换中继或只换某个服务都会被 422 拒收。中继重启后会丢弃磁盘上这六块旧版本的最新值，等下一次发布才恢复
（多数 1 分钟内；妖币页最长约 10 分钟，前提是妖币服务在运行，没运行就一直显示暂无数据）；历史归档不受影响，旧快照照样能回放。

行情服务第一次启动会从零重建结构状态（修订号 `r3` → `r4`，好用上补回来的持仓量历史）：约 1 分钟，历史事件只落库不推送。
从零重建不补跨过的整点，所以别挑整点前后几分钟升级。

用 `MARKET_RULES_PATH` 指向自己改过的规则文件的，要在 `oi` 段补上 `min_hour_minutes`，否则行情服务会拒绝启动。

`SQUEEZE_INTERVAL_S` 在默认限流下只能取 472 到 1800 秒（默认 600 不受影响）：太短一轮扫不完，太长每一轮都算中断、记不下信号，
两种情况妖币雷达都会拒绝启动并在日志里写明可用范围。升级后的第一轮只记各标的当前阶段，不出信号，页面上也暂时没有停留时长。

`chain.db` 的结构从 1 升到 2，旧程序会拒绝打开它：要回滚就先恢复升级前的备份（见「[更新版本](#更新版本)」）。
自备 `chain_sentinels_v1.json` 的，要给 `big_taker_trade` 补上 `window_min` 与 `min_usd`，否则链上服务会拒绝启动。
链上服务升级后，某类数据第一次出现的那一轮不外推哨兵事件；其中大额成交与临近清算档位两类仍会记进页面的事件流。它的事后表现从零累计，每个窗口攒满 30 个样本之前不显示数字。

### P5 本机升级记录（2026-12-25，非 Docker）

照「[本机常驻](#本机常驻升级与休眠)」的步骤把四个常驻服务从 P4 换到 P5，行情服务中断 56 秒。

| 核对内容 | 结果 |
| --- | --- |
| 数据库 | 中继与妖币库的结构从 0 升到 2，链上从 1 升到 2，行情不变；五个库完整性检查通过，与升级前的备份逐表比行数，没有一张表变少（结构状态表按计划清空重建） |
| 持仓量历史 | 币安补 717 个小时点，Bybit 740，OKX 739；币安币本位按规则拒收（与实时值差 3.66%，上限 1%） |
| 结构状态重建 | 等三家持仓量补完才开始，6,565 步、21 秒，没有失败的部分，历史事件没有外推 |
| 新旧快照 | 终端页的实时、升级前与升级后的快照都能打开，30 张卡片没有一张报错；旧快照的重要事件数显示「—」，不是 0。375 像素宽没有横向滚动 |
| 重要事件 | 与库里近 24 小时逐条比对：行情 14 对 14，链上 54 对 54，严重度也一致。只看最近 40 条的话，链上那 54 条里只列得出 22 条 |
| 基差误报 | 用 2026-12-24 06:12 UTC 的真实数值重算：标记价基差 −0.162%（z −5.2），最新价基差只有 −0.053%，不再报极端 |
| 运维告警 | 停掉链上服务 3 分多钟，出一条「数据块停更」；启动回来后出一条「恢复更新」，中间不重复。磁盘只剩 6.9% 也报了一条 |
| 妖币雷达 | 第一轮 4 分 7 秒，两所都成功，70 个候选；按设计不出信号 |
| 登录 | 用临时订阅码登录正常，用完即吊销 |

### P5 容器验证记录（2026-12-25，本机 Docker Desktop）

用一套独立的项目名、端口与数据卷跑，验完全部删除。

| 核对内容 | 结果 |
| --- | --- |
| 镜像 | 两个镜像都能构建，Python 329 MB，前端 89 MB |
| 启动 | 中继、Caddy、行情、链上四个容器都到「健康」，日志里没有错误 |
| 访问 | 首页 200；没登录取数据块 401；用临时订阅码登录后能读到新版本的数据块 |
| 备份 | 备份容器写下的状态文件，中继能读到；妖币库还没建出来时报「备份失败」，建好后再备份成功 |
| 妖币雷达 | 把代理指向一个不存在的地址，两所都连不上，健康检查如实返回失败 |
| 访客地址 | 从本机访问时报「拿不到真实访客地址」，这是 macOS 上 Docker Desktop 的已知情况 |

### P5 未核实项

- **真的合上盖子睡一夜**：休眠后的补算用随机生成的 128 个夜晚回放过（534 个轮到过的正式格，没有一格丢面板、丢分数或缺结构因子）。
  真机上实测过两次合盖，一次 37 分钟、一次 2 小时 23 分，见「[P6 本机升级记录](#p6-本机升级记录2026-12-25非-docker)」；整夜的，以及睡着时跨过正式评分整点的，还没有。
- **妖币雷达的容器**：P5 时没有在容器里跑过真实扫描；P6 已补跑，见「[P6 容器验证记录](#p6-容器验证记录2026-12-25本机-docker-desktop)」。
- **系统通知与提示音**：只在自动化测试的浏览器里验过，没有在日常用的浏览器里收过真的通知。Firefox 与 WebKit 在 P6 补了自动化测试，真机仍没有测。
- **运维告警的推送渠道**：本机没有配置渠道，上面的告警只写了日志；发到 Telegram、飞书等的格式与签名只有离线测试。
- **妖币页的旧快照**：v0.2 时期的榜单已在 P6 的页面里打开核对过；更早（P5 之前）的没有归档，新旧兼容只有自动化测试覆盖。

### P5 已知限制

- **休眠期间的强平、Bybit / OKX 的逐分钟主动买卖量等补不回来**（P6 起 Coinbase 的会补），完整清单见「[本机常驻](#本机常驻升级与休眠)」。
- **合着盖子的夜里，回补要拖过几轮才跑完时**，补算最多等它 10 分钟，这几格的 5 个持仓量因子可能为空，其中计分的只有 `P_oi_px_quadrant`（权重 4）。
- **币安断线正好跨过正式整点时**，评分会晚到约 58 分钟，到时按手上的数据算，不再回头改。
- **妖币雷达醒来后的下一轮**最长可能要等 10 分钟；连续停用超过 8 天，中间那些窗口的事后表现不补。
- **`python -m squeeze once` 在两所都连不上时退出码是 1**（以前是 0）。

## P6：准确性、历史证据与自动化检查

规格见 [docs/09-P6-实现规格.md](docs/09-P6-实现规格.md)。这一期不加新页面，做三件事：把缺的数据补齐、让分数和提醒说得清依据、把检查做成一条命令：

- **行情采集**：Coinbase 断线缺的分钟从公开逐笔成交补回；OKX 缺分钟时改用官方小时值；期权链与现货订单簿每小时留一份原件。见「[行情采集](#行情采集)」。
- **评分的历史证据**：因子表多一列「长历史检验」，写明这个因子拿 2020 年以来的历史检验过、结果如何；影子版本与线上版本并排对照。见「[评分与历史证据](#评分与历史证据)」。
- **哨兵**：急涨急跌会写明放量还是缩量，强平放量会写明被平的主要是多头还是空头（触发条件没变）；
  新增链上亏损、稳定币变动两条宏观提醒，和一条链上提醒（聪明钱加减仓）。链上事件也附上当时的箱体状态，短暂重启不再漏报，
  还可以拿归档回放，见「[链上哨兵：上下文、重启补报与回放](#链上哨兵上下文重启补报与回放)」。
- **结构引擎**：四处有争议的算法做成开关，默认不变，附一条拿历史逐档对照的命令，见「[结构口径开关与对照](#结构口径开关与对照)」。
  历史回放能放基差、强平与期权痛点；每个已确认拐点写明确认那一刻的盘面，见「[历史回放与拐点确认时的盘面](#历史回放与拐点确认时的盘面)」。
- **妖币雷达 v0.3**：两所合并前先比价，价差过大的单独列出；每条信号与同期 BTC、同所平均比较；打分输入留存下来，可以离线换规则重算。见「[妖币雷达 v0.3](#妖币雷达-v03)」。
- **链上与全景图**：已追踪的地址分五组对照多空，并列出近 1 小时、24 小时的净变化；全景图画出还没收盘的 K 线、加仓均价，箱体可选周期。口径见「[P3 数据口径说明](#p3-数据口径说明)」。
  清算估算改为[自动校准](#清算估算的自动校准)；链上库瘦身到原来的约三分之一，见「[链上库的体积](#链上库的体积)」。
- **提醒与手机**：妖币进入某个阶段可以提醒；指标说明在手机上点一下就能看；通知改由后台脚本弹，手机浏览器也能用。见「[妖币提醒与手机通知](#妖币提醒与手机通知)」。
- **挂单墙**写明这次实际看到的价格范围；**持仓归因**的币本位按张数算，涨价不再被当成平仓。
- **中继**：登录名额被刷满时，老用户仍有预留名额；读数据块与写入成功的请求默认不打访问日志；自带压测工具。
- **自恢复**：行情、链上、妖币三个服务卡死时会自己退出、由容器拉起；行情与链上停着的时候，对方仍能从只读挂载读到停下前的数据。
  见「[自恢复与只读打开](#自恢复与只读打开)」。
- **自动化检查**：`make verify` 一条命令跑完静态检查与测试，推送前有泄漏检查，GitHub Actions 跑同一份脚本。见「[测试与检查](#测试与检查)」。
  端到端可以换到 Firefox、WebKit 与手机尺寸跑，见「[多浏览器端到端](#多浏览器端到端)」。

### P6 升级须知

**四个服务要同批升级，先备份。** 写入口按契约版本精确匹配，只换其中一个，版本对不上的块会被拒收（HTTP 422）。
步骤照「[更新版本](#更新版本)」（Docker）或「[本机常驻](#本机常驻升级与休眠)」。一定要重建镜像：行情容器多了一个只读挂载点。Docker 部署要 Compose 2.24 或更新，先用 `docker compose version` 看一眼。

**动手之前先看磁盘**：链上库升级时要重写一遍。库所在的磁盘，**做完备份之后**还要空出现有 `chain.db` 大小的 1.3 倍，且不少于 1.2 GB。
库每天在长，按升级当天的大小算：

```bash
ls -lh data/chain.db; df -h data                             # 本机
dc exec chain ls -lh /data/chain.db; dc exec chain df -h /data   # Docker
```

这次升版的块有十个：

| 块 | 版本 | 块 | 版本 |
| --- | --- | --- | --- |
| `range` | 1.0 → 1.1 | `liq_est` | 1.0 → 1.1 |
| `pivots` | 1.1 → 1.2 | `squeeze` | 1.1 → 1.2 |
| `derivatives` | 1.1 → 1.2 | `score` | 1.0 → 1.1 |
| `panorama` | 1.0 → 1.1 | `sentinel_stats` | 1.0 → 1.1 |
| `hl_positions` | 1.0 → 1.1 | `chain_sentinel_stats` | 1.0 → 1.1 |

中继第一次启动会丢弃磁盘上这十个块的旧版本，每块记一条 `block_file_invalid`（级别是 error），等下一次发布就恢复，不用处理：多数几分钟内，妖币页最长约 10 分钟。

库结构在第一次启动时自动升级：

| 库 | 版本 | 加了什么 | 旧程序还能打开吗 |
| --- | --- | --- | --- |
| `market.db` | 3 → 4 | Coinbase 回补与 OKX 小时值的表 | 不能，拒绝启动 |
| `squeeze.db` | 2 → 3 | 打分输入、每轮价格、同期基准 | 不能，拒绝启动 |
| `relay.db` | 2 → 3 | 登录记录的索引 | 能，只打一条告警 |
| `chain.db` | 2 → 3 | 成交明细换成省地方的存法，文件约为原来的三分之一 | 不能，拒绝启动 |
| `market_raw.db` | 新建，1 | 期权链与订单簿的原始归档 | 旧程序不读它 |

- **升级是单向的**。要回滚，只能用升级前的备份恢复 `market.db`、`squeeze.db` 与 `chain.db`，备份之后的数据会丢。
- `market.db` 升级时别的进程还开着它就会拒绝启动（日志 `db_upgrade_blocked`）：先停掉链上服务与其他正在读它的命令。
  Docker 部署在「更新版本」那段命令的 `dc up -d --no-build` 之前先执行 `dc stop market chain`。启动后仍看到这条日志，就 `dc stop chain`，
  等行情服务记下 `db_migrated`，再 `dc start chain`。
- `chain.db` 升级要独占整个库：**先停掉旧的链上服务**，也别和备份撞在一起。本机升级实测 6.4 秒（942 MB 的库，之前在副本上试过 7–21 秒），容器里用同一份库实测 19 秒。日志依次是：

  | 日志 | 意思 |
  | --- | --- |
  | `fills_v3_check` | 正在检查，写着需要多少磁盘余量、现有多少 |
  | `chain_db_migrated`、`fills_v3_moved` | 版本号升到 3，明细搬完 |
  | `chain_db_reclaimed` | 空出来的地方已还给系统，文件变小 |
  | `chain_db_reclaim_postponed` | 数据没问题，只是文件暂时没变小，下次启动再试 |
  | `fills_v3_refused` | 没有升级，库一点没改，服务退出。`reason=disk` 是余量不够，报错里写着还差多少；`reason=busy` 是还有进程开着它，停掉再启动 |

  搬到一半断电或被停掉也不要紧，再启动会接着搬。想核对有没有丢数据，升级前后各数一次明细，升级后不应变少
  （要在启动后半小时内数，之后会开始折叠旧明细）：`sqlite3 data/chain.db "SELECT count(*) FROM hl_fills"`；
  Docker 用 `dc exec chain sqlite3 -readonly /data/chain.db "SELECT count(*) FROM hl_fills"`。
- **升级后第一次每日备份多半会报 `db.shrunk`（`name=chain`）**，配了运维告警的也会收到一条。这是瘦身后的正常现象：
  压缩后的备份从约 334 MB 变成约 115 MB（副本实测）。先确认升级后半小时内核对过行数，再照日志里 `hint` 给的命令删掉当天目录里的 `chain.shrunk` 标记，
  以后就以新的大小为准。不删的话每天都会报，升级前那天的备份也会一直占着地方。
  错过了那半小时就别再数 `hl_fills`：折叠后必然变少（真实库副本少 16%）。改用升级日志 `fills_v3_moved` 里的 `rows` 与升级前的行数比，中途断过的把几条加起来。
- **自己改过规则文件的**，升级前先补齐，否则服务拒绝启动或停用对应部分：
  - `hl_universe_v1.json`：`retention_days` 里补 `"fills_mm_detail": 7`；
  - `sentinels_v1.json`：`price_spike` 与 `liq_burst` 的新参数；
  - `macro_sentinels_v1.json`：现在必须是四条规则；
  - `chain_sentinels_v1.json`：新增 `hl_smart_adjust`；
  - `MARKET_P4_RULES_DIR` 指向的目录：补 `factors_v2.json` 与 `evidence_v1.json`；
  - `SQUEEZE_RULES_PATH` 指向旧规则的：缺比价门槛，服务能启动但不比价（日志 `dual_price_check_off`）。
- 哨兵与妖币雷达的规则换了版本，**事后表现与阶段表现从零累计**，攒满样本之前不显示数字。
- 行情服务第一次启动先核对并补齐最近 63 天的历史，再丢掉旧的结构状态从零重建（修订号 `r4` → `r6`，副本实测 40–100 秒）。
  箱体与破位的结果不变；以前因为缺几分钟买卖量而跳过的 Bybit / OKX 套单，会按新口径补判出来。
  重建完之前，箱体与拐点两张卡显示「暂无数据」，现价、衍生品等照常更新。更早的到 98 天为止在后台补，补完后再重建一次。
  重建出的历史事件只落库、不推送。
- 链上服务升级后的第一次启动没有上一轮可比，停机期间的变化不补报；从下一次重启起才会补。
- **OKX 的估算批次会一次性变化**（`cex-rules-v3`；v2 可能吃进交易所还没收全的小时值，换版后重算）：缺分钟的小时改用官方小时值，批次从 31 天历史重算，留存、在场仓位与个别置信度会变，不是行情变化。
  放了自己的 `cex_v1.json` 的，把里面的 `rule_version` 一并改掉，否则旧状态不会重算。
- 变量文件里写了名字却留空的行，现在按默认值处理，以前有些会报错。不想用默认值就填上，例外见「[环境变量](#环境变量)」。
- **大户强平的门槛改了**（`hl-calc-rules-v2`，从减少 50% 降到 19%，之前分步强平全都漏报）。升级后约 25 小时里，
  因子 `P_hl_smart_chg` 与 `P_hl_whale_chg` 没有数：它们要和 24 小时前比，而换版后的小时读数从零开始攒。
  其余几个链上因子（`P_cex_lots_skew`、`P_hl_magnet` 等）每次换规则版本后约 1–2 小时也会显示「暂无读数」，等到新版本的第一个整点读数为止。这些因子权重都是 0，不影响分数。
- 最近 10 天里妖币信号缺的同期基准，妖币服务会自己补。更早的要手动补一次（可选，会访问外网；中断了可以重跑）：

  ```bash
  make squeeze-benchfill ARGS=--dry-run     # 只数还缺多少，不联网、不写库
  make squeeze-benchfill
  ```

  `--dry-run` 数的是库里全部空着的，其中有些本来就不给（同所不足 10 个、到期时剩不到八成有价格），所以补完后不一定归零。

### P6 新命令

检查类的命令（`verify`、`coverage`、`verify-e2e`、`hooks`、`leak-scan`、`audit`）见「[测试与检查](#测试与检查)」。
下面写着 `ARGS` 的都用它带参数，不知道有哪些参数时用 `ARGS=--help`；路径里不要带空格。

| 命令 | 作用 |
| --- | --- |
| `make squeeze-rescore [ARGS="--rules <文件> --days 30"]` | 用留存的打分输入离线重算，与线上逐值核对；给 `--rules` 就看换一套规则后的变化。只读，服务运行时可用 |
| `make squeeze-benchfill [ARGS=--dry-run]` | 给缺同期基准的信号补上，只填空值；最近 10 天的服务会自己补。要先用新版服务启动过一次 |
| `make market-raw-replay ARGS="--at 2026-12-25T03:00"` | 从原始归档取回某一刻的期权链，重算期权块；加 `--book binance` 或 `--book coinbase` 改看订单簿。只读，时刻按 UTC |
| `make history-replay … [HISTORY_STEP_MIN=5]` | 历史回放多了步长参数，见「[历史回放](#历史回放)」 |
| `make structure-compare ARGS="--bars <目录>"` | 四处结构口径开关逐档回放对照，见「[结构口径开关与对照](#结构口径开关与对照)」。不写库 |
| `make chain-sentinel-replay ARGS="--archive <副本> --chain-db <副本>"` | 用两份库的副本回放链上哨兵，见「[链上哨兵](#链上哨兵上下文重启补报与回放)」 |
| `make macro-release-probe ARGS="--kind nfp"` | 等到下一次公布，每 30 秒问一次官方接口，量出多久能取到新值（`nfp` / `cpi` / `ppi`）。`--once` 只问一次 |
| `make relay-loadtest [ARGS="--levels 100 --hold-s 65 --fetch"]` | 中继压测：自己起一套临时的，不碰正在跑的那套 |
| `make market-soak [ARGS="--slowdown 1"]` | 行情服务长稳跑：造一份 220 天的库离线跑 60 轮，看内存与每轮耗时，见「[行情服务的长稳跑](#行情服务的长稳跑)」 |
| `make research-evidence`、`make research-scorer-diff` | 见「[P4 新命令](#p4-新命令)」 |

部署后在容器里跑，去掉 `make` 直接写模块名，例如 `dc exec squeeze python -m squeeze.rescore`、`dc exec market python -m market.raw_replay --db sqlite:////data/market_raw.db --at 2026-12-25T03:00`
（这条命令不读环境变量里的归档库地址，容器里要用 `--db` 写明）。

### P6 新环境变量

全部可选，都有默认值，写在 `ops/.env`（部署）或 `.env.dev`（本地）。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `RELAY_LOGIN_RESERVED_LIMIT` | `60` | 全局登录名额用满后，留给老用户网段的名额；`0` 不预留 |
| `RELAY_INGEST_ACCESS_LOG` | `false` | 写入口成功的请求要不要打访问日志；失败的一律照打 |
| `RELAY_BLOCKS_ACCESS_LOG` | `false` | 网页读数据块成功的请求（200 与 304）要不要打访问日志；失败的一律照打 |
| `MARKET_WATCHDOG_STALL_S` / `CHAIN_WATCHDOG_STALL_S` | `900` | 主循环多少秒没走完一轮就判定卡死、退出进程；`0` 关闭。见「[自恢复与只读打开](#自恢复与只读打开)」 |
| `SQUEEZE_WATCHDOG_STALL_S` | `3600` | 同上，妖币雷达一轮要几分钟，所以放得更宽 |
| `CHAIN_LIQ_CALIBRATE_INTERVAL_S` | `86400` | 多久自动校准一次清算估算带（秒）；`0` 关闭 |
| `CHAIN_CONTEXT_MAX_AGE_S` | `600` | 链上哨兵附带的箱体状态最多允许旧多少秒；必须为正 |
| `SQUEEZE_INPUTS_INTERVAL_S` | `3600` | 打分输入多久留存一份；`0` 不留 |
| `SQUEEZE_INPUTS_DAYS` | `180` | 打分输入保留多少天 |
| `SQUEEZE_BENCHFILL_INTERVAL_S` | `21600` | 多久补算一次信号缺的同期基准，没有缺的就不联网；`0` 关闭 |
| `MARKET_BACKFILL_DAYS` | `98`（原来 63） | 回补多少天的 1 分钟 K 线；compose 现在会传 |
| `MARKET_COINBASE_BACKFILL_DAYS` | `30` | Coinbase 缺的分钟最多往回补多少天；`0` 关闭 |
| `MARKET_RAW_ARCHIVE_DB_URL` | `sqlite:///data/market_raw.db`，容器里 `sqlite:////data/market_raw.db` | 原始归档写到哪个库；留空不归档 |
| `MARKET_RAW_ARCHIVE_INTERVAL_S` / `MARKET_RAW_ARCHIVE_DAYS` | `3600` / `400` | 每类快照多久存一份、保留多少天 |
| `MARKET_CHAIN_DB_URL` | 空 | 让因子面板只读链上库，算六个链上因子。容器里填 `sqlite:////chain/chain.db`，本地填 `sqlite:///data/chain.db` |

只在 `ops/` 里用的：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `RELAY_MEM_LIMIT`、`SQUEEZE_MEM_LIMIT`、`MARKET_MEM_LIMIT`、`CHAIN_MEM_LIMIT` | `0` | 各容器的内存上限，如 `1g`；`0` 不限。超过时进程被杀掉、再自动重启 |
| `BACKUP_MARKET_RAW` | `0` | `1` 时每七天备份一次原始归档 |
| `BACKUP_AFTER_COMMAND` / `BACKUP_AFTER_TIMEOUT_S` | 空 / `3600` | 备份结束后执行的命令与最长时间，见「[备份](#备份)」 |
| `BACKUP_NETWORK_MODE` | `none` | 备份容器的网络；要往外同步时设 `bridge` |
| `MARKET_RULES_PATH`、`MARKET_STRUCTURE_RULES_PATH`、`MARKET_SENTINEL_RULES_PATH`、`MARKET_MACRO_SENTINEL_RULES_PATH`、`SQUEEZE_RULES_PATH` | 空 | 以前就有，现在 compose 会传进容器，见下一节 |

### 调阈值与按服务的环境变量

部署环境改规则不用重建镜像。把自己的规则文件放进 `ops/rules/`，容器里是只读的 `/rules`：

```bash
cp services/market/src/market/rules/v1.json ops/rules/market.json
# 改数值，同时把 rule_version 换成自己的名字
chmod 644 ops/rules/market.json                  # 容器以 uid 10001 运行，要让它读得到
# 在 ops/.env 里写：MARKET_RULES_PATH=/rules/market.json
dc up -d                                         # 第一次、以及改了环境变量之后
dc restart market                                # 之后只改文件内容，重启就行
```

- 按目录覆盖的两组：`MARKET_P4_RULES_DIR=/rules/p4`（[要的文件都得放齐](#规则文件)）、`CHAIN_RULES_DIR=/rules/chain`（只放要改的那几份）。
- `ops/rules/` 里自己放的文件不进版本库，`git pull` 不会冲突。它们也**不在备份里**，要自己留一份。
- **compose 没有列出的变量**，写进按服务的文件：`ops/.env.market`、`ops/.env.chain`、`ops/.env.squeeze`、`ops/.env.backup`，格式与 `ops/.env` 相同，
  没有就不用建。需要 Docker Compose 2.24 或更新。同一个变量两边都有时，以 `ops/.env` 与 compose 里的为准。改完执行 `dc up -d`，`restart` 不会重读变量。
  中继没有这种文件。

### 行情采集

- **Coinbase 逐笔回补**：后台单独运行，等 K 线第一遍补齐后开始，最近的缺口优先。每一段连同两侧各 2 分钟，先与 1 分钟 K 线逐分钟比成交量，
  差超过 1% 的分钟过半就整段不写、6 小时后再试；附近有实时收到的完整分钟时，买、卖量也分别比一次，合计差超过 1% 同样不写。
  个别分钟对不上照样写入：成交编号连续，说明一笔不少，不准的是交易所自己那根 K 线（偏大偏小都有，重取也不变）；是哪几分钟，看日志 `trade_fill_done` 的 `odd_minutes`。随时可以停，重启后接着补。首次补满 30 天要请求几万次，按本机实测的速度推算约 19 小时。
  因为与 K 线对不上而没写的段**不算数据源不可用**，告警不会响：成交是取全了的，重试多半还是不过。要看是哪些段，查日志 `trade_fill_rejected`，
  或 `market.db` 的 `trade_fill_batches` 表里 `status='rejected'` 的行。`market.trade_fill` 显示不可用只有两种原因：请求连续失败 3 次；补回的成交与实时收到的对不上，说明取数或解析可能有错。
  第二种在那几分钟补上了、重试时对上了、滑出回补天数，或后来有一批足以证明数据源是好的（日志里 `proves_source=true`）之后解除。好坏一变，日志就记一条 `trade_fill_health_changed`，
  写明是哪一步变的、涉及哪几段。
- **OKX 官方小时值**：某个小时缺的分钟超过 5 个时，持仓归因改用交易所公布的小时买卖量（缺得少仍用逐分钟的；链上服务的估算批次更严，缺一分钟就换）；只有最近约 25 小时，写入前要与 K 线成交量对得上（差不超过 1%）；
  刚结束的小时偏少，多半是交易所还没收全（实测有一次过了整点 18 分钟才补全），当作还没公布，10 分钟后再取。链上服务算估算批次时也这样判断。
- **Bybit 没有历史可补**：它不提供主动买卖量的历史接口，停机期间的就是缺了。
- **「0 笔成交」不等于没有成交**：某一分钟收到 0 笔、而 K 线显示有量时，按没有数据处理，不当成净量为 0。晚到的成交会并进原来那一分钟并重写。
  链上服务读行情库算估算批次与全景图时，同样把这种分钟当缺失。
- **漏了一截的分钟**：主机休眠、断网时，断开前最后一分钟可能只收到一部分成交。启动后与每小时会用 1 分钟 K 线核对，
  明显偏少的改标不完整，按没有买卖量处理。只查偏少的；偏多的是交易所那根 K 线自己偏小，不动。
  整段由逐笔回补写入的分钟也不查，成交编号连续，已经是全的。
- **原始归档**：期权链与币安、Coinbase 的现货订单簿每小时各存一份原件，存在单独的 `market_raw.db`。
  这些数据事后取不回来，以后改了算法可以用它重算核对。写不进时只记日志、5 分钟后再试，不影响行情。
- **挂单墙与持仓归因**的新口径见「[P1 数据口径说明](#p1-数据口径说明)」。

### 评分与历史证据

- **线上分数没有变**：线上仍是 `scorer_v0_1`。因子面板换成了 60 个因子的新集合，每个评分版本只取自己绑定的那些；在同一份历史面板上逐格对比过，两边相同。
- **「长历史检验」这一列**拿 2020-01-01 至 2025-07-28 的 12,214 个正式格检验，之后的历史封存着没看。写法有这几种：

  | 显示 | 意思 | 个数 |
  | --- | --- | --- |
  | 支持 | 有关系，方向与预设一致 | 1（`F_cb_premium`） |
  | 有关联 | 有关系，但事先没有给它预设方向 | 8 |
  | 方向相反 | 有关系，但方向与预设**相反** | 6 |
  | 不显著 | 看不出关系 | 24 |
  | 样本不足 | 历史太短，下不了结论 | 18 |
  | 未检验 | 这个因子没有可检验的分值（3 个） | — |
  | 未知 | 这份快照没有带检验结论，比如升级前的旧快照 | — |

  个数按 `evidence_v1.json` 里的 57 个因子、线上版本 `scorer_v0_1` 的方向统计。
- **显著不等于能赚钱**：效果都很小，而且没有计入手续费与滑点。整版评分 `scorer_v0_1` 的检验结果是不显著，
  见「[P4 统计局限](#p4-统计局限)」。
- **影子版本**：设 `MARKET_SCORER_SHADOW=scorer_v1_0` 后，评分卡里两版并排，写明「并行第几天 / 60 天」；已有结果的样本不满 30 个时只给个数、不给收益。
  抽屉里写明每个版本绑定的是哪一套因子。影子版本给没有预设方向的因子配了方向，检验那一列会写「没有预设方向」。
- **哨兵的回放样本**也有了自己那段历史的同期基准。80 组事件检验里，只有「CVD 背离向上」之后 24 小时显著高于基准（多 0.61%）。
- **六个链上因子**（来自 Hyperliquid 持仓与三所估算批次）只展示、权重为 0：历史太短，没法检验。默认不读，要设 `MARKET_CHAIN_DB_URL`。
  读数算到整点后 1 小时才可用，超过 120 分钟记为过期：链上服务停久了会因此没有值，起来后自动恢复。

### 妖币雷达 v0.3

- **比价**：同一代号在两所都上榜时，先按合约倍数换算再比价格，差超过 5%（`dual.max_price_diff_pct`）就不配对、不给「双所共振」标签，
  列在双所比对下方的「未配对」表里。可能是同名不同币，也可能是同一个币因充提暂停等原因两所脱节，程序不分辨是哪一种。
  评分、阶段与信号的口径和 v0.2 相同。
- **缺数据**：某个因子有输入没取到，那一项按 0 分算，页面标「缺 N 项，分数偏低」，展开能看到是哪几项。缺一项就算，不是整个因子都缺才算。
- **同期基准**：每条信号的收益旁写着比同一窗口的 BTC、比同所当时评过分的合约（等权平均）多还是少。同所不足 10 个、到期时剩不到八成有价格、或到期那一刻服务没在运行的，留空不写 0。
  阶段表现里满 30 条样本才比较。
- **离线重算**：打分输入默认每小时留一份、保留 180 天，用 `make squeeze-rescore` 重算。只含当时进入深扫的合约，看不出粗筛规则改动的影响。
- **几个口径**：「本所无现货」只看这家交易所有没有现货，不代表别处没有；OI 变化按美元价值算，含价格涨跌；没列出的结算周期（如 2 小时）不加分；
  两所费率差是单期费率直接相减，结算周期不同时不能直接比；个别合约的指数只取自己的合约价，这时基差恒接近 0，不能说明没有脱节。

### 结构口径开关与对照

四处有争议的算法做成了开关，都在 `structure_v1.json` 里。**默认值就是一直以来的算法**，不动它，箱体、破位与提醒都和以前一样。

| 开关 | 默认 | 打开以后 |
| --- | --- | --- |
| `breakout.track_with_new_box` | `false` | 新箱体成立后不丢下旧破位，跟满 48 小时或被新的破位顶替才结束；箱体卡里另起一组，标题带「前次」 |
| `breakout.count_from_next_bar` | `false` | 到达目标从破位确认的下一根 K 线数起，破位那根自己的影线不算 |
| `range.timeframes.<周期>.max_drift_ratio` | `null` | 成箱窗口首开到尾收的净位移，超过窗口高低差的这个比例（0–1）就算单边走势，不成箱 |
| `divergence.min_gap_bars` | `1` | 背离的两个极值至少隔这么多根 K 线，不能大于 `divergence.lookback` |

**怎么拨**：照「[规则文件与调阈值](#规则文件与调阈值)」复制一份 `structure_v1.json`，改开关，重启行情服务。

- 规则版本会自动加后缀，例如 `structure-rules-v1+new_box+gap_4`，不用手改。版本一变，结构状态会从零重建，补出来的历史事件只落库、不推送；改回默认也一样。
- **哨兵事件上只有哨兵规则的版本，看不出当时的结构口径。** 所以拨开关时要把 `sentinels_v1.json` 的 `rule_version` 也换个名字，
  否则新旧两种口径的事后表现会混在一起算。

**拨之前先看对照**。先准备好长历史（见「[P4 文件交换管线](#p4-文件交换管线)」第 1 步），再导出、对照：

```bash
make research ARGS="export bars --to 2025-07-31T12:00 --out data/exchange/bars-dev"
make structure-compare ARGS="--bars data/exchange/bars-dev --out data/structure-compare.json"
```

- 同一段历史按 13 档各回放一遍：现状一档，两个是非开关各一档，后两个开关各五档。每档只动一处，没有测组合。
- 结果分两节：长历史这一节用来下结论，截止 2025-07-31 12:00 UTC，越过它的导出整份拒收；本机近期数据只作近况，不检验。
  不给 `--bars` 就只列近期，加 `--no-recent` 就只列长历史。
- 默认 3 个进程，每个约占 300 MB 内存，用 `--jobs` 改。长历史这一节实测约 4 分半。
- 只读。行情库还没升级到新版时会拒绝列近期一节，先启动一次新版行情服务，或加 `--no-recent`。

**2026-12-25 跑过一遍，结论是四处都保持默认**：没有一档的差别站得住（多重检验校正后 p 最小约 0.10）。
看上去最有希望的是背离间隔取 2–3 根：背离出现之后的表现好约 0.17–0.19 个百分点，但背离个数少了一半左右，证据不够。

### 历史回放与拐点确认时的盘面

用法见「[历史回放](#历史回放)」。这一期补了三类输入，**库里那段时间有数据才放得出来**：

- **基差**（`basis_extreme`）、**强平**（`liq_burst`）、**期权痛点**（`maxpain_shift`）：按时刻从库里取，不用当前值冒充。
  没有数据的区间写进汇总的 `skipped_ranges`。
- 经济日历、日度宏观与数据源健康仍然没有历史，相关的五条规则恒为跳过。

每个已确认拐点多了一行「确认时」，提醒里也会写。它说明确认那一刻的盘面，**不影响拐点怎么确认**：

| 项 | 怎么算 |
| --- | --- |
| 量能 | 确认那根的成交量 ÷ 此前 30 根同周期 K 线的均量 |
| 永续、现货净买 | 币安的主动买卖差，从极值那根开盘算到确认那根收盘；负数是净卖 |
| 持仓量变化 | 币安、Bybit、OKX 合计，同一段时间；少一所就不给 |
| 强平 | 币安与 Bybit 合计，多头、空头分开，同一段时间；有一所完整分钟不到九成就不给 |
| 费率分位 | 币安资金费率在近 30 天逐小时读数里的位置；近 30 天里要有九成的小时有读数，所以至少约 27 天后才有 |

- 缺哪一项就不列哪一项；七个数都没有时整行不出现。周线的旧拐点早于 1 分钟历史，目前只有量能。
- 刚确认的一刻钟内会随晚到的数据补齐，之后不再改。提醒发出去就不改了，最后一两分钟的数可能与页面略有出入。
- 重启后由库里的数据重算。原始数据过了保留期或事后回补过，旧拐点的数可能变空或变化。

### 链上哨兵：上下文、重启补报与回放

**箱体状态**：链上事件现在也附一句当时的 4H 箱体或破位状态，和行情侧的事件一样。这句话由行情服务每轮写进自己的库，链上服务读来用：

- 行情服务没开、或那句话超过 `CHAIN_CONTEXT_MAX_AGE_S`（600 秒）没更新时不附，页面写「触发时没有附上箱体状态」。提醒照常触发。
- 排查看日志 `market_context_status`：`ok` 正常，`empty` 是行情侧当时说不出来，`stale` 是太旧，`missing` 是没读到。
- 关掉行情服务的 P4 部分，就没有这句话。

**重启补报**：停机不超过 30 分钟，重启后会拿停机前那一轮接着比，把期间的变化补报一次，写明「重启后发现：与重启前 … 那一轮对比得出，实际变化可能更早」。
停机更久、哨兵规则换了版本、或系统时钟往回拨过，只当新的起点，不补报（日志 `sentinel_resumed` / `sentinel_resume_none`）。

**回放**：用中继归档里当时的数据块重跑一遍链上哨兵，与线上记下的事件逐条对照，不发布、不推送。**只给副本**：

```bash
tmp=$(mktemp -d)
sqlite3 data/relay_archive.db ".backup '$tmp/archive.db'"
sqlite3 data/chain.db ".backup '$tmp/chain.db'"
make chain-sentinel-replay ARGS="--archive $tmp/archive.db --chain-db $tmp/chain.db --out $tmp/report.json"
```

- 可选 `--from`、`--to`（写成 `2026-12-24T08:00`，按 UTC）只放一段；`--rules <文件>` 再用另一份哨兵规则并排跑一遍，看阈值改了会怎样，
  那份文件要含全部规则，在现有文件的副本上改数值最省事。
- 线上库所在目录里的文件会被拒绝。同一份副本跑两次，结果逐字节相同。用完删掉 `$tmp`。
- 每条对不上的事件都写明原因（规则版本不同、每小时上限、线上刚重启等）；查不出依据的写「没能归因」，不硬猜。
- 四处与线上不同：箱体状态那句不回放；大额成交可能早报几分钟；强平的实际成交时刻不在副本里，回放不写实际时段、也不标迟到
  （同一件事仍配成一条差异，原因代号 `fill_time`）；归档 7 天以前每 5 分钟才有一份、30 天以前每小时一份，
  每小时一份的那段看不出「变化」类规则的表现。

### 清算估算的自动校准

链上服务每天自己试一次校准（`CHAIN_LIQ_CALIBRATE_INTERVAL_S`，`0` 关闭），不用再手动跑：

- 启动约 10 分钟后第一次检查。样本不够时只更新进度，卡片显示「已积累 N / 30 天实际强平数据，其中大波动日 N / 5 天」（日志 `liq_calibration_waiting`）。
- 够了才拟合（日志 `liq_calibration_tried`）。**门槛没有放宽**，见「[P3 数据口径说明](#p3-数据口径说明)」的「校准门槛」。
  通过后卡片翻成「已校准」并显示金额；没通过就写明卡在哪一条，仍有效的旧结果保留。
- 强平数据没有历史可补，从行情服务第一次运行那天开始攒，至少要 30 天。
- **手动 `make liq-calibrate` 不一样**：不管通没通过都写结果，会盖掉仍有效的旧结果。平时不要跑。

### 链上库的体积

`chain.db` 绝大部分是逐户成交明细。这一期做了两件事：

- **换存法**：去掉用不到的列，地址换成编号，少建两个索引。升级时一次做完，见「[P6 升级须知](#p6-升级须知)」。
- **旧明细折成小时汇总**：做市地址的成交最多，逐笔明细只留 7 天（`hl_universe_v1.json` 的 `retention_days.fills_mm_detail`），
  更早的按「标的 × 小时」汇总，留到 35 天（`retention_days.fills`）。其他地址的明细照旧留 35 天。
  汇总只含永续；做市地址 7 天以前的现货成交直接删除，画像本来就不用它。

用一份约 30 小时的真实库副本实测，成交明细连同索引从 823 MB 降到 202 MB，整个库从 918 MB 降到 285 MB。稳定后约 1.7 GB、14 份压缩备份约 9 GB，
**这两个是推算**，升级满两周后以实际大小为准（待实测）。

- 清理与折叠在启动半小时后做第一次，之后每 6 小时一次，按墙上时钟算，睡着的时间也算数（日志 `clock_job_due`、`store_pruned`、`hl_fills_folded`）。
  第一次折叠要处理的最多：用运行约两天的真实库副本实测，40.2 万行明细折成 1.7 万行汇总，3.5 秒。
- 电脑一次睡了超过一天，或时钟突然快了一天以上，醒来后先不清理，半小时后再看（日志 `clock_job_postponed`，`leapt_s` 是跳了多少秒），免得时钟一时出错就把明细误删。
  时钟错了半小时以上、或启动时就是错的，仍然防不住。
- 上次清理成功的时刻记在链上库里（`kv_meta` 的 `prune_ok_ms`，第一次用这版启动时记为启动时刻）。超过 12 小时没做成、且到点后醒着已满 40 分钟，会记一条 error 日志 `prune_overdue`，
  终端页顶部与运维告警里出现 `chain.prune`，做成后自动消失；刚睡醒不会误报。原因查 `background_task_crashed`（`task=prune`）、`clock_job_due`、`clock_job_postponed`。
- **折叠不可逆**：把天数调大，已经折掉的明细也回不来。
- 折过的地址，胜率、盈亏等画像统计到上一个整点为止，最近不到一小时的成交留给下一次。

### 自恢复与只读打开

**看门狗**：行情、链上、妖币三个服务各有一个。主循环超过 `*_WATCHDOG_STALL_S` 秒没走完一轮，就记一条带现场的错误日志，以退出码 70 退出，由容器或 launchd（`make services-install`）重启。

- 门槛至少是三个主周期；启动后走完第一轮之前放宽到半小时。
- 断网不算卡死：取不到数据的那一轮照样走得完。电脑休眠后会重新计时。
- 一小时最多退出 3 次，次数记在状态文件旁的 `.watchdog` 文件里；超过后只记错误，不再退出，免得反复重启。没有配置状态文件时只报告、不退出。
- 链上服务只看每分钟一轮的快车道，慢车道与统计车道卡住不会触发。
- 本机用 `make services-install` 自动运行的不用管，退出后会被拉起。**手动起的退出后没有东西会拉起**：要么把三个变量设为 `0`，
  要么这样启动（只有看门狗退出才会再拉起，正常停下就结束；自动运行的那份要先停，否则两个进程写同一个库）：

  ```bash
  set -a; . ./.env.dev; set +a; while .venv/bin/python -m market run; [ $? -eq 70 ]; do sleep 5; done
  ```

**只读打开数据库**：行情与链上服务停下时会保留 `-wal` 与 `-shm` 两个文件，对方从只读挂载里仍能读到停下前的数据。

- 不要手动删这两个文件，也不要用默认方式的 `sqlite3` 命令打开停着的库：它关库时会删掉它们。要查就用 `sqlite3 "file:data/market.db?mode=ro"`。
- 刚从备份恢复的库没有这两个文件，要先启动一次写它的服务，之后才能只读打开。

**内存与发布次数**：状态文件和健康检查会给出常驻内存、内存峰值（MB），以及近一小时发布成功、重试、放弃各多少次。只展示，不参与健康判定；实时价不计入，进程重启后从零数起。

### 行情服务的长稳跑

`make market-soak` 造一份 220 天的行情库，离线跑 60 轮，报告每轮耗时、峰值内存和是否超预算
（中位数 10 秒、最慢一轮 60 秒、内存 1.5 GB）。
它不连外网，不读环境变量，也不碰正在用的库。约占 1.1 GB 磁盘，开跑前要求留出约 3 GB，跑完自动删除，全程几分钟到半小时。
默认把耗时乘 3 再与预算比，用来估计较慢的云主机；在目标机上直接跑时加 `ARGS="--slowdown 1"`。

2026-12-25 本机实测（16 核，同时有其他任务，负载约 16）：约 1,055 万行、1.08 GB，每轮中位数 2.3 秒，P95 8.5 秒，最慢 10.5 秒，峰值内存 639 MB。
头一轮含结构状态重建，约 330 秒，常驻运行时这一步在后台做。据此估计 2 核 4 GB 够用，**没有在 2 核的机器上跑过**，上线前请在目标机上跑一次。
读数不含交易所的网络开销、WebSocket 流和实时价推送。

### 妖币提醒与手机通知

**妖币提醒**：妖币页页头点「妖币提醒」，默认关。两种提醒：

- **按阶段**：不分标的，有标的进入选定的阶段就提醒。四个阶段可选，默认选「隐蔽蓄力」和「刚点火」。同一标的 6 小时内再次进入同一阶段不重复。
- **按标的**：最多关注 30 个，换到任何阶段都提醒，包括退回观察；掉出榜单不提醒。填 `1000PEPE`、`PEPEUSDT` 这类合约名会自动认成 `PEPE`；
  改过名的 `RAYSOL`、`LUNA2`、`DODOX` 会认成 `RAY`、`LUNA`、`DODO`，以前关注的也会自动换。
  提醒开着时，展开某个标的的明细也能直接点关注。

用之前要知道：

- **只在页面开着时工作**。关掉页面、退出登录、手机锁屏、历史回放时都不提醒。设置只存在这个浏览器里。
- 扫描有固定节奏，提醒比实际变化晚几分钟到十几分钟。断线或休眠期间错过的，恢复后补最近 6 小时的。
- 提示音与浏览器通知两个开关和哨兵提醒、到价提醒**共用**，都关着就不会提醒。一次最多弹 3 条通知，其余合成一条。
- 默认的两个阶段不算少：拿真实归档的 6.5 小时试过，弹了 39 条、响了 20 次。嫌多就只选「刚点火」，或只用关注名单。

**通知改由后台脚本弹**（`/sw.js`），因为手机浏览器不许网页自己弹。它只管弹通知和点通知后回到页面，不缓存任何东西，没开过通知的人不会装上它。

- **iPhone**：先在 Safari 里把网站「添加到主屏幕」，从主屏幕打开、登录，再开通知。
  从主屏幕打开要重新登录一次，和浏览器里那次分开占设备名额。
- 真机上还没有试过。

**指标说明点按就能看**：带虚下划线的指标名，手机上点一下、键盘上按回车或空格打开，按 Esc 或点别处收起；桌面照旧悬停。还没有覆盖到所有卡片。

**终端页的「梯度图在前」**：默认全景图在上。打开后两张大图互换位置，只记在这个浏览器里。

### 多浏览器端到端

平时的端到端只跑 Chromium。换浏览器要先装好内核（手机尺寸用的也是 WebKit），再指定跑哪一个：

```bash
pnpm -C web exec playwright install firefox webkit
E2E_ALL_BROWSERS=1 E2E_PROJECT=firefox scripts/e2e.sh 2    # 换成 webkit、mobile 同理；末尾是分几组并行
```

- 只跑登录与妖币页、终端页、历史回放和三种提醒这几组，不跑链上用例与管理后台。`mobile` 是 375 像素宽的 iPhone 尺寸。
- 几套端到端同时跑时，用 `E2E_BASE_PORT` 把起始端口错开至少 60 × 组数。
- 机器没有声音输出时，Firefox 与 WebKit 上的声音用例会跳过并写明原因；Chromium 上不许跳过，放不出声直接算失败。
- GitHub 上每周一自动跑一遍这三个，见「[GitHub Actions 跑什么](#github-actions-跑什么)」。

### P6 本机升级记录（2026-12-25，非 Docker）

先在库的副本上演练一遍，再照「[本机常驻](#本机常驻升级与休眠)」的步骤把四个常驻服务从 P5 换到 P6，停机约 1 分钟。

| 核对内容 | 结果 |
| --- | --- |
| 数据库 | 中继与妖币库的结构从 2 升到 3，行情从 3 升到 4（0.1 秒），链上从 2 升到 3（6.4 秒，942 MB 变成 294 MB）。与升级前的备份逐表比行数，没有一张表变少；旧的评分、因子、事后表现与哨兵事件逐行比对，一行没变 |
| 结构状态重建 | 33 秒、9,408 步，没有失败的部分，历史事件没有外推 |
| 98 天回补 | 4 分钟补了 25.9 万根 K 线，没有失败的请求 |
| Coinbase 逐笔回补 | 不算休眠，头两个多小时补了 4,865 分钟，合每小时约 2,300 分钟（快慢在 1,600–2,900 之间），照此补满 30 天约要 19 小时；对方偶尔返回 500，重试后成功 |
| 线上评分 | 规则文件的校验值没变；用同一份面板比对新旧两版评分，12,214 格没有一格不同 |
| 历史回放样本 | 2020-01 至 2025-07 共 195,697 步，约 6 分钟；导入 51,800 行，越过开发区终点的 27 条被排除 |
| 妖币同期基准 | 旧信号当时缺的 196 条全部补齐，约 7 分钟；升级时没到期的窗口要约 3 天后再补一次 |
| 页面 | 桌面与手机两种宽度都没有横向滚动，没有解析失败的卡片，浏览器控制台没有报错 |
| 旧快照回放 | 用归档副本另起一个临时中继核对：P4、P5、升级后与停机期间四个时刻的终端页，P5 与升级后四个时刻的妖币页，都没有解析失败的卡片；早于归档的时刻如实写「没有快照」 |
| 管理后台 | 四个页面用真实数据在桌面与手机宽度下都打开过，没有报错，整页不横滚。手机上长文本列被挤成竖条，已修 |
| 原始快照 | 用归档的期权链离线重算，与当时发布的期权块逐值相同（444 个值） |
| 登录 | 用临时订阅码登录正常，用完即吊销 |
| 合盖休眠 | 用电池合盖 37 分钟，中间系统自己醒过 4 次、每次几秒到十几秒。完全醒来后约 1 分半开始补算，2 分 20 秒换上补好的状态，没有人工干预；7 个市场的 1 分钟 K 线一根不缺，币安、Bybit、OKX 的持仓量按 5 分钟补回。发现中继在短暂唤醒时误报过一次「数据块停更」，已修 |
| 同日下午换上后续修复 | 库结构不变，修订号换到 `r6`，重建 34 秒、9,436 步，没有外推历史事件。启动时三所各找出 5 个只收到一部分成交的分钟，重取后对上；再重启一次，没有新找出的 |
| 停机 4 小时后启动 | 四个服务停到 15:08 才再启动：1 分钟 K 线与持仓量自动补齐，停机期间错过的那一格正式评分（04:00 UTC）补算出来；妖币雷达第一轮 205 个合约的 4 小时涨跌全部用停机前留存的价格算，之后约 4 小时「4 小时前」落在停机里，按设计改用 K 线估算 |
| 第二次合盖休眠 | 合盖 2 小时 23 分，中间短暂醒过 15 次；四个服务的进程都活着，看门狗没有误报。醒来后各部分恢复的时间见下表；7 个市场的 1 分钟 K 线一根不缺，持仓量、OKX 小时买卖量与 Coinbase 逐分钟买卖量都补回来了。查出几处只在休眠后才会出现的问题，已修，见表后 |

合盖 2 小时 23 分后，从完全醒来算起的恢复时间：

| 部分 | 恢复用时 |
| --- | --- |
| 实时价 | 9 秒 |
| 实时成交 | 币安 12 秒，OKX 15 秒，Coinbase 17 秒，Bybit 41 秒 |
| 1 分钟 K 线、持仓量补齐 | 约 13 秒、15 秒 |
| 行情 10 个块、链上 4 个块恢复发布 | 15 秒内 |
| 箱体与拐点补算 | 71 秒开始，2 分 11 秒换上补好的状态 |
| 评分块 | 2 分 12 秒 |
| 交易所估算批次、清算估算 | 3 分 03 秒 |
| Coinbase 逐分钟买卖量补齐 | 3 分 35 秒 |
| 妖币雷达 | 4 分 08 秒 |
| Hyperliquid 大户 | 约 1 分钟恢复采集，约 10 分钟回到接近睡前的覆盖率 |

这次查出并修好的问题，修后只用拨动时钟的测试验证过，还没有再合盖实测：

- 排行榜按醒着的时间计时，醒来约 18 分钟后误报「数据源中断」：改成按墙上时钟到点就取，醒来等网络通了马上补取。
- 睡着时发生的大户强平，醒来被当成刚发生：正文写明实际时段；超过 30 分钟的只记录，不推送、不计入事后表现。
- 覆盖率、行情库、排行榜「已持续多久」把睡着的时间也算进去：从恢复那一刻重新计时。
- 成本带把整段休眠的变化算成「近 1 小时加减仓」：没有连续看满 1 小时就显示暂缺。
- 一轮采集被休眠冻住，醒来发出去的数标成刚生成：改标开始算的时刻。行情按整轮判（日志 `cycle_published_late`），
  链上的估算批次、清算估算、事后表现各自判（日志 `block_published_late`，`gap_s` 远大于 `awake_s` 是睡着了，两者接近是真的慢）。
- 多空比每次只取最近 1 小时，睡得更久就空一段：改成按缺口多取。
- 合盖期间短暂醒来几秒，就给每个数据源记一条「中断」（只进页面，不推送）：改为从恢复那一轮重新计时（日志 `p2_health_since_reset`）。
- 醒来那一刻网络还没通，历史回补要等满 1 小时才再试：改为 1 分钟后就重试（日志 `backfill_incomplete`）。
- 链上盈亏与官方日程醒来第一次没连上，要等 5 到 15 分钟才再试，足以触发「数据源中断」告警：已经显示不可用、
  又根本没连上的，改为每分钟试一次，最多试满原来的间隔。网络在醒来约 2 分钟内通就基本不会误报，超过 3 分钟才通的仍会报。

### P6 容器验证记录（2026-12-25，本机 Docker Desktop）

用一套独立的项目名、端口与数据卷跑，四个库装的都是升级到 P6 之前的真实备份，验完全部删除。没有开链上大户采集，免得和常驻的那份抢额度。

| 核对内容 | 结果 |
| --- | --- |
| 镜像 | Python 333 MB，前端 89 MB |
| 启动 | 四个服务约 1 分钟内都到「健康」，日志里没有错误；还没产出的数据块按设计回 503 |
| 库结构升级 | 四个库都自动升到新版本，链上库约 19 秒（942 MB 变成 294 MB）。结构状态重建 34 秒、9,408 步，没有外推历史事件；98 天回补 25.7 万根 K 线，约 4 分半，没有失败的请求 |
| 妖币雷达的容器 | 真实扫描第一轮约 4 分钟，之后健康检查转为「健康」。没有留存价格可用时，4 小时涨跌改用 K 线估算 |
| 访问 | 经 Caddy 登录、看终端各页正常，安全头都在；没登录取数据块 401，公网口上写入接口 405、管理路径只返回前端页面 |
| 备份 | 停着的与运行中的库都备份成功。链上库比上一份小了一半以上，按设计报了 `db.shrunk` 与一条运维告警 |
| 停止与重启 | 行情停下后 `-wal`、`-shm` 都留着，只读挂载的一方照样打得开；再启动 6 秒到「健康」，从断点接着补 |
| 内存 | 行情 423 MB，链上 163 MB，中继 96 MB，Caddy 81 MB |

### P6 未核实项

- **本机已升级常驻服务**，见「[P6 本机升级记录](#p6-本机升级记录2026-12-25非-docker)」。仍标着「推算」的，是要跑满两周到一年才量得到的体积与内存。
- **Coinbase 补满 30 天**的全程还没有跑完过，19 小时是按头两个多小时的速度推算的。
- **GitHub Actions**：每次推送的检查已在 GitHub 上跑通，一次约 15–23 分钟，最慢的是覆盖率；有几次推送因为个别测试赌机器快慢而失败，已经改成等条件，不再赌时间。每周那份多浏览器检查（Firefox、WebKit、手机尺寸）与依赖漏洞检查也已在 GitHub 上手动触发跑过一次，全部通过；还没有等到它自己按周触发。
- **链上库升级**在本机与容器（Docker Desktop，arm64）里都用真实数据做过，容器里约 19 秒；还没有在云主机上做过，机器慢时耗时会更长。
- **真机通知**：Android 与 iPhone 都没有试过，自动化测试里的系统通知用的是替身。
- **链上事件附带的箱体状态**：两个服务同时在线时，2026-12-25 的 29 条事件逐条与当时的箱体块比对过，全部一致，但都是 4H 向上破位后的状态；箱体内与向下破位的状态还没有在线上核对过。
- **清算估算的自动校准**没有用真实数据通过过：天数还不够，只用合成数据跑到过「已校准」。
- **`basis_extreme` 与 `liq_burst`** 按现行门槛，在本机的真实历史里还没有触发过；临时放宽门槛时都能触发。库里 2026-12-24 的 3 条 `basis_extreme` 是旧规则（只看标记价）报的，按现行规则不会报。
- **影子版本**已在线上并行，才刚开始攒；要不要转正，等攒满 60 天再看。
- **官方数据公布后多久能取到**还没有量过：下一次非农是 2027-01-08，CPI 是 2027-01-13，到时用 `make macro-release-probe` 量。
  劳工统计局的接口每天约限 25 次，脚本一次最多问 24 次，所以按默认间隔只能盯到公布后约 10 分半；公布当天 `--once` 自检最多用一次，它也占名额。
- **宏观日程的时刻**：2027 年 36 个日期对照过原文，其中 32 行的 08:30（美东）没有逐行出处。
- **链上连续 72 小时的覆盖率**没有量过，要升级后运行几天才有。

### P6 已知限制

- **强平放量提醒里「相对 30 日均值几倍」要最近 30 天里两所都有 27 天的完整强平数据才会出现**，相当于九成时间在线。
  不是等够 27 天就有：强平没有历史可补，经常合盖或停机的机器会一直不出现。触发条件不看它，不受影响。
- **期权痛点提醒里的持仓变化百分比可能大得离谱**：新上线的交割日起点持仓极小，一点变化就是几百倍，只看痛点价就好。
- **回放按步长抽查**：默认 15 分钟一步，强平放量会漏，要设 `HISTORY_STEP_MIN=5`。
- **结构口径开关没有测过组合**，对照命令每次只动一处。
- **事后补算的历史分数目前几乎补不出来**：升级之前落库的格没有新因子，会被跳过。
- **Bybit 的买卖量没有历史**，停机超过几分钟，那个小时的归因就缺。
- **一根 4H 缺一成以上分钟的买卖量，就不判套单**：OKX 有官方小时值，目前没有用来补这种整段缺口。
- **群体净变化**要链上服务连续运行满 1 小时、24 小时，才有对应窗口的数字，之前写「未知」。
- **旧信号补的同期基准是近似的**：同所名单是重建的，历史费率取不到，已下架的合约缺失。
- **妖币雷达的阶段表现不合并 v0.2 与 v0.3**：两版口径相同，但按版本分开统计。

## 环境变量

服务读取的变量（规格第 8 节）：
`RELAY_DB_URL`、`RELAY_DATA_DIR`、`RELAY_CODE_PEPPER`、`RELAY_CODE_PREFIX`、`RELAY_INGEST_SECRET`、
`RELAY_INGEST_ALLOW_IPS`、`RELAY_COOKIE_SECURE`、`RELAY_EVICTION_POLICY`、`RELAY_TRUSTED_PROXIES`、
`RELAY_STATIC_DIR`、`RELAY_PUBLIC_PORT`、`RELAY_INGEST_PORT`、`SQUEEZE_DB_URL`、`SQUEEZE_INTERVAL_S`、
`SQUEEZE_HTTP_PROXY`、`RELAY_INGEST_URL`。密钥类变量缺失时服务启动即报错，没有默认值；
`RELAY_CODE_PEPPER` / `RELAY_INGEST_SECRET` 仍是模板里的 `CHANGE_ME…` 占位值或不足 32 个字符时同样拒绝启动。

**写了名字却留空（`FOO=`）等同没写**，用默认值。例外：

- 密钥留空照样拒绝启动；`RELAY_ADMIN_TOKEN` 不启用就整行不要写，写了却留空也会报错；
- `MARKET_RAW_ARCHIVE_DB_URL` 留空是不归档原始快照，`MARKET_MACRO_SOURCES` 留空是一个宏观来源都不启用；
- `MARKET_STATUS_PATH`、`CHAIN_STATUS_PATH`、`SQUEEZE_STATUS_PATH` 留空是不写状态文件；
- `CHAIN_CEX_VENUES` 留空，本机是三所都不接；部署时在 `ops/.env` 里留空则等于默认三家。

部署时由 compose 自动设置、不需要手填的：`RELAY_DB_URL`、`RELAY_DATA_DIR`、`SQUEEZE_DB_URL`、`SQUEEZE_STATUS_PATH`、
`SQUEEZE_HEALTH_STATUS_PATH`、`RELAY_INGEST_URL`、
`RELAY_INGEST_ALLOW_IPS`（三个采集容器的固定地址）、`RELAY_TRUSTED_PROXIES`（Caddy 容器的固定地址）。
生产环境不设 `RELAY_STATIC_DIR`，静态文件由 Caddy 托管。

只在 `ops/` 里使用的变量（站点、备份、网段、代理超时、日志轮转）见 `ops/.env.example`。

各模块在规格之外新增的可选变量（都有默认值）：

- 中继：监听地址、登录限速、SSE、安全头等，见 [services/relay/README.md](services/relay/README.md)。
  compose 里已固定 `RELAY_PUBLIC_HOST` / `RELAY_INGEST_HOST` 为 `0.0.0.0`（容器间要互访；两个端口都不映射到宿主）。
- 妖币雷达：`SQUEEZE_RULES_PATH`、`SQUEEZE_PUBLISH_RETRIES`（3）、`SQUEEZE_PUBLISH_BACKOFF_S`（2）、
  `SQUEEZE_PUBLISH_TIMEOUT_S`（10）、`SQUEEZE_BACKFILL_GIVE_UP_H`（48）、`SQUEEZE_BACKFILL_MAX_SIGNALS`（300）、
  `SQUEEZE_SCAN_BUDGET_RATIO`（0.5，每所扫描最多占用周期的比例，超时按该所本轮失败处理）、
  `SQUEEZE_BACKFILL_BUDGET_RATIO`（0.2，归因回填的总时间预算）、
  `SQUEEZE_BACKFILL_MAX_CONSECUTIVE_FAILURES`（3，同一所连续这么多条回填失败就跳过本轮其余的；交易所答复没有这个合约的不算）、
  `SQUEEZE_RETENTION_DAYS`（90，也是下限）、`SQUEEZE_STATUS_PATH`（`data/squeeze.status.json`，记上次成功采集与发布的时刻，留空不写）、
  `SQUEEZE_SCAN_BUDGET_MARGIN`（0.2，启动时检查扫描时间预算，余量低于它只告警）、
  `SQUEEZE_INPUTS_INTERVAL_S`（3600，打分输入多久留存一份，0 不留）、`SQUEEZE_INPUTS_DAYS`（180，留多少天）、
  `SQUEEZE_BENCHFILL_INTERVAL_S`（21600，多久补算一次信号缺的同期基准，0 不自动补）。
  `SQUEEZE_HEALTH_MAX_AGE_S`（1800）只在 `ops/` 里用，建议不小于扫描间隔的 3 倍。
- 中继加固：`RELAY_SSE_MAX_PER_SESSION`（4）、`RELAY_AUDIT_RETENTION_DAYS`（30）、`RELAY_AUDIT_PRUNE_INTERVAL_S`（3600）、
  `RELAY_AUDIT_RATE_LIMITED_MAX_IPS`（100）、`RELAY_INGEST_REPLAY_CACHE_SIZE`（1024）、
  `RELAY_CLIENT_IP_WARNING_INTERVAL_S`（300）、`RELAY_LOGIN_RESERVED_LIMIT`（60，0 不预留）、`RELAY_INGEST_ACCESS_LOG`（false）、
  `RELAY_BLOCKS_ACCESS_LOG`（false）。
- 采集器：HTTP 超时 / 重试 / 退避、各交易所限流预算、并发、窗口长度等一批 `SQUEEZE_*`，
  见 [services/squeeze/src/squeeze/collectors/README.md](services/squeeze/src/squeeze/collectors/README.md)。

注意：写在 `ops/.env` 里的变量，只有 `ops/compose.yml` 列出来的才会传进容器（`ops/.env.example` 里有的都算）。其余的写进按服务的文件，例如
`ops/.env.market`；中继没有这种文件，要先在 compose 里加一行。做法见「[调阈值与按服务的环境变量](#调阈值与按服务的环境变量)」。

## 集成联调记录（2026-12-19，本机，非 Docker）

- 全仓 `pytest`（含覆盖率）、`ruff`、`mypy --strict`，前端 `eslint`、`vitest`、`tsc && vite build` 全部通过。
- 真实起中继（托管 `web/dist`）→ 管理 CLI 发码 → `squeeze replay` 推夹具 → 登录 / 读块 / 条件请求 304 / SSE 全部正常。
- 真实跑了一轮 `python -m squeeze once`（直连币安与 OKX 公开接口，无密钥）：
  币安 515 个、OKX 288 个合约，深扫并评分 150 + 69 个，产出 71 个候选、17 个双所、40 条信号，0 错误，
  耗时约 238 秒，两个块都一次推送成功并能从中继读回。
- Playwright 端到端 6 条用例通过（见 `web/e2e/`）：登录与设备 1/3、带码链接、第 4 台设备踢掉最久未活跃者、
  在线会话被踢后自动回登录页、数据延迟 / 过期告警、退出登录。测试里中继下发的是 `ops/Caddyfile` 中的那条内容安全策略，
  浏览器控制台没有任何拦截记录。
- `make dev`（中继 + vite，`/api` 与 SSE 经 vite 代理）、`make code`、`make seed`、`make e2e` 均实际跑通。

## 部署验证记录（2026-12-24，本机 Docker Desktop）

环境：Apple 芯片的 Mac，Docker Engine 29、Compose 5.7，全新的数据卷，真实连接各交易所公开接口。只有域名是 `localhost`（Caddy 自签证书）。

| 验证内容 | 结果 |
| --- | --- |
| 镜像 | arm64 与 amd64 都能构建；amd64 在模拟环境里能导入全部服务。Python 327 MB、网页 89 MB |
| 首次启动 | 6 秒起完五个容器；约 8 分半后 19 个数据块全部可读（时间表见「[启动](#4-启动)」）；63 天历史 8 分 19 秒拉完，共 53.8 万根 K 线 |
| 资源 | 五个容器合计约 570 MB 内存；市场服务占 10%–40% 单核，其余更低 |
| 网关 | TLS、跳转、安全头、缓存策略、登录、异源拒绝、请求体上限、写入口与管理口不可达等 25 项全部通过；下发的前端文件与构建产物逐字节一致 |
| 实时通道 | 实时价每秒一条，没有被攒批；心跳正常 |
| 访客地址 | 默认忽略伪造的 `X-Forwarded-For`；设了 `CDN_TRUSTED_RANGES` 与 `CDN_CLIENT_IP_HEADER` 后按 CDN 给的地址识别 |
| 容器加固 | uid 10001、只读根文件系统、无 capabilities、`no-new-privileges`、描述符上限 65536；链上服务写不了行情库；只有管理口映射到宿主机且只绑 `127.0.0.1` |
| 停止 | 市场与链上约 5.5 秒，中继 0.5 秒，妖币雷达在扫描途中 0.3–0.5 秒；都做完了收尾 |
| 中继故障 | 停掉后首页仍能打开、接口返回 502；约 6 分半后采集服务判为不健康；中继恢复后自动续上，登录态不丢 |
| 升级与回滚 | 按「[更新版本](#更新版本)」执行：升级约 19 秒，用旧提交的编排文件加旧镜像回滚约 18 秒，数据与登录态都在 |
| 备份 | 服务运行中 5 秒完成（四个库共 90 MB，压缩后 31 MB）；三份备份测试在镜像里（bash 5.2、GNU 工具、sqlite 3.40.1）以 uid 10001 全部通过 |
| 恢复 | 3.6 秒完成；服务在运行时（包括空闲的妖币雷达）、胡椒不对时都会拒绝，线上数据不动 |
| 库文件归 root | 四个服务都立即报错并反复重启，日志写明属主；改回属主后恢复正常 |
| 权限故障 | 库、数据目录、备份目录、块目录的属主或权限位弄错共九种，照日志里的命令执行后备份与恢复都能继续 |
| 研究任务 | `dc --profile tools run --rm research` 正常结束；没有在容器里跑过回补 |

这次实测发现并修掉的问题：刚启动就停止会卡满宽限期被强杀、妖币雷达扫描途中不响应停止、库文件只读时链上服务假健康、升级前的备份会被当天的定时备份覆盖、
空库被当成好备份、缺镜像时会悄悄现场构建、Bybit 的服务端临时错误不重试、妖币雷达开着库时恢复脚本探不出来。

## 未核实项

下面这些**没有被实际验证**，上线前请逐项确认。

### 运维（ops/）

镜像构建、整套启动、经 Caddy 的行为、容器加固、升级回滚、备份恢复已在 2026-12-24 实测，见「[部署验证记录](#部署验证记录2026-12-24本机-docker-desktop)」。还没有验证的：

- **真实域名与证书**：本机只用 Caddy 自签的本地证书跑过，没有向 Let's Encrypt 申请过证书，续期也没有见过。
- **Linux 上的真实访客地址**：macOS 的 Docker Desktop 会把所有访客都变成网关地址，只能在云主机上确认；开启 IPv6 同样没有实测。
- **没有在真实的 Linux 云主机上部署过**：amd64 镜像只在本机模拟环境里构建并导入过全部服务，没有长时间运行。
- 本机的自签证书不受浏览器信任，所以没有在浏览器里打开容器提供的页面，只核对了下发的文件；页面本身由端到端测试在非 Docker 环境里覆盖。
- **shellcheck** 本机未安装，本机只做 `bash -n` 语法检查与黑盒测试，GitHub 上的检查会用它；shell 脚本没有量行覆盖率。

### 采集器（交易所接口）

端点路径、参数、限流、保留期的逐项核实表在 `services/squeeze/src/squeeze/collectors/README.md`。仍未核实的：

- 币安 `fundingInfo` 未列出的合约按 8 小时结算（官方文档没写默认间隔，已做成配置）。
- 币安 `openInterest` 的单位（按实测判断为 base 币数量）；`premiumIndex.lastFundingRate` 是上一期已结算值还是本期预测值。
- 币安 `/futures/data/*` 的「1000 次 / 5 分钟」是各端点分别计还是合并计；`takerlongshortRatio` 最新一行是否可能是未走完的周期。
- 币安 `ticker/24hr`、`topLongShortPositionRatio`、`takerlongshortRatio` 的文档页没能完整读到，依据是官方 connector 仓库与真实响应。
- OKX 的 `vol_24h_usd` 是 `volCcy24h × last` 的近似值；OKX 限流按「IP + instId」逐端点计，我们用的全局令牌桶默认值是保守估计。
- **OKX 大户多空比与全体多空比的口径是否可比**：早先担心 OKX 的 `ls_div` 普遍偏高、F5 长期接近满分，后来用一次真实扫描的数据核对，没有看到这种偏高；仍要多天样本才能下结论。
- `sym` 去倍数前缀（`1000PEPE → PEPE`）没有逐个核对两所的币种映射。P6 起合并前先比价，价差超过 5% 的不配对，同名不同币会被拦下；
  改过名的合约靠一张小表认（`RAYSOL → RAY`、`LUNA2 → LUNA`、`DODOX → DODO`），要人工维护；
  没列进去的仍识别不出来，会被当成「本所无现货」多得分，也配不了对。两所本来就叫法不同的（币安 / OKX：`PHAROS` / `PROS`、`AIGENSYN` / `AI`、`DATAIP` / `DATA`）
  目前配不了对，分数不受影响。
- 代理路径（`SQUEEZE_HTTP_PROXY`，含 socks5）只验证了能按配置构造客户端，没有经真实代理发过请求。
- 交易页外链格式（币安 `https://www.binance.com/zh-CN/futures/<inst_id>`、OKX `https://www.okx.com/zh-hans/trade-swap/<inst_id 小写>`）
  没有对照官方文档，也没有逐个打开验证。

### 妖币雷达（引擎）

- **限流熔断与扫描预算没有对真实交易所触发过**：418 / 429 的主机级封禁、每所扫描超时、回填熔断都只由 respx 模拟与构造数据覆盖。
- **归因回填**已在 2026-12-24 的本机常驻里对真实 K 线跑通（40 条信号、160 个窗口、0 错误），没有跑过更长时间。
- **旧信号补算同期基准时用的同所名单是重建的**，只在一个时刻与真实名单对比过（币安 150 / 150、OKX 54 / 55 重合）。

### 中继

- **Linux 上能否拿到真实客户端 IP 没有实测**：在 Docker Desktop 上，拿不到真实地址时确实会打 `client_ip_not_preserved`；
  compose 网络是否需要开 IPv6、宿主机 userland-proxy 是否改写源地址，都要在真实部署上确认（见「已知限制」）。
- 写入口的防重放（同一签名在时间窗内不能第二次改变块）只有进程内缓存，中继重启后时间窗内的旧请求理论上可以再放一次。
- 压力测试只在本机做过（2,000 路实时通道没有断开，见 [services/relay/README.md](services/relay/README.md)），没有在 Linux 云主机上、也没有经 Caddy 压过。
- 管理 CLI 与服务两个进程同时写 SQLite 依赖 WAL + `busy_timeout`，没有专门的跨进程并发测试
  （端到端测试里 CLI 与服务并发读写过同一个库，未见问题）。

### 前端

- 日常只在 Chromium 内核（Chrome）里测。Firefox 与 WebKit 只在自动化测试里跑过几组（见「[多浏览器端到端](#多浏览器端到端)」），Safari 本身与真机没有测。样式用了 `color-mix()`、`100dvh`、`clip-path`。
- 端到端在本机用的是装好的 Chrome（`E2E_BROWSER_CHANNEL=chrome`），GitHub 上用的是 Playwright 自带的 Chromium，两边都跑通过。
- 浅色主题、4 档字号、375px 断点只做过人工查看，没有自动化的视觉回归。

## 已知限制

- **一轮扫描约 4 分钟**，瓶颈是币安 `/futures/data` 的限流预算（默认 2.5 次 / 秒）。信号的触发时刻与候选的更新时刻取的是本轮开始时刻，
  价格是随后取到的，两者最多相差几分钟。
- **信号只在进入阶段时记**（规则 v0.2 起，现行 v0.3 相同）：持续停留不再重复，同一标的同一阶段 6 小时内再次进入也不重复记。
  第一次入围深扫、或离开超过 30 分钟后再入围，按进入处理：停留时长从雷达看到它算起，之前待了多久不知道。
  首次运行、升级后第一轮、某所中断超过 30 分钟后的第一轮只记基线，不出信号，页面上也暂时没有停留时长。
- **某一轮只有部分请求失败时**，缺的评分项按 0 分算，当轮显示的分数和阶段会偏低。雷达不会据此认为标的离开了原阶段（最多等 30 分钟），
  但失败持续更久时，恢复后会按重新进入处理，可能一次多出几条信号。
- **阶段表现里的有效样本数按币种去重叠**，没有计入不同币同涨同跌的相关性，胜率区间仍然偏乐观。
- **某交易所整轮失败时**，该所候选从本轮榜单消失（不保留上一轮），`core.data_health` 与 `run.errors` 会如实显示。
- **采集器的单标的 / 单子项失败**每所最多并入 `run.errors` 20 条，其余只在日志里。
- **两所 universe 只含加密永续**（排除了股票 / 商品 / 外汇永续与指数合约），币安倍数合约的价格是交易所原生报价（`1000PEPE` 的价格是 OKX `PEPE` 的 1000 倍）。
- **`list_min_score` 取 40**、KPI 的 S 级 / A 级口径、排行榜口径等「自定基线」都是我们自己定的，见各模块 README。
- **契约版本**：前端会忽略同一主版本内新增的字段（如 `squeeze-1.x` 加字段，旧页面照常工作）；
  主版本变了（`squeeze-2.0`）页面会明确提示「数据版本不兼容，请刷新页面」。删字段、改字段含义必须升主版本并与前端一起发布。
  服务端的契约模型仍是严格模式（多余字段会被写入口拒绝）。
- **ETag 等于 payload 的哈希**：payload 完全相同而只有 `generated_ms` 变了时条件请求仍是 304，
  但中继会在 200 / 304 上都带 `X-Generated-Ms`，前端据此更新数据年龄，不会误报过期。
- **全局登录限速**（默认 300 次 / 10 分钟）可以被多 IP 的攻击者刷满，这时没登录过的人暂时登不进来；限速状态在内存里，重启清零。
  近 30 天成功登录过的网段（IPv4 按 /24、IPv6 按 /48）另有每个窗口 60 次的预留名额（`RELAY_LOGIN_RESERVED_LIMIT`，设 0 就是不预留），
  但攻击者与老用户同网段时仍能挤占。被刷满时中继会打 `login_rate_limited`（`scope=global`）告警日志，并触发 `ops_login_global_limited` 运维告警。
  需要更强的防护请在 Caddy 之前加一层按 IP 限速（Caddy 标准镜像不带限速模块）或接 CDN / WAF。
  接 CDN / WAF 时必须把它的回源网段（空格分隔）填进 `ops/.env` 的 `CDN_TRUSTED_RANGES`：不填的话登录限速按 CDN 节点计数，
  同一节点后面的用户会互相挤占名额，而且没有告警。Cloudflare 还要设 `CDN_CLIENT_IP_HEADER=CF-Connecting-IP`。
  然后在云厂商的安全组里只放行这些网段访问 80 / 443（ufw 拦不住 Docker 发布的端口），否则别人可以绕开 CDN 直连源站。
  Caddy 起不来时看 `dc logs caddy`，多半是网段写成了逗号分隔。
- **限速与审计按「真实客户端 IP」**：中继只信任 `RELAY_TRUSTED_PROXIES` 里的代理传来的 `X-Forwarded-For`。
  如果 Docker 把入站连接的源地址改写成了网关地址（宿主机开了 IPv6 而容器网络没开、userland-proxy 等情况），
  所有用户会被当成同一个内网 IP，共用每 IP 10 次的登录名额。中继发现经可信代理解析出的仍是内网地址时会打
  `client_ip_not_preserved` 告警日志，并触发 `ops_client_ip_lost` 运维告警——部署后请用外网设备登录一次并确认日志里没有它。域名有 AAAA 记录的，
  IPv4 与 IPv6 要各试一次（`curl -4`、`curl -6`）：只用 IPv4 试一定通过，看不出问题。
- **同一会话最多 4 条实时通道**（`RELAY_SSE_MAX_PER_SESSION`）：超出的返回 429 `too_many_streams`，页面自动退回轮询。
  同一浏览器开很多标签页时，多出来的标签页数据会慢一些（实时通道不可用时每 60 秒轮询一次）。
- **`login_audit` 只保留 30 天**（`RELAY_AUDIT_RETENTION_DAYS`，登录时顺带清理，长期没人登录会晚一些）；被限速挡掉的登录尝试每个 IP 每个限速窗口只记一条
  （日志里带被合并的次数），所以审计表不再是「每次尝试一行」。妖币雷达的 runs / signals / 归因结果默认保留 90 天
  （`SQUEEZE_RETENTION_DAYS`；90 天也是下限，设得更小会自动抬高并记 `retention_raised_to_floor` 告警）。
- **7 日回撤的盘中高点**取自日线与已收盘的 4h K 线，当前未收盘的那根 4h K 线里的新高最多滞后 4 小时才计入。
- **4h 涨跌幅**优先用雷达自己留存的 4 小时前的价格（取最近的一轮，相差不超过 15 分钟）；没有时按 4 小时 K 线估算，急涨急跌时会差几个点。
  对公开 1 分钟价核对，中位误差前者约 0.12、后者约 0.6 个百分点。刚装上的头 4 小时全是估算；停机或连续漏扫之后的 4 小时里，也会有一段用估算。
  只用于展示，不参与评分。
- **归因回填放弃**的窗口（超过 `SQUEEZE_BACKFILL_GIVE_UP_H` 后再取一次仍算不出结果，或交易所答复没有这个合约）会记 `backfill_given_up`
  日志并落库，本轮 `run.errors` 里有一条汇总；过期后请求失败的每轮接着试，直到信号触发后约 8 天。页面上把「未到期」「待回填」「无法回填」三种情况分开标明。
- **`RELAY_CODE_PEPPER` 不能轮换**。
- **库结构**：`market.db`、`chain.db`、`squeeze.db`、`relay.db` 都带版本号，新版本自动逐级升级（各库现在的版本见「[P6 升级须知](#p6-升级须知)」）。旧版本遇到更新的前三个库会拒绝启动
  （不能直接回退，见「更新版本」）；遇到更新的 `relay.db` 只告警并继续运行。实际只支持 SQLite，其他后端只会补建缺的表。
- **写入口的网络隔离不彻底**：compose 里中继同时在 edge 与 ingest 两张网上且写入口监听 `0.0.0.0`，Caddy 容器在网络层能连到写入口端口，
  靠来源 IP 白名单与 HMAC 签名两层兜底。
- **妖币雷达按状态文件探活**：上次成功采集（至少一所）或成功发布超过 `SQUEEZE_HEALTH_MAX_AGE_S` 即显示不健康。
  Docker 不会因为不健康而自动重启容器，需要自己看 `dc ps`。
- **备份默认写在同一台机器上**，异地同步需要自己配置；`ops/.env` 不在备份里，要另外保存。
- 中继收到 SIGTERM 优雅关闭后以 143 退出（uvicorn 的信号重放行为），不是 0。
- 前端没有做路由级拆包与表格虚拟滚动（P0 数据量下不需要）；时间按浏览器本地时区显示。
