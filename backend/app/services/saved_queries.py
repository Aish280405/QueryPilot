"""Re-runs SQL that was stored earlier (dashboard items, CSV exports). It is validated again every time."""
from typing import Any

from app.services import context, pg, runner, sqlguard
from app.storage import SavedConnection

EXPORT_ROW_LIMIT = 50_000


def run_saved(conn: SavedConnection, sql: str, limit: int, schema: str = "public") -> tuple[list[str], list[list[Any]], bool]:
    """Raises UnsafeSQL if the stored SQL no longer passes (e.g. a table was dropped), or SQLAlchemyError."""
    engine = pg.get_engine(conn)
    ctx = context.get_context(conn.id, engine, schema)
    safe = sqlguard.validate_select(sql, ctx.table_names, ctx.info.schema_name)
    return runner.run_select(engine, safe, limit)
