"""`python -m chain <子命令>`；子命令与实现见 `chain.runtime.cli`。"""

from __future__ import annotations

import sys

from chain.runtime.cli import main

if __name__ == "__main__":
    sys.exit(main())
