"""`python -m market.p4 <命令>`；实现在 `market.p4.cli`。"""

from __future__ import annotations

import sys

from market.p4.cli import main

if __name__ == "__main__":
    sys.exit(main())
