# Hyperliquid 夹具

2026-12-23 从公开只读接口小量录制（共约 220 权重，分多次），供
`services/chain/tests/collectors/hl/` 回放，单测不连网。

**已脱敏**：钱包地址、交易哈希、客户订单号全部换成散列出来的合成值，昵称去掉；同一个真实地址在一次生成里
对应同一个合成地址，所以跨文件、跨报文的对应关系还在。价格、数量、时刻、`tid` 是原值。

| 文件                                               | 来源                                                                                            |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `info/clearinghouseState_*.json`                   | `POST /info` 的账户状态：多头、空头、强平价为空、只持有其他标的、没有仓位                       |
| `info/userFillsByTime.json`                        | `aggregateByTime=true` 的 50 条连续明细，含反手、返佣（负手续费）与带前缀的第三方永续           |
| `info/userFillsByTime_liquidation_synthetic.json`  | **不是录制的**：录制期间没有取到真实强平样本，按官方文档的 `FillLiquidation` 结构构造           |
| `info/metaAndAssetCtxs.json`                       | 标的上下文，只留 BTC、ETH、HYPE 与一个已下架标的                                                |
| `leaderboard/leaderboard_sample.json`              | 排行榜静态文件的前 40 行，保留原文件的缩进格式                                                  |
| `ws/trades_session1.jsonl`、`trades_session2.jsonl` | 同一标的先后两次订阅成交流；第二次的首条快照 30 笔里有 28 笔与第一次重叠，用来验证断线补齐      |
| `ws/active_asset_ctx.jsonl`                        | 标的上下文订阅                                                                                  |
| `ws/clearinghouse_state.jsonl`                     | 用户级账户状态订阅                                                                              |
| `ws/errors.jsonl`                                  | 服务端的报错：不认识的订阅类型、地址不合法、重复订阅、重复退订                                  |

`.jsonl` 每行是 `{"recv_ms": 本机收到的时刻, "msg": 报文原文}`。重新录制后要再脱敏一次，
并确认文件里没有真实地址。
