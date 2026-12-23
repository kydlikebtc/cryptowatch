"""推送通道（P2 规格 4.4）。实现在 `sentinelkit.notify`，这里保留 market 的导入路径与签名。

types.py       Channel 协议与 SendResult
dispatcher.py  调度器：过滤、有界队列、落库去重、关闭与排空（对外入口）
lanes.py       每个渠道一条队列 + 一个后台任务（渠道之间互不拖累）
retry.py       退避时长与带重试的发送循环
channels.py    按环境变量构造已配置的渠道
selftest.py    `notify-test` 子命令的实现函数
render.py      事件 → 标题 / 要点 / 背景 / 页脚（纯函数，未做渠道转义）
http.py        发 JSON、失败折成结果、密钥遮蔽
webhook.py     三个渠道共用的骨架（只发一次、不外抛、不泄露地址）
telegram.py / feishu.py / wecom.py   各渠道的请求体与响应判定
"""
