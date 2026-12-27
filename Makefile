# 加密交易台的常用命令入口。所有目标都在仓库根执行；`make help` 查看说明。
# 改完代码跑 `make verify`：一条命令做完静态检查与全部测试，CI 跑的是同一份脚本。
# 凡是需要密钥的目标都从 $(ENV_FILE) 读环境变量（由 `make setup` 生成，不进版本库）。

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

UV ?= uv
PNPM ?= pnpm
DOCKER_COMPOSE ?= docker compose

ENV_FILE ?= .env.dev
ENV_TEMPLATE := ops/dev.env.example
WEB_DIR := web
COMPOSE_FILE := ops/compose.yml

# replay 用的夹具目录：里面是契约样例信封 <块名>.envelope.json
# （P0：squeeze、core；P1：market、derivatives、structure、options、ladder、macro）与 price.tick.json。
FIXTURES_DIR ?= tests/fixtures/contract
# `make code` 生成订阅码时的参数，可在命令行覆盖：make code CODE_LABEL=张三 CODE_DAYS=90
CODE_LABEL ?= dev
CODE_DAYS ?= 30
CODE_DEVICES ?= 3
CODE_COUNT ?= 1
# `make history-replay` 的起止日期（UTC，YYYY-MM-DD，必填）与事件流输出路径（可选）：
#   make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01 HISTORY_OUT=data/replay.jsonl
HISTORY_FROM ?=
HISTORY_TO ?=
HISTORY_OUT ?=
# 每步多少分钟（可选；须整除 60 且不大于 15，不填为 15）。爆仓规则看最近 5 分钟，想看全它用 5：
#   make history-replay HISTORY_FROM=2026-12-20 HISTORY_TO=2026-12-24 HISTORY_STEP_MIN=5
HISTORY_STEP_MIN ?=
# `make notify-test` 要自检的推送渠道（必填）：telegram、feishu 或 wecom。
# 故意不叫 NOTIFY_CHANNEL：NOTIFY_* 留给 $(ENV_FILE) 里那几个服务读取的推送变量。
CHANNEL ?=

# 把 $(ENV_FILE) 里的变量导出给后面的命令。
WITH_ENV = set -a && . "$(abspath $(ENV_FILE))" && set +a &&

.PHONY: help setup env test test-py test-web test-ops lint lint-py lint-web lint-ops \
	dev dev-relay dev-web dev-mock seed seed-squeeze seed-market code once squeeze-run \
	market-run market-once market-backfill history-replay notify-test \
	e2e build-web schema compose-config

help: ## 列出全部目标
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*## "} {printf "  %-24s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- 安装
setup: env ## 安装 Python 与前端依赖，并生成本地 .env.dev
	$(UV) sync
	$(PNPM) -C $(WEB_DIR) install --frozen-lockfile

env: $(ENV_FILE) ## 仅生成本地环境变量文件（已存在则跳过）

$(ENV_FILE):
	ops/gen-dev-env.sh $(ENV_TEMPLATE) $(ENV_FILE)

# ---------------------------------------------------------------- 测试
test: test-py test-web test-ops ## 跑全部测试（Python、前端、运维脚本）

test-py: ## 后端测试，单进程跑全仓、不算覆盖率（分组并行用 verify，门槛 80% 用 coverage）
	$(UV) run pytest

test-web: ## vitest（含覆盖率门槛）
	$(PNPM) -C $(WEB_DIR) test

test-ops: ## 运维脚本的黑盒测试
	bash ops/tests/test_backup.sh
	bash ops/tests/test_restore.sh
	bash ops/tests/test_deploy.sh
	bash ops/tests/test_gen_dev_env.sh
	bash ops/tests/test_market_healthcheck.sh
	bash ops/tests/test_chain_healthcheck.sh
	bash ops/tests/test_squeeze_healthcheck.sh
	bash ops/tests/test_squeeze_ops.sh
	bash ops/tests/test_compose.sh
	bash ops/tests/test_env_templates.sh
	bash ops/tests/test_makefile.sh
	bash ops/tests/test_p4_backup.sh
	bash ops/tests/test_p4_compose.sh
	bash ops/tests/test_p4_env.sh
	bash ops/tests/test_p4_makefile.sh
	bash ops/tests/test_seed_p4.sh
	bash ops/tests/test_p5_backup_status.sh
	bash ops/tests/test_p5_ops_env.sh
	bash ops/tests/test_p6_backup.sh
	bash ops/tests/test_p6_compose.sh
	bash ops/tests/test_p6_makefile.sh
	bash ops/tests/test_services.sh
	bash ops/tests/test_local_data.sh

# ---------------------------------------------------------------- 静态检查
lint: lint-py lint-web lint-ops ## 跑全部静态检查

lint-py: ## ruff + mypy(strict)
	$(UV) run ruff check
	$(UV) run ruff format --check
	$(UV) run mypy

lint-web: ## tsc + eslint
	$(PNPM) -C $(WEB_DIR) typecheck
	$(PNPM) -C $(WEB_DIR) lint

lint-ops: ## shell 语法检查（装了 shellcheck 则一并运行）
	bash -n ops/backup.sh
	bash -n ops/restore.sh
	bash -n ops/backup-lib.sh
	bash -n ops/gen-dev-env.sh
	bash -n ops/tests/test_backup.sh
	bash -n ops/tests/test_restore.sh
	bash -n ops/tests/test_deploy.sh
	bash -n ops/tests/test_gen_dev_env.sh
	bash -n ops/tests/test_market_healthcheck.sh
	bash -n ops/tests/test_chain_healthcheck.sh
	bash -n ops/tests/test_squeeze_healthcheck.sh
	bash -n ops/tests/test_squeeze_ops.sh
	bash -n ops/tests/test_compose.sh
	bash -n ops/tests/test_env_templates.sh
	bash -n ops/tests/test_makefile.sh
	bash -n ops/tests/p4_lib.sh
	bash -n ops/tests/test_p4_backup.sh
	bash -n ops/tests/test_p4_compose.sh
	bash -n ops/tests/test_p4_env.sh
	bash -n ops/tests/test_p4_makefile.sh
	bash -n ops/tests/test_seed_p4.sh
	bash -n ops/tests/test_p5_backup_status.sh
	bash -n ops/tests/test_p5_ops_env.sh
	bash -n ops/tests/test_p6_backup.sh
	bash -n ops/tests/test_p6_compose.sh
	bash -n ops/tests/test_p6_makefile.sh
	bash -n ops/tests/test_services.sh
	bash -n ops/tests/test_local_data.sh
	bash -n ops/run-service.sh
	bash -n ops/local-data.sh
	bash -n scripts/job-lib.sh
	bash -n scripts/verify.sh
	bash -n scripts/e2e.sh
	bash -n scripts/audit.sh
	bash -n scripts/install-hooks.sh
	bash -n scripts/hooks/pre-push
	$(UV) run ruff check ops/seed-p4.py
	$(UV) run ruff format --check ops/seed-p4.py
	$(UV) run mypy --strict ops/seed-p4.py
	$(UV) run ruff check ops/market-healthcheck.py
	$(UV) run ruff format --check ops/market-healthcheck.py
	$(UV) run mypy --strict ops/market-healthcheck.py
	$(UV) run ruff check ops/chain-healthcheck.py
	$(UV) run ruff format --check ops/chain-healthcheck.py
	$(UV) run mypy --strict ops/chain-healthcheck.py
	$(UV) run ruff check ops/squeeze-healthcheck.py
	$(UV) run ruff format --check ops/squeeze-healthcheck.py
	$(UV) run mypy --strict ops/squeeze-healthcheck.py
	$(UV) run ruff check ops/services.py ops/service_health.py
	$(UV) run ruff format --check ops/services.py ops/service_health.py
	MYPYPATH=ops $(UV) run mypy --strict ops/services.py ops/service_health.py
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck --severity=warning ops/backup.sh ops/restore.sh ops/backup-lib.sh ops/gen-dev-env.sh ops/run-service.sh ops/local-data.sh ops/tests/*.sh \
			scripts/*.sh scripts/hooks/pre-push; \
	else \
		echo "未安装 shellcheck，已跳过（只做了 bash -n 语法检查）" >&2; \
	fi

compose-config: ## 用模板里的占位值解析 compose（不需要 Docker 守护进程）
	$(DOCKER_COMPOSE) -f $(COMPOSE_FILE) --env-file ops/.env.example --profile tools config --quiet

# ---------------------------------------------------------------- 本地运行
dev: $(ENV_FILE) ## 同时起中继与前端开发服务器（Ctrl-C 一并停止）
	@$(WITH_ENV) trap 'kill $$(jobs -p) 2>/dev/null || true' EXIT INT TERM; \
	$(UV) run python -m relay serve & \
	$(PNPM) -C $(WEB_DIR) dev & \
	wait

dev-relay: $(ENV_FILE) ## 只起中继（公开 API 8080 + 写入口 8081）
	$(WITH_ENV) $(UV) run python -m relay serve

dev-web: ## 只起前端开发服务器（/api 代理到本地中继）
	$(PNPM) -C $(WEB_DIR) dev

dev-mock: ## 前端用内置假数据运行，不需要中继
	$(PNPM) -C $(WEB_DIR) dev:mock

seed: seed-squeeze seed-market ## 把 P0 与 P1 的契约样例夹具发布到本地中继（需先起中继；不连交易所）

seed-squeeze: $(ENV_FILE) ## 只灌 P0 的两个块（squeeze、core）
	$(WITH_ENV) $(UV) run python -m squeeze replay --fixtures $(FIXTURES_DIR)

seed-market: $(ENV_FILE) ## 只灌终端页的九个块（P1 六个 + P2 的 range、pivots、sentinels）
	$(WITH_ENV) $(UV) run python -m market replay --fixtures $(FIXTURES_DIR)

code: $(ENV_FILE) ## 生成本地订阅码（明文只打印这一次）
	$(WITH_ENV) $(UV) run python -m relay admin codes create \
		--label "$(CODE_LABEL)" --days $(CODE_DAYS) --devices $(CODE_DEVICES) --count $(CODE_COUNT)

once: $(ENV_FILE) ## 连真实交易所扫一轮并发布（会访问外网）
	$(WITH_ENV) $(UV) run python -m squeeze once

squeeze-run: $(ENV_FILE) ## 妖币雷达常驻：按周期扫描并发布（会访问外网，需先起中继）
	$(WITH_ENV) $(UV) run python -m squeeze run

# ---------------------------------------------------------------- 行情服务（P1）
# 三个目标都只访问公开只读行情接口，不需要任何交易所密钥；直连不了时在 $(ENV_FILE) 里填 MARKET_HTTP_PROXY。
market-backfill: $(ENV_FILE) ## 回补 1m K 线到本地行情库（天数见 MARKET_BACKFILL_DAYS；会访问外网，首次运行前先做）
	$(WITH_ENV) $(UV) run python -m market backfill

market-once: $(ENV_FILE) ## 行情服务采集计算一轮并发布后退出（会访问外网，需先起中继）
	$(WITH_ENV) $(UV) run python -m market once

market-run: $(ENV_FILE) ## 行情服务常驻：按周期发布九个块并推实时价（会访问外网，需先起中继）
	$(WITH_ENV) $(UV) run python -m market run

# ---------------------------------------------------------------- 结构引擎与哨兵（P2）
# history-replay：用本地行情库（$(ENV_FILE) 里的 MARKET_DB_URL）里的历史 K 线按时间步进，跑一遍与线上相同的
# 计算器与哨兵引擎。不发布、不推送，不需要起中继；先用 `make market-backfill` 备好要回放的那段数据。
history-replay: $(ENV_FILE) ## 历史回放：用本地行情库检验结构引擎与哨兵规则（不发布、不推送）
	@test -n "$(HISTORY_FROM)" && test -n "$(HISTORY_TO)" || { \
		echo "用法：make history-replay HISTORY_FROM=YYYY-MM-DD HISTORY_TO=YYYY-MM-DD [HISTORY_OUT=事件流输出路径.jsonl] [HISTORY_STEP_MIN=每步分钟数]（日期按 UTC）" >&2; \
		exit 2; }
	$(WITH_ENV) $(UV) run python -m market history-replay \
		--from "$(HISTORY_FROM)" --to "$(HISTORY_TO)"$(if $(HISTORY_OUT), --out "$(HISTORY_OUT)")$(if $(HISTORY_STEP_MIN), --step-min "$(HISTORY_STEP_MIN)")

# notify-test：向 $(ENV_FILE) 里已配置的某个渠道发一条测试消息（会访问外网，对方群里会真的收到一条）。
# 令牌与 webhook 只从 $(ENV_FILE) 读，不要写在命令行上。
notify-test: $(ENV_FILE) ## 推送自检：向已配置的渠道发一条测试消息（CHANNEL=telegram|feishu|wecom）
	@test -n "$(CHANNEL)" || { \
		echo "用法：make notify-test CHANNEL=<telegram|feishu|wecom>（先在 $(ENV_FILE) 里填好该渠道的 NOTIFY_* 变量）" >&2; \
		exit 2; }
	$(WITH_ENV) $(UV) run python -m market notify-test --channel "$(CHANNEL)"

# ---------------------------------------------------------------- 链上服务（P3）
# 只访问公开只读接口，不需要任何密钥；直连不了时在 $(ENV_FILE) 里填 CHAIN_HTTP_PROXY。
# 交易所估算、清算估算带与全景图要读本地行情库（CHAIN_MARKET_DB_URL），先用 `make market-backfill` 备好、
# 再让 `make market-run` 一起跑着；Hyperliquid 持仓不依赖它。
# 下面几个参数都可省略（省略时按命令自己的默认值）；它们是 make 的参数，不要写进 $(ENV_FILE)：
#   make chain-seed-import SEED_FILE=data/seed.txt           （SEED_FILE 必填）
#   make chain-budget-report BUDGET_HOURS=6 REPORT_OUT=data/budget.json
#   make cex-replay CEX_REPLAY_DAYS=30 REPORT_OUT=data/cex-replay.json
#   make liq-calibrate LIQ_CALIBRATE_DAYS=67 REPORT_OUT=data/liq-calibrate.json
SEED_FILE ?=
BUDGET_HOURS ?=
CEX_REPLAY_DAYS ?=
LIQ_CALIBRATE_DAYS ?=
REPORT_OUT ?=
REPORT_ARGS = $(if $(REPORT_OUT), --out "$(REPORT_OUT)")

.PHONY: chain-run chain-once chain-backfill chain-seed-import chain-smoke chain-budget-report \
	cex-replay liq-calibrate seed-chain

chain-run: $(ENV_FILE) ## 链上服务常驻：按周期发布七个块（会访问外网，需先起中继）
	$(WITH_ENV) $(UV) run python -m chain run

chain-once: $(ENV_FILE) ## 链上服务采集计算一轮并发布后退出（会访问外网，需先起中继）
	$(WITH_ENV) $(UV) run python -m chain once

chain-backfill: $(ENV_FILE) ## 回补三所的 OI、多空比、主动买卖量历史（会访问外网，可重复执行）
	$(WITH_ENV) $(UV) run python -m chain backfill

chain-seed-import: $(ENV_FILE) ## 导入冷启动种子地址（SEED_FILE=路径；默认关，要先在规则文件里启用）
	@test -n "$(SEED_FILE)" || { \
		echo "用法：make chain-seed-import SEED_FILE=<每行「地址[,BTC 仓位]」的文本文件>（先在规则文件里启用种子并写明署名，见 README）" >&2; \
		exit 2; }
	$(WITH_ENV) $(UV) run python -m chain seed-import --file "$(SEED_FILE)"

chain-smoke: $(ENV_FILE) ## 对链上服务用到的每个外部接口各发一次最小请求（会访问外网）
	$(WITH_ENV) $(UV) run python -m chain smoke

chain-budget-report: $(ENV_FILE) ## Hyperliquid 权重占用报告（读本地库，不联网；可选 BUDGET_HOURS、REPORT_OUT）
	$(WITH_ENV) $(UV) run python -m chain budget-report$(if $(BUDGET_HOURS), --hours "$(BUDGET_HOURS)")$(REPORT_ARGS)

cex-replay: $(ENV_FILE) ## 用本地历史回放三所的估算批次，给出统计（可选 CEX_REPLAY_DAYS、REPORT_OUT）
	$(WITH_ENV) $(UV) run python -m chain cex-replay$(if $(CEX_REPLAY_DAYS), --days "$(CEX_REPLAY_DAYS)")$(REPORT_ARGS)

liq-calibrate: $(ENV_FILE) ## 用实际强平校准清算估算带，结果写进 chain.db（可选 LIQ_CALIBRATE_DAYS、REPORT_OUT）
	$(WITH_ENV) $(UV) run python -m chain liq-calibrate$(if $(LIQ_CALIBRATE_DAYS), --days "$(LIQ_CALIBRATE_DAYS)")$(REPORT_ARGS)

seed-chain: $(ENV_FILE) ## 只灌链上服务的各块（样例夹具；`make seed` 不含它们，需先起中继）
	$(WITH_ENV) $(UV) run python -m chain replay --fixtures $(FIXTURES_DIR)

# ---------------------------------------------------------------- 端到端与构建
# 自带本地栈：临时目录里起中继（托管 web/dist）、现场发码、回放夹具；不读 $(ENV_FILE)。
# 首次运行前装浏览器：pnpm -C web exec playwright install chromium；
# 或用本机 Chrome：make e2e E2E_BROWSER_CHANNEL=chrome
e2e: build-web ## Playwright 端到端测试（自行拉起本地栈，用完即删）
	$(if $(E2E_BROWSER_CHANNEL),E2E_BROWSER_CHANNEL=$(E2E_BROWSER_CHANNEL) )$(PNPM) -C $(WEB_DIR) e2e

build-web: ## 构建前端静态产物到 web/dist
	$(PNPM) -C $(WEB_DIR) build

schema: ## 重新导出 JSON Schema 与契约样例夹具
	$(UV) run python -m contract.export
	$(UV) run python -m contract.samples

# ---------------------------------------------------------------- 因子、评分与长历史研究（P4）
# 参数一律写在命令行上：make research-panel P4_TO=2026-12-01 P4_PANEL=a1
#   P4_SOURCE  回补来源名，默认 all        P4_FROM / P4_TO  起止时刻，UTC，YYYY-MM-DD（P4_FROM 不给取 RESEARCH_FROM）
#   P4_PANEL   面板标识                    P4_VERSION       新评分规则的版本名，如 scorer_v1_1
#   P4_STUDY   factors（默认）或 events    P4_WINDOWS       统计窗口小时数，逗号分隔，不给用命令自己的默认值
#   P4_EVENTS  线上导出的事件文件          P4_SPLIT_BY      按哪个因子的三分位切分事件
#   P4_BARS    `research export bars` 的导出目录            P4_OUT   输出目录或文件
#   P4_FILE    `research export panel --seedable` 的导出文件（旁边要有它的说明文件）
P4_SOURCE ?= all
P4_FROM ?=
P4_TO ?=
P4_PANEL ?=
P4_VERSION ?=
P4_STUDY ?= factors
P4_WINDOWS ?=
P4_EVENTS ?=
P4_SPLIT_BY ?=
P4_BARS ?=
P4_OUT ?=
P4_FILE ?=
# `make research ARGS="…"` 与 `make market-p4 ARGS="…"` 原样转给命令行（按空格拆开，路径里不要带空格）。
ARGS ?=

RESEARCH = $(WITH_ENV) $(UV) run python -m research
MARKET_P4 = $(WITH_ENV) $(UV) run python -m market.p4
# $(call need,变量名…,用法)：有一个没给就打印用法并以 2 退出，不执行命令。
need = @test -n "$(if $(strip $(foreach name,$(1),$(if $(strip $($(name))),,x))),,ok)" || { echo '用法：$(2)' >&2; exit 2; }
ADMIN_CONFIG := admin/vite.config.ts

.PHONY: research market-p4 research-backfill research-status research-panel research-study research-fit \
	research-evidence research-scorer-diff \
	long-replay p4-export p4-import-baseline seed-p4 \
	dev-admin build-admin test-admin lint-admin e2e-admin

research: $(ENV_FILE) ## 研究命令的通用入口：make research ARGS="export bars --to 2025-07-31T12:00 --out data/exchange/bars"
	$(call need,ARGS,make research ARGS="<python -m research 的参数>"，如 ARGS="import p2 data/exchange/p2")
	$(RESEARCH) $(ARGS)

market-p4: $(ENV_FILE) ## 行情侧离线命令的通用入口：make market-p4 ARGS="replay-diff --bars … --out …"
	$(call need,ARGS,make market-p4 ARGS="<python -m market.p4 的参数>")
	$(MARKET_P4) $(ARGS)

research-backfill: $(ENV_FILE) ## 回补长历史到研究库（会访问外网；可中断，重跑接着补）
	$(RESEARCH) backfill --source "$(P4_SOURCE)"$(if $(P4_FROM), --from "$(P4_FROM)")$(if $(P4_TO), --to "$(P4_TO)")

research-status: $(ENV_FILE) ## 研究库里各序列的覆盖范围与缺口
	$(RESEARCH) status

research-panel: $(ENV_FILE) ## 用研究库重算长历史因子面板（P4_TO 必填）
	$(call need,P4_TO,make research-panel P4_TO=YYYY-MM-DD [P4_FROM=YYYY-MM-DD] [P4_PANEL=面板标识])
	$(RESEARCH) panel build$(if $(P4_FROM), --from "$(P4_FROM)") --to "$(P4_TO)"$(if $(P4_PANEL), --panel "$(P4_PANEL)")

# 故意不提供打开留出集的开关：每次开封都会登记并写在报告首页，要看就自己敲完整命令。
# 事件研究也要求面板：留出集按面板的区间切；不给面板就按事件自己的首末时刻切，会用到因子研究还封着的那一段。
research-study: $(ENV_FILE) ## 因子研究（P4_PANEL 必填）；P4_STUDY=events 做哨兵事件研究
	$(call need,P4_PANEL,make research-study P4_PANEL=面板标识 [P4_STUDY=events] [P4_WINDOWS=小时数])
ifeq ($(P4_STUDY),events)
	$(RESEARCH) study events$(if $(P4_EVENTS), --events "$(P4_EVENTS)")$(if $(P4_WINDOWS), --windows "$(P4_WINDOWS)")$(if $(P4_SPLIT_BY), --split-by "$(P4_SPLIT_BY)") --panel "$(P4_PANEL)"
else ifeq ($(P4_STUDY),factors)
	$(RESEARCH) study factors --panel "$(P4_PANEL)"$(if $(P4_WINDOWS), --windows "$(P4_WINDOWS)")
else
	@echo 'P4_STUDY 只能是 factors 或 events，当前为 $(P4_STUDY)' >&2; exit 2
endif

research-fit: $(ENV_FILE) ## 定权：由面板拟合出一份新的评分规则（P4_PANEL、P4_VERSION 必填）
	$(call need,P4_PANEL P4_VERSION,make research-fit P4_PANEL=面板标识 P4_VERSION=scorer_v1_1)
	$(RESEARCH) fit scorer --panel "$(P4_PANEL)" --version "$(P4_VERSION)"

research-evidence: $(ENV_FILE) ## 把因子与评分的历史检验结论写成证据文件（P4_PANEL、P4_OUT 必填；只读开发区）
	$(call need,P4_PANEL P4_OUT,make research-evidence P4_PANEL=面板标识 P4_OUT=输出文件.json)
	$(RESEARCH).evidence --panel "$(P4_PANEL)" --out "$(P4_OUT)" --scorer-file packages/quant/src/quant/rules/scorer_v1_0.json

research-scorer-diff: $(ENV_FILE) ## 两版评分在同一份面板上逐格对拍，有任何不同就失败（P4_PANEL 必填）
	$(call need,P4_PANEL,make research-scorer-diff P4_PANEL=面板标识 [ARGS="--old scorer_v0_1 --new scorer_v0_2"])
	$(RESEARCH).scorer_diff --panel "$(P4_PANEL)" $(ARGS)

long-replay: $(ENV_FILE) ## 用研究库导出的长历史回放结构引擎与哨兵（P4_BARS、P4_OUT 必填；不发布、不推送）
	$(call need,P4_BARS P4_OUT,make long-replay P4_BARS=导出目录 P4_OUT=产物目录)
	$(MARKET_P4) long-replay --bars "$(P4_BARS)" --out "$(P4_OUT)"

p4-export: $(ENV_FILE) ## 导出线上因子面板给研究库（P4_FROM、P4_TO、P4_OUT 必填）
	$(call need,P4_FROM P4_TO P4_OUT,make p4-export P4_FROM=YYYY-MM-DD P4_TO=YYYY-MM-DD P4_OUT=输出文件.jsonl)
	$(MARKET_P4) export-panel --from "$(P4_FROM)" --to "$(P4_TO)" --out "$(P4_OUT)"

p4-import-baseline: $(ENV_FILE) ## 把研究库算好的标准化基线回灌进行情库（P4_FILE 必填；只填空格）
	$(call need,P4_FILE,make p4-import-baseline P4_FILE=导出文件.jsonl)
	$(MARKET_P4) import-baseline --file "$(P4_FILE)"

seed-p4: $(ENV_FILE) ## 把 P4 的四个块（score、sentinel_stats、pivots、macro）的样例灌进本地中继（需先起中继）
	$(WITH_ENV) $(UV) run python ops/seed-p4.py --fixtures $(FIXTURES_DIR)

# 管理后台的页面：接口由中继提供（$(ENV_FILE) 里要有 RELAY_ADMIN_TOKEN，先 `make dev-relay`）。
# 改过 RELAY_ADMIN_PORT 时用 VITE_ADMIN_TARGET=http://127.0.0.1:<端口> 指过去。
dev-admin: ## 起管理后台的开发服务器（http://localhost:5174/admin/）
	$(PNPM) -C $(WEB_DIR) exec vite --config $(ADMIN_CONFIG)

build-admin: ## 构建管理后台到 web/dist-admin
	$(PNPM) -C $(WEB_DIR) exec vite build --config $(ADMIN_CONFIG)

test-admin: ## 管理后台的 vitest（含覆盖率门槛）
	$(PNPM) -C $(WEB_DIR) exec vitest run --config $(ADMIN_CONFIG) --coverage

lint-admin: ## 管理后台的 tsc + eslint
	$(PNPM) -C $(WEB_DIR) exec tsc -b admin
	$(PNPM) -C $(WEB_DIR) exec eslint admin --max-warnings 0

e2e-admin: build-admin ## 管理后台的 Playwright 用例（自行拉起后台，用完即删）
	$(if $(E2E_BROWSER_CHANNEL),E2E_BROWSER_CHANNEL=$(E2E_BROWSER_CHANNEL) )$(PNPM) -C $(WEB_DIR) exec playwright test --config admin/playwright.config.ts

# 聚合目标在这里追加依赖，不改上面那两行。
test: test-admin
lint: lint-admin

# ---------------------------------------------------------------- 校验、钩子与依赖漏洞（P6）
# verify 不需要 $(ENV_FILE)、不读 data/，第一次用时自己装依赖。STAGES 从 static、py、web、ops、coverage 里选，空格隔开。
STAGES ?=
# verify-e2e 把主站用例分几组并行；每组一套自己的本地栈与端口。
E2E_GROUPS ?= 3

.PHONY: verify coverage verify-e2e hooks leak-scan audit

verify: ## 一条命令跑完静态检查与全部测试（分组并行；只跑一部分：STAGES="static py"）
	scripts/verify.sh$(if $(STAGES), $(STAGES))

coverage: ## 前后端测试连同覆盖率再跑一遍，检查 80% 门槛（比 verify 慢几倍）
	scripts/verify.sh coverage

verify-e2e: ## 端到端用例分组并行，含管理后台（E2E_GROUPS=组数；用本机 Chrome 加 E2E_BROWSER_CHANNEL=chrome）
	$(if $(E2E_BROWSER_CHANNEL),E2E_BROWSER_CHANNEL=$(E2E_BROWSER_CHANNEL) )scripts/e2e.sh $(E2E_GROUPS)

hooks: ## 安装推送前钩子：推送前查密钥、数据库文件与只留在本机的文档
	scripts/install-hooks.sh

leak-scan: ## 对工作区里会进版本库的文件做同一项检查
	$(UV) run python scripts/leak_scan.py tree

audit: ## 查前后端依赖的已知漏洞（会访问外网；工具装在临时环境里，不进项目依赖）
	scripts/audit.sh

# ---------------------------------------------------------------- 压测、重算与核对（P6）
# 参数都用 ARGS 原样转给命令（按空格拆开，路径里不要带空格）；不知道有哪些参数时用 ARGS=--help。
# 压测与长稳跑的目标不读 $(ENV_FILE)：它们自己起一套临时的，不能碰到本机正在用的库与中继。
.PHONY: relay-loadtest market-soak structure-compare macro-release-probe \
	chain-sentinel-replay squeeze-rescore squeeze-benchfill market-raw-replay

relay-loadtest: ## 中继压测：自己起一个临时中继，压实时通道与登录（ARGS=…）
	$(UV) run python -m relay.loadtest $(ARGS)

market-soak: ## 行情服务长时间稳定性测试，用假数据源，不连外网（ARGS=…）
	$(UV) run python -m market.runtime.soak $(ARGS)

market-raw-replay: $(ENV_FILE) ## 从原始归档取回某一刻的期权链并重算期权块，只读（ARGS="--at 2026-12-25T03:00"，UTC）
	$(WITH_ENV) $(UV) run python -m market.raw_replay $(ARGS)

structure-compare: $(ENV_FILE) ## 四处结构口径开关逐档回放对照，不写库、不发布（ARGS="--bars 开发区导出目录 [--out 文件] [--no-recent]"）
	$(WITH_ENV) $(UV) run python -m market.runtime.structure_compare $(ARGS)

macro-release-probe: ## 实测官方宏观来源在公布后多久能取到新值（会访问外网；ARGS="--kind nfp --once"）
	$(UV) run python -m market.p4.macro.probe $(ARGS)

chain-sentinel-replay: $(ENV_FILE) ## 用归档库与链上库的副本回放链上哨兵，不发布、不推送（ARGS=…）
	$(WITH_ENV) $(UV) run python -m chain sentinel-replay $(ARGS)

squeeze-rescore: $(ENV_FILE) ## 用留存的打分输入重算妖币雷达的评分，对照新旧规则（ARGS=…）
	$(WITH_ENV) $(UV) run python -m squeeze.rescore $(ARGS)

squeeze-benchfill: $(ENV_FILE) ## 给缺同期基准的信号补算，只填空值（会访问外网；最近 10 天的服务会自己补；ARGS=--dry-run 只看缺多少）
	$(WITH_ENV) $(UV) run python -m squeeze.benchfill $(ARGS)

# ---------------------------------------------------------------- 自动运行（macOS）
# 四个服务登录后自动运行、退出后自动拉起，日志在 data/<服务>.log。start、stop、restart 默认作用于全部，
# 只动其中几个用 SERVICE="market chain"。--no-sync：看状态、停服务时不该顺带改动正在用的依赖。
SERVICE ?=
SERVICES_CLI = $(UV) run --no-sync python ops/services.py

.PHONY: services-install services-uninstall services-start services-stop services-restart services-status \
	services-backup services-restore

services-install: $(ENV_FILE) ## 让四个服务登录后自动运行并立刻起来（macOS；重复执行 = 按当前定义重装）
	$(SERVICES_CLI) install

services-uninstall: ## 停掉四个服务并取消自动运行（数据与日志都留着）
	$(SERVICES_CLI) uninstall

services-start: ## 起已安装的服务（SERVICE="market chain" 只起其中几个）
	$(SERVICES_CLI) start $(SERVICE)

services-stop: ## 停下来，等收尾完才返回；下次登录还会自动起（SERVICE=… 同上）
	$(SERVICES_CLI) stop $(SERVICE)

services-restart: ## 重启，换上当前代码与 .env.dev（SERVICE=… 同上）
	$(SERVICES_CLI) restart $(SERVICE)

services-status: ## 四个服务在不在运行、数据新不新、备份做成没有；有一项不对就返回失败
	@$(SERVICES_CLI) status

# 不用装自动运行也能跑；装了的每天 04:30 自己备份一次。
BACKUP ?=
services-backup: $(ENV_FILE) ## 现在就备份本机的库（BACKUP=pre-upgrade 另存成这个名字，不参与轮转）
	ops/local-data.sh backup $(BACKUP)

services-restore: $(ENV_FILE) ## 列出备份；BACKUP=2026-01-05 恢复那一份（先 make services-stop；只恢复几个加 SERVICE="market chain"）
	ops/local-data.sh restore $(if $(BACKUP),$(BACKUP) $(SERVICE))
