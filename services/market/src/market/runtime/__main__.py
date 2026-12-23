"""`python -m market.runtime …`：与 `python -m market …` 等价（后者是规格里的入口名）。"""

from __future__ import annotations

import sys

from market.runtime.cli import main

if __name__ == "__main__":
    sys.exit(main())
