"""把本包的类以别的包的公开路径再导出。"""

from __future__ import annotations

__all__ = ["rehome"]


def rehome(module_name: str, *classes: type) -> None:
    """把 `classes` 的 `__module__` 改成 `module_name`（再导出它们的那个模块）。

    用在「类搬进了本包、但原来的导入路径还是它对外的正式名字」的场合：再导出的必须是**同一个类**
    （数据类按类型判等，另造子类会让两边的对象互不相等），而按 `__module__` 认定归属的签名锁、
    日志与 repr 又要继续指向原路径。只改这一个属性，类的字段、方法与行为不变。

    只在再导出的模块被导入时发生：没有导入那个模块的进程里，这些类仍然归 `sentinelkit`。
    本包自己的代码不许依赖 `__module__`。
    """
    for cls in classes:
        cls.__module__ = module_name
