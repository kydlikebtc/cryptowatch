"""运维告警（规格 08 第 5.2 节）：在中继进程里判断「有没有出问题」，推到单独的运维群。

判断放在这里，是因为它有全部块、各服务的数据源健康与登录审计，而且计算侧的服务挂掉时它还在。
告警是旁路：自己的线程、自己的事件循环，出任何错只记日志，公开口与写入口不受影响。

- `settings`   `RELAY_OPS_*` 环境变量
- `rules`      规则文件 `rules/ops_alerts_v1.json`
- `model`      各层之间传的数据
- `facts`      取数：块、数据源、登录、共享；`backup` 读备份状态文件，`disks` 看磁盘
- `evaluate`   纯函数：这一刻哪些事成立、哪些说不准；`publishers` 是块与服务的对应
- `book`       纯函数：越线 / 加重 / 提醒 / 恢复，决定这一轮发什么
- `texts`      消息文案
- `store`      告警与投递记录（`sentinelkit` 的 `DeliveryStore`），表在 `tables`
- `monitor`    一轮：取数 → 判断 → 记账 → 落库
- `runner`     后台线程：30 秒一轮、推送；`heartbeat` 是心跳，`status` 是给别处看的近况
- `opstest`    `admin ops-test` 命令
- `view`       管理后台「运维告警」等面板的数据

本模块不在这里导入任何子模块：`relay.config` 与 `relay.runtime` 都要用到其中几个，导入了会成环。
"""
