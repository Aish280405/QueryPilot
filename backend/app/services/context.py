"""Schema + data dictionary for a connection, cached so we don't rediscover it on every question."""
import threading
import time
from dataclasses import dataclass, field

from sqlalchemy.engine import Engine

from app.config import settings
from app.schemas import DictionaryEntry, SchemaInfo
from app.services import dictionary, introspection


@dataclass
class SchemaContext:
    info: SchemaInfo
    entries: list[DictionaryEntry]
    built_at: float = field(default_factory=time.time)

    @property
    def table_names(self) -> set[str]:
        return {t.name for t in self.info.tables}


_cache: dict[tuple[int, str], SchemaContext] = {}
_lock = threading.Lock()


def get_context(connection_id: int, engine: Engine, schema: str = "public", refresh: bool = False) -> SchemaContext:
    key = (connection_id, schema)
    with _lock:
        cached = _cache.get(key)
        if cached and not refresh and time.time() - cached.built_at < settings.context_ttl_seconds:
            return cached

    info = introspection.discover_schema(engine, schema)
    entries = dictionary.build_dictionary(engine, info, with_samples=settings.send_sample_values)
    ctx = SchemaContext(info=info, entries=entries)
    with _lock:
        _cache[key] = ctx
    return ctx


def clear_context(connection_id: int) -> None:
    with _lock:
        for key in [k for k in _cache if k[0] == connection_id]:
            del _cache[key]
