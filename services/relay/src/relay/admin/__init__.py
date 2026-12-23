"""管理后台（P4 规格第 10 节）：中继进程内的第三个应用，独立端口、独立口令、独立来源白名单。

对外只有一个装配入口 `build(runtime, settings) -> AdminHandle{app, observer, close()}`，
由中继的启动流程在设置了 `RELAY_ADMIN_TOKEN` 时调用；公开应用与写入口都不认识这里的任何路由。

分工：

- `app`      装配：中间件、路由、静态产物
- `gate`     来源白名单与禁止缓存（在登录之前就拒绝）
- `auth`     口令登录、内存会话、限速
- `routes`   全部接口；订阅码与会话的操作直接调用 `relay.admin_ops`
- `audit`    管理操作审计（先记「开始」再执行）、登录审计与「疑似共享」提示
- `facts`    从块的信封里抽取周期、规则版本、数据源健康
- `stats`    数据健康；`archivestats` 只读地看归档库的体量
- `versions` 规则版本的旁路记录与汇总
- `store` / `tables`  自己的两张表（与登录库同一个文件）
"""

from __future__ import annotations

from relay.admin.app import AdminHandle, build

__all__ = ["AdminHandle", "build"]
