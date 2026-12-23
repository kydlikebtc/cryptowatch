# 加密交易台（P0 + P1 + P2）的常用命令入口。所有目标都在仓库根执行；`make help` 查看说明。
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
# `make notify-test` 要自检的推送渠道（必填）：telegram、feishu 或 wecom。
# 故意不叫 NOTIFY_CHANNEL：NOTIFY_* 留给 $(ENV_FILE) 里那几个服务读取的推送变量。
CHANNEL ?=

# 把 $(ENV_FILE) 里的变量导出给后面的命令。
WITH_ENV = set -a && . "$(abspath $(ENV_FILE))" && set +a &&

.PHONY: help setup env test test-py test-web test-ops lint lint-py lint-web lint-ops \
	dev dev-relay dev-web dev-mock seed seed-squeeze seed-market code once \
	market-run market-once market-backfill history-replay notify-test \
	e2e build-web schema compose-config

help: ## 列出全部目标
	@grep -hE '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*## "} {printf "  %-16s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- 安装
setup: env ## 安装 Python 与前端依赖，并生成本地 .env.dev
	$(UV) sync
	$(PNPM) -C $(WEB_DIR) install --frozen-lockfile

env: $(ENV_FILE) ## 仅生成本地环境变量文件（已存在则跳过）

$(ENV_FILE):
	ops/gen-dev-env.sh $(ENV_TEMPLATE) $(ENV_FILE)

# ---------------------------------------------------------------- 测试
test: test-py test-web test-ops ## 跑全部测试（Python、前端、运维脚本）

test-py: ## pytest（含全仓覆盖率门槛 80%）
	$(UV) run pytest

test-web: ## vitest（含覆盖率门槛）
	$(PNPM) -C $(WEB_DIR) test

test-ops: ## 运维脚本的黑盒测试
	bash ops/tests/test_backup.sh
	bash ops/tests/test_gen_dev_env.sh
	bash ops/tests/test_market_healthcheck.sh
	bash ops/tests/test_chain_healthcheck.sh
	bash ops/tests/test_compose.sh
	bash ops/tests/test_env_templates.sh
	bash ops/tests/test_makefile.sh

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
	bash -n ops/gen-dev-env.sh
	bash -n ops/tests/test_backup.sh
	bash -n ops/tests/test_gen_dev_env.sh
	bash -n ops/tests/test_market_healthcheck.sh
	bash -n ops/tests/test_chain_healthcheck.sh
	bash -n ops/tests/test_compose.sh
	bash -n ops/tests/test_env_templates.sh
	bash -n ops/tests/test_makefile.sh
	$(UV) run ruff check ops/market-healthcheck.py
	$(UV) run ruff format --check ops/market-healthcheck.py
	$(UV) run mypy --strict ops/market-healthcheck.py
	$(UV) run ruff check ops/chain-healthcheck.py
	$(UV) run ruff format --check ops/chain-healthcheck.py
	$(UV) run mypy --strict ops/chain-healthcheck.py
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck ops/backup.sh ops/gen-dev-env.sh ops/tests/*.sh; \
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

# ---------------------------------------------------------------- 行情服务（P1）
# 三个目标都只访问公开只读行情接口，不需要任何交易所密钥；直连不了时在 $(ENV_FILE) 里填 MARKET_HTTP_PROXY。
market-backfill: $(ENV_FILE) ## 回补 63 天 1m K 线到本地行情库（会访问外网，首次运行前先做）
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
		echo "用法：make history-replay HISTORY_FROM=YYYY-MM-DD HISTORY_TO=YYYY-MM-DD [HISTORY_OUT=事件流输出路径.jsonl]（日期按 UTC）" >&2; \
		exit 2; }
	$(WITH_ENV) $(UV) run python -m market history-replay \
		--from "$(HISTORY_FROM)" --to "$(HISTORY_TO)"$(if $(HISTORY_OUT), --out "$(HISTORY_OUT)")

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

chain-run: $(ENV_FILE) ## 链上服务常驻：按周期发布六个块（会访问外网，需先起中继）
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

seed-chain: $(ENV_FILE) ## 只灌链上服务的六个块（样例夹具；`make seed` 不含它们，需先起中继）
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
