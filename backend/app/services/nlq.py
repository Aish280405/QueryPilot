"""Natural language to SQL as a LangGraph pipeline.

retrieve -> generate -> validate -> execute -> insight
              ^____________|___________|
              (on a validation or execution error, go back to generate with the error, up to max attempts)
"""
import json
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.services import llm, retrieval, sqlguard
from app.services.context import SchemaContext

log = logging.getLogger(__name__)


class SQLDraft(BaseModel):
    sql: str | None = Field(None, description="A single PostgreSQL SELECT query, or null if the question cannot be answered")
    message: str | None = Field(None, description="Only when sql is null: a short explanation or clarifying question for the user")


class State(TypedDict, total=False):
    question: str
    history: list[dict]
    tables: list[str]
    schema_text: str
    sql: str
    safe_sql: str
    error: str
    message: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    attempts: int
    insight: str
    trace: list[dict]


SQL_SYSTEM = """You are a senior data analyst who writes PostgreSQL.
Write ONE read-only SELECT query that answers the user's question.

Rules:
- Use only the tables and columns listed in the schema. Never invent names.
- Only SELECT (CTEs allowed). No INSERT/UPDATE/DELETE/DDL, no semicolon-separated statements.
- Join using the listed relationships. Qualify columns with table aliases when joining.
- Give result columns short, readable aliases. Add ORDER BY when ranking or showing trends.
- For "top N" style questions use LIMIT. Otherwise do not add a LIMIT unless the user asks for one.
- Compare text case-insensitively with ILIKE or LOWER() unless the schema's example values show exact codes.
- Revenue/sales means summing the order or line-item money column; if there is a status column, think about whether cancelled or refunded rows should be excluded and say so only if you do.
- Time periods: resolve "last month", "this year" etc. relative to today's date given below. Use date_trunc for monthly or weekly grouping.
- If the question depends on earlier turns ("what about Germany?", "break that down by month"), build on the previous SQL.
- If the question cannot be answered from this schema, return sql = null and a short message saying why, or ask one clarifying question."""

INSIGHT_SYSTEM = """You explain query results to a business user in plain English.
Write 1 to 3 short sentences that directly answer the question. Use only numbers present in the data shown.
Do not mention SQL, tables or columns. If the data was cut off (truncated), say the figures cover only the rows shown."""


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _trace(state: State, step: str, detail: str) -> list[dict]:
    return [*state.get("trace", []), {"step": step, "detail": detail}]


# ---------------------------------------------------------------- nodes

def retrieve(state: State, config: RunnableConfig) -> State:
    ctx: SchemaContext = config["configurable"]["ctx"]
    canonical = {n.lower(): n for n in ctx.table_names}
    previous = {
        canonical[t]
        for turn in state.get("history", [])
        if turn.get("sql")
        for t in sqlguard.tables_used(turn["sql"])
        if t in canonical
    }

    tables = retrieval.select_tables(ctx, state["question"], previous)
    return {
        "tables": tables,
        "schema_text": retrieval.describe_schema(ctx, tables),
        "attempts": 0,
        "trace": _trace(state, "retrieve", f"Using tables: {', '.join(tables)}"),
    }


def generate(state: State, config: RunnableConfig) -> State:
    attempts = state.get("attempts", 0) + 1
    parts = [
        f"Today's date: {date.today().isoformat()}",
        f"SCHEMA\n{state['schema_text']}",
    ]
    history = state.get("history", [])
    if history:
        convo = "\n".join(
            f"Q: {t['question']}\nSQL: {t['sql']}" if t.get("sql") else f"Q: {t['question']}" for t in history[-4:]
        )
        parts.append(f"EARLIER TURNS IN THIS CONVERSATION\n{convo}")
    parts.append(f"QUESTION\n{state['question']}")
    if state.get("error"):
        parts.append(
            f"YOUR PREVIOUS ATTEMPT FAILED\nSQL:\n{state['sql']}\nError: {state['error']}\n"
            "Fix the problem and return a corrected query."
        )

    draft = llm.generate_structured(SQL_SYSTEM, "\n\n".join(parts), SQLDraft)
    update: State = {"attempts": attempts, "error": ""}
    if not (draft.sql and draft.sql.strip()):
        update["message"] = draft.message or "I couldn't work out how to answer that from this database."
        update["trace"] = _trace(state, "generate", "Model declined to write SQL")
    else:
        update["sql"] = draft.sql.strip()
        update["trace"] = _trace(state, "generate", f"Attempt {attempts}")
    return update


def validate(state: State, config: RunnableConfig) -> State:
    ctx: SchemaContext = config["configurable"]["ctx"]
    try:
        safe = sqlguard.validate_select(state["sql"], ctx.table_names, ctx.info.schema_name)
    except sqlguard.UnsafeSQL as exc:
        return {"error": str(exc), "trace": _trace(state, "validate", f"Rejected: {exc}")}
    return {"safe_sql": safe, "error": "", "trace": _trace(state, "validate", "Passed safety checks")}


def execute(state: State, config: RunnableConfig) -> State:
    engine: Engine = config["configurable"]["engine"]
    limit = settings.max_result_rows
    try:
        with engine.connect().execution_options(stream_results=True) as conn:
            # psycopg treats a bare % as a placeholder marker, so literal % (e.g. LIKE '%x%') must be doubled
            result = conn.exec_driver_sql(state["safe_sql"].replace("%", "%%"))
            columns = list(result.keys())
            fetched = result.fetchmany(limit + 1)
            result.close()
    except SQLAlchemyError as exc:
        message = str(getattr(exc, "orig", None) or exc).strip().splitlines()[0]
        return {"error": f"Database error: {message}", "trace": _trace(state, "execute", f"Failed: {message}")}

    truncated = len(fetched) > limit
    rows = [[_cell(v) for v in row] for row in fetched[:limit]]
    return {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "error": "",
        "trace": _trace(state, "execute", f"{len(rows)} rows" + (" (truncated)" if truncated else "")),
    }


def insight(state: State, config: RunnableConfig) -> State:
    if not state["rows"]:
        return {"insight": "The query ran fine but returned no rows.", "trace": _trace(state, "insight", "No rows")}
    shown = state["rows"][:30]
    payload = {
        "question": state["question"],
        "columns": state["columns"],
        "rows_shown": shown,
        "total_rows_returned": state["row_count"],
        "truncated": state["truncated"] or state["row_count"] > len(shown),
    }
    try:
        text = llm.generate_text(INSIGHT_SYSTEM, json.dumps(payload, default=str))
    except llm.LLMError as exc:  # the answer table is still useful without the summary
        log.warning("Insight generation failed: %s", exc)
        return {"insight": "", "trace": _trace(state, "insight", f"Skipped: {exc}")}
    return {"insight": text, "trace": _trace(state, "insight", "Done")}


# ---------------------------------------------------------------- routing

def _after_generate(state: State) -> str:
    return "end" if state.get("message") else "validate"


def _after_validate(state: State) -> str:
    if not state.get("error"):
        return "execute"
    return "generate" if state["attempts"] < settings.max_sql_attempts else "end"


def _after_execute(state: State) -> str:
    if not state.get("error"):
        return "insight"
    return "generate" if state["attempts"] < settings.max_sql_attempts else "end"


def _build():
    g = StateGraph(State)
    for name, fn in [("retrieve", retrieve), ("generate", generate), ("validate", validate),
                     ("execute", execute), ("insight", insight)]:
        g.add_node(name, fn)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_conditional_edges("generate", _after_generate, {"validate": "validate", "end": END})
    g.add_conditional_edges("validate", _after_validate, {"execute": "execute", "generate": "generate", "end": END})
    g.add_conditional_edges("execute", _after_execute, {"insight": "insight", "generate": "generate", "end": END})
    g.add_edge("insight", END)
    return g.compile()


_graph = _build()


def ask(question: str, engine: Engine, ctx: SchemaContext, history: list[dict]) -> State:
    return _graph.invoke(
        {"question": question, "history": history},
        config={"configurable": {"engine": engine, "ctx": ctx}},
    )
