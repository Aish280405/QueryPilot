"""Runs already-validated SELECT SQL and returns JSON-friendly rows."""
import csv
import io
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.engine import Engine


def cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def run_select(engine: Engine, safe_sql: str, limit: int) -> tuple[list[str], list[list[Any]], bool]:
    """Returns (columns, rows, truncated). Raises SQLAlchemyError on database errors."""
    with engine.connect().execution_options(stream_results=True) as conn:
        # psycopg treats a bare % as a placeholder marker, so literal % (e.g. LIKE '%x%') must be doubled
        result = conn.exec_driver_sql(safe_sql.replace("%", "%%"))
        columns = list(result.keys())
        fetched = result.fetchmany(limit + 1)
        result.close()
    truncated = len(fetched) > limit
    return columns, [[cell(v) for v in row] for row in fetched[:limit]], truncated


def _safe_for_spreadsheet(value: Any) -> Any:
    """Stop Excel/Sheets from running a text cell such as '=HYPERLINK(...)' as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def to_csv(columns: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_safe_for_spreadsheet(v) for v in row])
    return buf.getvalue()
