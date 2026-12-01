"""Data quality profiling: missing values, duplicates, inconsistencies."""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.schemas import ColumnInfo, ColumnProfile, Issue, TableInfo, TableProfile

NUMERIC_PREFIXES = ("INT", "BIGINT", "SMALLINT", "NUMERIC", "DECIMAL", "FLOAT", "REAL", "DOUBLE")
TEXT_PREFIXES = ("TEXT", "VARCHAR", "CHAR", "CITEXT")
TEMPORAL_PREFIXES = ("DATE", "TIMESTAMP")
# Numeric columns where a negative number is probably a mistake
NON_NEGATIVE_HINTS = ("price", "amount", "total", "quantity", "qty", "count", "age")


def kind_of(type_str: str) -> str:
    t = type_str.upper()
    if t.startswith(TEXT_PREFIXES):
        return "text"
    if t.startswith(NUMERIC_PREFIXES):
        return "numeric"
    if t.startswith(TEMPORAL_PREFIXES):
        return "temporal"
    return "other"


def quote_ident(engine: Engine, name: str) -> str:
    return engine.dialect.identifier_preparer.quote(name)


def qualified(engine: Engine, schema: str, table: str) -> str:
    return f"{quote_ident(engine, schema)}.{quote_ident(engine, table)}"


def _jsonable(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _column_selects(engine: Engine, columns: list[ColumnInfo]) -> list[tuple[str, str]]:
    """Builds (alias, sql expression) pairs for one combined stats query."""
    exprs: list[tuple[str, str]] = []
    for i, col in enumerate(columns):
        q = quote_ident(engine, col.name)
        kind = kind_of(col.type)
        exprs.append((f"nn{i}", f"COUNT({q})"))
        # DISTINCT on json/other unhashable types fails, so compare their text form
        exprs.append((f"d{i}", f"COUNT(DISTINCT CAST({q} AS TEXT))" if kind == "other" else f"COUNT(DISTINCT {q})"))
        if kind in ("numeric", "temporal"):
            exprs.append((f"min{i}", f"MIN({q})"))
            exprs.append((f"max{i}", f"MAX({q})"))
        if kind == "numeric":
            exprs.append((f"neg{i}", f"COUNT(*) FILTER (WHERE {q} < 0)"))
        if kind == "text":
            exprs.append((f"ws{i}", f"COUNT(*) FILTER (WHERE {q} <> BTRIM({q}))"))
            exprs.append((f"norm{i}", f"COUNT(DISTINCT LOWER(BTRIM({q})))"))
    return exprs


def _duplicate_rows(engine: Engine, qt: str, table: TableInfo) -> int:
    """Rows that repeat another row in every non-key column."""
    cols = [c for c in table.columns if not c.is_primary_key] or table.columns
    group = ", ".join(f"CAST({quote_ident(engine, c.name)} AS TEXT)" for c in cols)
    sql = f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) AS n FROM {qt} GROUP BY {group} HAVING COUNT(*) > 1) d"
    with engine.connect() as conn:
        return int(conn.execute(text(sql)).scalar_one())


def profile_table(engine: Engine, schema: str, table: TableInfo) -> TableProfile:
    qt = qualified(engine, schema, table.name)
    exprs = _column_selects(engine, table.columns)
    select = ", ".join(f'{expr} AS "{alias}"' for alias, expr in exprs)

    with engine.connect() as conn:
        total = int(conn.execute(text(f"SELECT COUNT(*) FROM {qt}")).scalar_one())
        stats = dict(conn.execute(text(f"SELECT {select} FROM {qt}")).mappings().one()) if total else {}

    duplicates = _duplicate_rows(engine, qt, table) if total else 0

    profiles: list[ColumnProfile] = []
    issues: list[Issue] = []

    if total == 0:
        issues.append(Issue(severity="info", message="Table is empty."))

    for i, col in enumerate(table.columns):
        if not total:
            profiles.append(ColumnProfile(name=col.name, type=col.type, null_count=0, null_pct=0, distinct_count=0))
            continue

        non_null = int(stats[f"nn{i}"])
        nulls = total - non_null
        pct = round(100 * nulls / total, 2)
        distinct = int(stats[f"d{i}"])
        profiles.append(
            ColumnProfile(
                name=col.name,
                type=col.type,
                null_count=nulls,
                null_pct=pct,
                distinct_count=distinct,
                min=_jsonable(stats.get(f"min{i}")),
                max=_jsonable(stats.get(f"max{i}")),
            )
        )

        if nulls:
            if pct >= 50:
                severity = "critical"
            elif pct >= 5:
                severity = "warning"
            else:
                severity = "info"
            issues.append(Issue(severity=severity, column=col.name, message=f"{nulls} missing values ({pct}%)."))

        if total > 1 and distinct == 1 and non_null == total:
            issues.append(Issue(severity="info", column=col.name, message="Every row has the same value."))

        if f"ws{i}" in stats and stats[f"ws{i}"]:
            issues.append(
                Issue(
                    severity="warning",
                    column=col.name,
                    message=f"{stats[f'ws{i}']} values have leading or trailing spaces.",
                )
            )

        if f"norm{i}" in stats:
            # Values that differ only by case/spacing, e.g. 'USA' and 'usa'
            raw_distinct = distinct
            normalised = int(stats[f"norm{i}"])
            if normalised < raw_distinct and raw_distinct <= max(50, total // 10):
                issues.append(
                    Issue(
                        severity="warning",
                        column=col.name,
                        message=(
                            f"Inconsistent formatting: {raw_distinct} distinct values collapse to "
                            f"{normalised} after ignoring case and spaces."
                        ),
                    )
                )

        if f"neg{i}" in stats and stats[f"neg{i}"] and any(h in col.name.lower() for h in NON_NEGATIVE_HINTS):
            issues.append(
                Issue(severity="warning", column=col.name, message=f"{stats[f'neg{i}']} negative values in '{col.name}'.")
            )

    if duplicates:
        issues.append(
            Issue(
                severity="warning",
                message=f"{duplicates} duplicate rows (identical in every column except the primary key).",
            )
        )

    order = {"critical": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda x: order[x.severity])
    return TableProfile(table=table.name, row_count=total, duplicate_rows=duplicates, columns=profiles, issues=issues)
