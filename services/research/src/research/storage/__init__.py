"""研究库（P4 规格 4.1）：表结构、仓储与打开入口。整库可以重建，不参与任何自动清理。"""

from research.storage.engine import ResearchStore, open_store
from research.storage.events import EventRepo
from research.storage.panels import PanelMeta, PanelRepo
from research.storage.runs import RunKind, RunRecord, RunRepo
from research.storage.series import Cursor, SeriesCoverage, SeriesRepo

__all__ = [
    "Cursor",
    "EventRepo",
    "PanelMeta",
    "PanelRepo",
    "ResearchStore",
    "RunKind",
    "RunRecord",
    "RunRepo",
    "SeriesCoverage",
    "SeriesRepo",
    "open_store",
]
