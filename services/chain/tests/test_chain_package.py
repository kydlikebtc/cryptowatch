"""包能被导入（骨架阶段的占位检查，有真实测试后可删）。"""

import chain


def test_package_has_docstring() -> None:
    assert chain.__doc__
