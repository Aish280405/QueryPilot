"""Validates model-written SQL before it touches the database.

Defence in depth: this runs on top of the read-only session and statement timeout set in pg.py.
We execute the SQL that sqlglot regenerates from the parsed tree, not the raw text, so what was
checked is exactly what runs.
"""
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


class UnsafeSQL(ValueError):
    """The SQL is invalid or not allowed. The message is safe to show the model and the user."""


_BLOCKED_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Command", "Into", "Lock",
    "Copy", "Set", "TruncateTable", "Grant", "Transaction", "Commit", "Rollback", "Use", "Pragma",
)
_BLOCKED_NODES = tuple(getattr(exp, n) for n in _BLOCKED_NODE_NAMES if hasattr(exp, n))

_BLOCKED_FUNCTIONS = {"set_config", "current_setting", "nextval", "setval", "currval", "version"}
_BLOCKED_PREFIXES = ("pg_", "lo_", "dblink", "txid_")
_BLOCKED_SUFFIXES = ("_to_xml", "_to_xmlschema", "_to_xml_and_xmlschema")


def _function_name(node: exp.Func) -> str:
    name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
    return (name or "").lower()


def validate_select(sql: str, known_tables: set[str], schema: str = "public") -> str:
    """Returns normalised, safe SQL, or raises UnsafeSQL."""
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise UnsafeSQL("The query is empty.")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except SqlglotError as exc:
        raise UnsafeSQL(f"The SQL could not be parsed: {str(exc).splitlines()[0]}") from exc

    if len(statements) != 1:
        raise UnsafeSQL("Exactly one SQL statement is allowed.")
    stmt = statements[0]

    if not isinstance(stmt, (exp.Select, exp.SetOperation)):
        raise UnsafeSQL("Only SELECT queries are allowed.")

    known = {t.lower() for t in known_tables}
    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}

    for node in stmt.walk():
        if isinstance(node, _BLOCKED_NODES):
            raise UnsafeSQL(f"{type(node).__name__.upper()} is not allowed. Only read-only SELECT queries are permitted.")

        if isinstance(node, exp.Func):
            name = _function_name(node)
            if (
                name in _BLOCKED_FUNCTIONS
                or name.startswith(_BLOCKED_PREFIXES)
                or name.endswith(_BLOCKED_SUFFIXES)
            ):
                raise UnsafeSQL(f"The function '{name}' is not allowed.")

        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                continue  # table-valued function such as generate_series(); the function check covers it
            name = node.name.lower()
            if node.db and node.db.lower() != schema.lower():
                raise UnsafeSQL(f"Only tables in schema '{schema}' may be queried (found '{node.db}.{node.name}').")
            if node.catalog:
                raise UnsafeSQL("Cross-database references are not allowed.")
            if not node.db and name in cte_names:
                continue
            if name not in known:
                raise UnsafeSQL(f"Unknown table '{node.name}'. Available tables: {', '.join(sorted(known_tables))}.")

    return stmt.sql(dialect="postgres", pretty=True)


def tables_used(sql: str) -> set[str]:
    """Best-effort list of table names a query touches (used to carry context into follow-ups)."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return set()
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}
