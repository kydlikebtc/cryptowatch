"""存储：SQLAlchemy 2.0 + SQLite，仓储模式。"""

from squeeze.storage.archive import ArchiveRepo
from squeeze.storage.engine import create_db_engine, open_read_only
from squeeze.storage.errors import StorageError
from squeeze.storage.records import (
    NO_BENCHMARK,
    ArchiveReport,
    Benchmark,
    BenchmarkGap,
    ContractKey,
    OutcomeValues,
    PruneReport,
    RoundPrices,
    RunRecord,
    ScoreInputs,
    SignalDraft,
    SignalKey,
    StageSpell,
    StoredSignal,
)
from squeeze.storage.repo import SqueezeRepo

__all__ = [
    "NO_BENCHMARK",
    "ArchiveRepo",
    "ArchiveReport",
    "Benchmark",
    "BenchmarkGap",
    "ContractKey",
    "OutcomeValues",
    "PruneReport",
    "RoundPrices",
    "RunRecord",
    "ScoreInputs",
    "SignalDraft",
    "SignalKey",
    "SqueezeRepo",
    "StageSpell",
    "StorageError",
    "StoredSignal",
    "create_db_engine",
    "open_read_only",
]
