"""Discovers tables, columns, keys and relationships (declared and inferred)."""
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.schemas import ColumnInfo, Relationship, SchemaInfo, TableInfo

SYSTEM_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast"}


def list_schemas(engine: Engine) -> list[str]:
    return [s for s in inspect(engine).get_schema_names() if s not in SYSTEM_SCHEMAS and not s.startswith("pg_")]


def _estimated_rows(engine: Engine, schema: str) -> dict[str, int]:
    sql = text(
        """
        SELECT c.relname, c.reltuples::bigint
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema AND c.relkind IN ('r', 'p')
        """
    )
    with engine.connect() as conn:
        # reltuples is -1 (or 0) until the table has been analysed, meaning "unknown"
        return {name: int(n) for name, n in conn.execute(sql, {"schema": schema}) if n > 0}


def _singular(word: str) -> str:
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _infer_relationships(tables: list[TableInfo], declared: list[Relationship]) -> list[Relationship]:
    """Guess links like orders.customer_id -> customers.customer_id when no foreign key exists."""
    known = {(r.from_table, tuple(r.from_columns)) for r in declared}
    pk_by_table = {t.name: t.primary_key[0] for t in tables if len(t.primary_key) == 1}
    types = {(t.name, c.name): c.type for t in tables for c in t.columns}
    inferred: list[Relationship] = []

    for t in tables:
        for col in t.columns:
            if col.is_primary_key or not col.name.endswith("_id") or (t.name, (col.name,)) in known:
                continue
            prefix = col.name[: -len("_id")]
            for target, pk in pk_by_table.items():
                if target == t.name:
                    continue
                name_match = _singular(target) == prefix or target == prefix
                if name_match or pk == col.name:
                    if types[(target, pk)] == col.type:
                        inferred.append(
                            Relationship(
                                from_table=t.name,
                                from_columns=[col.name],
                                to_table=target,
                                to_columns=[pk],
                                kind="inferred",
                            )
                        )
                        break
    return inferred


def discover_schema(engine: Engine, schema: str = "public") -> SchemaInfo:
    insp = inspect(engine)
    if schema not in insp.get_schema_names():
        raise ValueError(f"Schema '{schema}' does not exist")

    rows = _estimated_rows(engine, schema)
    tables: list[TableInfo] = []
    declared: list[Relationship] = []

    for name in sorted(insp.get_table_names(schema=schema)):
        pk = insp.get_pk_constraint(name, schema=schema).get("constrained_columns", [])
        columns = [
            ColumnInfo(
                name=c["name"],
                type=str(c["type"]),
                nullable=c["nullable"],
                default=str(c["default"]) if c.get("default") is not None else None,
                comment=c.get("comment"),
                is_primary_key=c["name"] in pk,
            )
            for c in insp.get_columns(name, schema=schema)
        ]
        tables.append(
            TableInfo(
                name=name,
                comment=insp.get_table_comment(name, schema=schema).get("text"),
                estimated_rows=rows.get(name),
                columns=columns,
                primary_key=pk,
            )
        )
        for fk in insp.get_foreign_keys(name, schema=schema):
            declared.append(
                Relationship(
                    from_table=name,
                    from_columns=fk["constrained_columns"],
                    to_table=fk["referred_table"],
                    to_columns=fk["referred_columns"],
                    kind="declared",
                )
            )

    return SchemaInfo(schema_name=schema, tables=tables, relationships=declared + _infer_relationships(tables, declared))
