"""Builds a data dictionary. Descriptions come from DB comments when present, otherwise from naming conventions."""
import csv
import io

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.schemas import ColumnInfo, DictionaryEntry, SchemaInfo, TableInfo
from app.services.profiling import kind_of, qualified, quote_ident

# (word found in column name, description template). First match wins.
_HINTS = [
    ("email", "Email address of the {t}."),
    ("phone", "Phone number of the {t}."),
    ("country", "Country of the {t}."),
    ("city", "City of the {t}."),
    ("status", "Current status of the {t}."),
    ("segment", "Customer segment the {t} belongs to."),
    ("category", "Category the {t} belongs to."),
    ("price", "Price of the {t}."),
    ("amount", "Monetary amount for the {t}."),
    ("total", "Total value for the {t}."),
    ("quantity", "Number of units for the {t}."),
]


def _describe(table: TableInfo, col: ColumnInfo, fk_target: str | None) -> str:
    if col.comment:
        return col.comment
    t = table.name.replace("_", " ")
    entity = t[:-1] if t.endswith("s") and not t.endswith("ss") else t
    name = col.name.lower()
    words = col.name.replace("_", " ")

    if col.is_primary_key:
        return f"Unique identifier of each {entity}."
    if fk_target:
        return f"Links this {entity} to {fk_target}."
    for hint, template in _HINTS:
        if hint in name:
            return template.format(t=entity)
    if name.startswith(("is_", "has_")):
        return f"Yes/no flag: {words}."
    if kind_of(col.type) == "temporal":
        return f"Date or time: {words}."
    if name == "name" or name.endswith("_name"):
        return f"Name of the {entity}." if name == "name" else f"{words.capitalize()} of the {entity}."
    return f"{words.capitalize()} of the {entity}."


def _sample_values(engine: Engine, schema: str, table: str, col: ColumnInfo, limit: int = 5) -> list[str]:
    if kind_of(col.type) != "text":
        return []
    q = quote_ident(engine, col.name)
    sql = text(
        f"SELECT {q} FROM {qualified(engine, schema, table)} WHERE {q} IS NOT NULL "
        f"GROUP BY {q} ORDER BY COUNT(*) DESC LIMIT :n"
    )
    with engine.connect() as conn:
        return [str(v)[:60] for (v,) in conn.execute(sql, {"n": limit})]


def build_dictionary(engine: Engine, info: SchemaInfo, with_samples: bool = True) -> list[DictionaryEntry]:
    fk_map: dict[tuple[str, str], str] = {}
    for r in info.relationships:
        for src, dst in zip(r.from_columns, r.to_columns):
            fk_map[(r.from_table, src)] = f"{r.to_table}.{dst}"

    entries: list[DictionaryEntry] = []
    for table in info.tables:
        for col in table.columns:
            fk_target = fk_map.get((table.name, col.name))
            key = "PK" if col.is_primary_key else (f"FK -> {fk_target}" if fk_target else None)
            entries.append(
                DictionaryEntry(
                    table=table.name,
                    column=col.name,
                    type=col.type,
                    nullable=col.nullable,
                    key=key,
                    description=_describe(table, col, fk_target),
                    sample_values=_sample_values(engine, info.schema_name, table.name, col) if with_samples else [],
                )
            )
    return entries


def to_csv(entries: list[DictionaryEntry]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["table", "column", "type", "nullable", "key", "description", "sample_values"])
    for e in entries:
        writer.writerow([e.table, e.column, e.type, e.nullable, e.key or "", e.description, " | ".join(e.sample_values)])
    return buf.getvalue()
