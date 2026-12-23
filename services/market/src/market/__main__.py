"""`python -m market <run|once|replay|backfill|history-replay|notify-test>`。

规格里的入口名；实现在 `market.runtime.cli`（P2 的两个子命令在 `market.runtime.cli_p2`）。
"""

from __future__ import annotations

import sys

from market.runtime.cli import main

if __name__ == "__main__":
    sys.exit(main())
