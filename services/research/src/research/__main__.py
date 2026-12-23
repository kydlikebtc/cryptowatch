"""`python -m research <命令>` 的入口；实现在 `research.cli`。"""

from __future__ import annotations

import sys

from research.cli import main

if __name__ == "__main__":
    sys.exit(main())
