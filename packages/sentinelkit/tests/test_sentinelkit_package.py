"""包能被导入（骨架阶段的占位检查，有真实测试后可删）。"""

import sentinelkit


def test_package_has_docstring() -> None:
    assert sentinelkit.__doc__
