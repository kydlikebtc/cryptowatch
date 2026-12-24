# relay（中继）

公开只读 API + SSE、带签名的写入口、订阅码与会话、管理 CLI，以及 P4 的块归档、快照回放与管理后台。
接口以 `docs/03-P0-实现规格.md` 第 5 节、`docs/04-P1-实现规格.md` 第 4、5 节（实时价通道、六个新块）与
`docs/07-P4-实现规格.md` 第 1.5、10、11 节为准，本文件只记录规格没写到的实现细节。

## 运行

```bash
# 公开应用、写入口（设了 RELAY_ADMIN_TOKEN 时再加管理后台）同进程，共享块存储与 SSE 广播；
# 密钥缺失会直接退出，退出码 2
RELAY_CODE_PEPPER=... RELAY_INGEST_SECRET=... uv run python -m relay serve

# 管理命令（只需要 RELAY_DB_URL、RELAY_CODE_PEPPER、RELAY_CODE_PREFIX，要和服务用同一套）
uv run python -m relay admin codes create --label 张三 --days 30 --devices 3 [--count 5] [--note 备注]
uv run python -m relay admin codes list [--json]
uv run python -m relay admin codes revoke <id>          # 同时踢掉该码的全部会话
uv run python -m relay admin codes extend <id> --days 30  # 未过期：顺延；已过期：从现在起算
uv run python -m relay admin codes restore <id>         # 恢复误吊销；不改到期日，设备要重新登录
uv run python -m relay admin codes edit <id> [--devices 2] [--label 标签] [--note 备注]  # 调低上限不立即踢人
uv run python -m relay admin sessions list [--code-id <id>] [--json]
uv run python -m relay admin sessions kick <id>
uv run python -m relay admin audit logins [--hours 24] [--code-id <id>]  # 登录记录，末尾列出疑似共享
uv run python -m relay admin ops-test --channel telegram|feishu|wecom    # 给运维群发一条测试消息，不碰数据库
```

- `codes create` 的标准输出**只有明文订阅码，每行一个**（之后无法找回）；日志走标准错误，不含明文。
- 退出码：0 成功；1 目标不存在 / 数据库或端口出错 / 审计写不进去（操作没有执行）/ 测试消息没送达；2 用法或配置错误。
- `relay.public:app` 与 `relay.ingest:app` 也可以单独交给 uvicorn，但分开两个进程时不共享内存，
  写入口收到的块公开应用看不到（直到重启从盘加载），也没有归档、回放与管理后台。正式运行请用 `serve`。

## 环境变量

规格第 8 节的变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RELAY_CODE_PEPPER` | 必填 | 订阅码哈希的 pepper。更换它等于作废全部已发订阅码 |
| `RELAY_INGEST_SECRET` | 必填 | 写入口 HMAC 密钥，与发布器一致 |
| `RELAY_DB_URL` | `sqlite:///data/relay.db` | |
| `RELAY_DATA_DIR` | `data` | 块文件在 `<目录>/blocks/<name>.json` |
| `RELAY_CODE_PREFIX` | `DESK` | 1-12 位字母数字 |
| `RELAY_INGEST_ALLOW_IPS` | 空（不限制） | 逗号分隔的 IP / CIDR；只看直连对端 |
| `RELAY_COOKIE_SECURE` | `true` | 仅本地开发设 `false` |
| `RELAY_EVICTION_POLICY` | `least_recently_active` | 或 `oldest_login` |
| `RELAY_TRUSTED_PROXIES` | 空 | 逗号分隔的 IP / CIDR；只有直连对端在其中才信任 `X-Forwarded-For` |
| `RELAY_STATIC_DIR` | 空 | 设置后托管前端产物并做 SPA 回退 |
| `RELAY_PUBLIC_PORT` / `RELAY_INGEST_PORT` | `8080` / `8081` | |

本实现新增（都有默认值）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RELAY_PUBLIC_HOST` / `RELAY_INGEST_HOST` | `0.0.0.0` / `127.0.0.1` | 容器里写入口要让 squeeze 访问到时，把后者改成容器网络地址 |
| `RELAY_LOGIN_IP_LIMIT` / `RELAY_LOGIN_GLOBAL_LIMIT` / `RELAY_LOGIN_WINDOW_S` | `10` / `300` / `600` | 登录限速 |
| `RELAY_LAST_SEEN_THROTTLE_S` | `30` | `last_seen_at` 刷新节流 |
| `RELAY_COOKIE_MAX_AGE_S` | `15552000`（180 天） | Cookie 寿命上限；会话是否有效始终由服务端判定 |
| `RELAY_INGEST_WINDOW_S` / `RELAY_INGEST_MAX_BODY_BYTES` | `60` / `5242880` | 写入口时间窗与请求体上限 |
| `RELAY_SSE_PING_S` / `RELAY_SSE_QUEUE_SIZE` / `RELAY_SSE_MAX_SUBSCRIBERS` | `20` / `32` / `2000` | SSE 心跳、每订阅者队列、订阅者上限 |
| `RELAY_HSTS_MAX_AGE_S` / `RELAY_CSP` | `31536000` / 见 `config.py` | 安全头 |
| `RELAY_LOGIN_MAX_BODY_BYTES` / `RELAY_MAX_CODE_CHARS` | `4096` / `64` | 登录请求体与订阅码长度上限 |
| `RELAY_SSE_MAX_PER_SESSION` | `4` | 同一会话最多几条 SSE；超出返回 429 `too_many_streams` |
| `RELAY_AUDIT_RETENTION_DAYS` / `RELAY_AUDIT_PRUNE_INTERVAL_S` | `30` / `3600` | `login_audit` 保留天数与清理的最小间隔（登录时顺带清理） |
| `RELAY_AUDIT_RATE_LIMITED_MAX_IPS` | `100` | 被限速尝试的审计合并表最多跟踪多少个 IP，超出的只记日志 |
| `RELAY_INGEST_REPLAY_CACHE_SIZE` | `1024` | 写入口防重放缓存的条数 |
| `RELAY_CLIENT_IP_WARNING_INTERVAL_S` | `300` | `client_ip_not_preserved` 告警的节流间隔 |
| `RELAY_INGEST_PRICE_REPLAY_CACHE_SIZE` | `1024` | 实时价防重放缓存的硬上限；平时按时间窗清理，每秒一条时约 `2×窗口秒数` 条 |
| `RELAY_PRICE_MAX_BODY_BYTES` | `1024` | `/ingest/price` 请求体上限 |
| `RELAY_PRICE_MAX_SYMBOLS` | `16` | 内存里最多保存多少个标的的最新价 |
| `RELAY_PRICE_LOG_INTERVAL_S` | `60` | 实时价汇总日志（`price_ingest_summary`）的最小间隔；逐条只记 debug |

P4 新增（规格 `07` 第 14 节）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RELAY_ARCHIVE_ENABLED` | `true` | 关掉后不归档，也没有回放接口 |
| `RELAY_ARCHIVE_DB_URL` | `sqlite:///data/relay_archive.db` | 不能与 `RELAY_DB_URL` 相同；相对路径相对进程的工作目录，容器里要写成数据卷里的绝对路径 |
| `RELAY_ARCHIVE_BLOCKS` | 空（全部） | 逗号分隔的块名，只归档这些 |
| `RELAY_ARCHIVE_STEP_OVERRIDES` | `panorama=300` | `块名=秒数`，逗号分隔：这个块最密多久存一份。设成空串等于没设置；要取消限频写 `panorama=1` |
| `RELAY_ARCHIVE_MAX_BODY_BYTES` | `1048576` | 单块超过这个体积就不归档（计数并告警） |
| `RELAY_ARCHIVE_FULL_DAYS` / `_MID_DAYS` / `_MAX_DAYS` | `7` / `30` / `365` | 全留 → 中档 → 粗档 → 删除；必须一档比一档长 |
| `RELAY_ARCHIVE_MID_STEP_S` / `_COARSE_STEP_S` | `300` / `3600` | 中档、粗档各隔多久留一份 |
| `RELAY_HISTORY_ENABLED` | `true` | 关掉后照常归档，只是没有回放接口 |
| `RELAY_HISTORY_MAX_DAYS` / `RELAY_HISTORY_RATE_PER_MIN` | `30` / `600` | 订阅用户可回看的天数；每个会话每分钟的请求上限 |
| `RELAY_ADMIN_TOKEN` | 不设置 | 管理后台口令。**不启用就完全不要设置这个变量**，设成空串会启动报错 |
| `RELAY_ADMIN_HOST` / `RELAY_ADMIN_PORT` | `127.0.0.1` / `8082` | 管理后台自己的监听地址，不许经公网反代 |
| `RELAY_ADMIN_ALLOW_IPS` | 空（只接受回环来源） | 逗号分隔的 IP / CIDR，只看直连对端。一旦填写就以填的为准，回环地址也要自己写进去 |
| `RELAY_ADMIN_STATIC_DIR` | 空 | 管理后台的前端产物目录；不设只有接口 |
| `RELAY_ADMIN_SESSION_TTL_S` | `43200` | 管理会话时长；会话只在内存里，重启即失效 |

P5 新增（运维告警，规格 `08` 第 5.2 节）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RELAY_OPS_ENABLED` | `true` | 关掉后不判断、不发送、不发心跳 |
| `RELAY_OPS_TELEGRAM_BOT_TOKEN` / `RELAY_OPS_TELEGRAM_CHAT_ID` | 空 | 必须同时填写或同时留空 |
| `RELAY_OPS_FEISHU_WEBHOOK` / `RELAY_OPS_FEISHU_SECRET` | 空 | 开了签名校验才填后一项 |
| `RELAY_OPS_WECOM_WEBHOOK` | 空 | |
| `RELAY_OPS_HTTP_PROXY` | 空 | 发告警与心跳用的代理 |
| `RELAY_OPS_HEARTBEAT_URL` | 空 | 每分钟访问一次的外部监控地址，当密钥保管 |
| `RELAY_OPS_BACKUP_STATUS_PATH` | 空（compose 里是 `/data/backup.status.json`） | 备份脚本写的状态文件；留空就不看备份 |

这一组填错时中继拒绝启动，与其他变量一致。告警阈值在 `src/relay/opsalert/rules/ops_alerts_v1.json`，改值要换 `rule_version`。

`RELAY_CODE_PEPPER` / `RELAY_INGEST_SECRET` 为空、仍是 `CHANGE_ME…` 占位值或不足 32 个字符时启动即报错；
`RELAY_ADMIN_TOKEN` 设了就按同样的标准检查。

## 规格之外的约定

- **`/api/me` 的 `expires_at`** 是 ISO-8601 UTC 字符串（`2027-02-14T08:00:00Z`）；库里的时间列都是 UTC 毫秒整数。
- **错误体**一律 `{"error": "<code>"}`。规格之外的错误码：`bad_origin`(403)、`unsupported_media_type`(415)、
  `payload_too_large`(413)、`rate_limited`(429，带 `Retry-After`)、`unknown_block`(404)、`not_found`(404)、
  `method_not_allowed`(405)、`stream_busy`(503)、`internal`(500)；
  写入口：`ip_not_allowed`(403)、`bad_signature`(401，签名错误与时间戳超窗不区分)、`invalid_envelope`(422)、
  `hash_mismatch`(422)、`storage_failed`(500)、`replayed`(409)；SSE：`too_many_streams`(429)。
- **块接口**的 200 与 304 都带 `X-Generated-Ms`（当前这份数据的生成时刻）。ETag 只看内容哈希，
  内容没变但重新算过时客户端靠这个头更新数据年龄。
- **写入口防重放**：一个签名被接受并改变了块之后，时间窗内再次出现且会改变当前块时返回 409 `replayed`
  （内容与生成时刻都没变的重试仍是 200）。`generated_ms` 比当前块更旧的推送只告警不拒绝（回放夹具依赖它）。
- **登录审计**：规格写的是「所有尝试写 login_audit」。被限速挡掉的尝试改为每个 IP 每个限速窗口只写一条
  （`result=rate_limited`），其余只进日志并计数，避免被人用垃圾请求写满磁盘；超过保留期的记录在登录时顺带清理。
  成功的行带 `session_id` 与 `evicted`；验码通过但建会话失败时审计行仍在，`session_id` 为空。
- **疑似共享**的门槛在 `src/relay/rules/sharing_v1.json`，管理后台、命令行与运维告警用同一套；改值要换版本号。
- **请求统计**只在内存里按分钟计数，不记订阅码与 IP，重启清零；`/healthz` 不计。
- **真实客户端 IP**：经可信代理解析出的客户端地址仍是内网 / 回环地址时打 `client_ip_not_preserved` 告警
  （通常是 Docker 改写了源地址），此时按 IP 的限速会把所有用户算成一个人。
- **写入口成功**返回 200 `{"ok": true, "block": "<name>", "content_hash": "<hash>"}`。
  内容与 `generated_ms` 都没变的重复推送同样返回 200，但不重写、不广播。
- **登录请求体格式不对**（不是 JSON、没有 `code`、过长）按 `invalid_code` 处理，同样计入限速与审计。
- **限速**只统计被放行的尝试（被 429 的请求不占名额）；IPv6 按 /64 归并；状态在内存里，重启清零。
- **SSE**：连接后先发一条注释 `: connected`，再把当前已有的每个块各发一条 `block` 事件，之后才是增量；
  `ping` 的 data 是 `{"ts_ms": ...}`。跟不上的订阅者会被服务端关流（重连即可拿到最新状态）；
  每次心跳复查会话，被踢 / 过期 / 吊销后最多一个心跳周期内断流。
- **设备淘汰**在一个串行事务里完成；若设备上限被调低（网页与命令行都能改），不立即踢人，下次登录会一次踢到上限以内。
  过期或被吊销的订阅码，其会话在下次请求时被删除。
- **静态托管**：`/api/*` 与带扩展名的路径不存在时返回 404，其余回退到 `index.html`（`Cache-Control: no-cache`）。
- **客户端 IP**：uvicorn 的 `proxy_headers` 被关闭，由本服务按 `RELAY_TRUSTED_PROXIES` 从右往左解析 XFF。
- **进程退出**：SIGINT 优雅退出码 0；SIGTERM 优雅关闭、收尾之后以 143 结束（收尾完再把信号重放一次）。
  在途请求最多等 3 秒，到点后还开着的事件流由服务端正常结束（日志 `response_cut_at_shutdown`）。
  收尾见下面「P4：装配与停机」。

## P1：六个新块与实时价通道

- **新块**（`market` / `derivatives` / `structure` / `options` / `ladder` / `macro`）不需要中继改代码：
  写入口、落盘、SSE、`/api/blocks/{name}` 都只认契约注册表 `BLOCK_SPECS`，`tests/test_terminal_blocks.py` 用契约样例锁住往返。
- **`POST /ingest/price`**（写入口应用，不对公网）：请求体是契约 `PriceTick` 的 JSON `{symbol, price, ts_ms}`，
  签名与块推送同一套（`X-Timestamp` / `X-Signature`，block 名固定 `price`），IP 白名单与时间窗照旧。
  成功返回 200 `{"ok": true, "block": "price", "symbol": "BTC", "changed": true|false}`。
  错误码：`ip_not_allowed`(403)、`payload_too_large`(413)、`bad_signature`(401)、`invalid_price`(422，
  含 `ts_ms` 超前本机时钟一个时间窗以上)、`replayed`(409)、`symbol_limit`(422，新标的超出 `RELAY_PRICE_MAX_SYMBOLS`)。
- **价格只在内存**：每个标的一条最新价，不落盘，重启后为空（直到下一次推送）。
- **价格的防重放**：单独一个缓存（不占块的名额），签名寿命 `2×RELAY_INGEST_WINDOW_S`，过期的随写入清掉，
  再加 `RELAY_INGEST_PRICE_REPLAY_CACHE_SIZE` 作硬上限。用过的签名再来返回 409；与当前最新价完全相同的原样重发返回 200
  `changed=false`。另外，`ts_ms` 比当前最新价更早的推送一律忽略（200 `changed=false`，不广播）——
  即使缓存被突发流量挤掉了旧签名，重放也无法把价格改回旧值。`ts_ms` 相同而价格不同以后到的为准。
- **SSE `event: price`**：data 是 `{"symbol": "BTC", "price": 97412.5, "ts_ms": 1797674400000}`。
  连接后在各块的 `block` 事件之后补发每个标的的当前最新价。价格不进订阅者的块队列，每个订阅者每个标的只有一个
  「最新价」槽位，新价覆盖还没发出去的旧价：慢消费者只会收到最新一条，不堆积、也不会因为价格被关流；块事件优先于价格发出。
- **`GET /api/price?symbol=BTC`**（兜底轮询）：需要登录（401 `unauthorized`）；`symbol` 缺失或不合法 400 `bad_symbol`
  （大小写不敏感，按大写匹配）；还没有该标的的价格 503 `no_data`；有则 200 返回 `PriceTick`，`Cache-Control: no-store`。
  接口不判断价格新旧，由前端按 `ts_ms` 显示「价格延迟」。

## P4：装配与停机

- **接线都在 `relay/serve.py` 的 `assemble`**：按配置构造归档（`relay.archive.build`）与管理后台（`relay.admin.build`），
  把两者的观察者挂到写入口，把回放路由传给公开应用。两者都关掉时就是原来的两个服务。
  任何一个端口绑不上，整个进程都退出（和原来两个端口时一样）。
- **管理路由只在管理端口上**：公开应用与写入口没有任何 `/admin` 路由。公开端口托管了前端时，访问 `/admin…`
  得到的是主站首页（前端路由回退），不是管理后台。
- **归档不影响写入口**：归档库打不开、写不进、很慢都只丢归档并记日志，回放接口返回 503 `archive_unavailable`。
  只有 `RELAY_ARCHIVE_DB_URL` 不是合法的数据库地址时才拒绝启动（退出码 2）。
- **回放接口**：`GET /api/history/index` 与 `GET /api/history/{name}?at=<毫秒>`，都要登录。错误码：`bad_at`(400)、
  `out_of_range`(403)、`unknown_block`(404)、`no_snapshot`(404)、`rate_limited`(429，带 `Retry-After`)、`archive_unavailable`(503)。
  允许回看的下限随时间前移，所以 `index` 给出的起点比下限晚 10 分钟并取整到分钟：页面拿到范围后停留一会儿再取最左端不会被拒。
- **停机顺序**：全部服务停下（≤3 秒）→ 「块已接受」的通知送完（≤5 秒）→ 管理后台写完（≤5 秒）→ 归档落完（≤10 秒）→ 关登录库。
  平时整个过程不到 1 秒，有页面开着时约 3 秒；括号里是库卡死时的上限，合计约 23 秒，
  容器的停止宽限期要比它长，否则最坏情况下会被强杀。每一步的结果看日志 `serve_cleaning_up`、
  `block_notify_drain_timeout`、`admin_closed`、`archive_closed`（带计数与 `clean`）、`serve_stopped`。

## 未核实项

- 反向代理（Caddy）是否原样透传 `Host` 头：Origin 同源检查依赖它。
- `Strict-Transport-Security` 目前不带 `includeSubDomains` / `preload`，是否需要由部署方决定。
- Docker 部署下客户端源地址是否被保留没有实测，见上面的 `client_ip_not_preserved`。
- 防重放缓存在内存里，重启后清空。
- 实时价通道只做了进程内（ASGI）测试，含发布器 `publish.Publisher.publish_price` 的对接；没有和真实的 market 服务联调。
- 经 Caddy 反代时每秒一条的 `event: price` 是否被缓冲没有实测（响应已带 `X-Accel-Buffering: no`，Caddy 对 SSE 默认即时刷新）。

- 归档的实际体量要上线后用 7 天真实数据量出来；`panorama` 块的限频还没有用真实数据试过。
- 经容器端口转发进来的连接在管理后台看到的来源地址没有实测，部署时确认后再填 `RELAY_ADMIN_ALLOW_IPS`。

## 测试

```bash
uv run pytest services/relay --no-cov      # 只跑本包
uv run pytest                              # 全仓 + 覆盖率门槛
```

`test_serve.py` 与 `test_serve_process.py` 里各有一个真的绑定本地端口的用例；环境不允许监听端口时会自动跳过。
后者起一个真实进程（用 127.0.0.1 的 20000–20099 端口），验证带着打开的事件流收到 SIGTERM 时归档照样落完。
