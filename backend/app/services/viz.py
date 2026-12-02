"""Chooses a chart for a query result using plain rules (no LLM call, so it is free and predictable)."""
import re
from typing import Any

from app.schemas import ChartSpec

_DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2})?([T ].*)?$")
_SHARE_WORDS = ("share", "percent", "proportion", "breakdown", "distribution", "split", "composition", "mix")
_MAX_BAR_CATEGORIES = 30
_MAX_PIE_SLICES = 6


def _kind(name: str, values: list[Any]) -> str:
    """'numeric', 'temporal', 'category' or 'empty'."""
    present = [v for v in values if v is not None]
    if not present:
        return "empty"
    if all(isinstance(v, str) and _DATE_RE.match(v) for v in present):
        return "temporal"
    lower = name.lower()
    is_id = lower == "id" or lower.endswith("_id")
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present) and not is_id:
        return "numeric"
    return "category"


def _title(columns: list[str], question: str | None) -> str:
    if question:
        return question.strip().rstrip("?").strip()[:90]
    return " by ".join(c.replace("_", " ") for c in columns[:2])


def _available(kinds: dict[str, str], columns: list[str], rows: list[list[Any]]) -> list[str]:
    numerics = [c for c in columns if kinds[c] == "numeric"]
    labels = [c for c in columns if kinds[c] in ("category", "temporal")]
    types: list[str] = []

    if len(rows) == 1 and numerics:
        types.append("metric")
    if len(rows) > 1 and numerics and labels:
        types.append("bar")
    if len(rows) > 1 and numerics and (any(kinds[c] == "temporal" for c in labels) or not labels):
        types.append("line")
    if len(numerics) >= 2 and len(rows) > 2:
        types.append("scatter")
    if labels and numerics and kinds[labels[0]] == "category":
        n_categories = len({r[columns.index(labels[0])] for r in rows})
        num_idx = columns.index(numerics[0])
        if 2 <= n_categories <= 12 and all((r[num_idx] or 0) >= 0 for r in rows):
            types.append("pie")
    types.append("table")
    return types


def suggest_chart(columns: list[str], rows: list[list[Any]], question: str | None = None, preferred: str | None = None) -> ChartSpec:
    title = _title(columns, question)
    if not rows or not columns:
        return ChartSpec(type="table", title=title, reason="No rows to chart.", available_types=["table"])

    kinds = {c: _kind(c, [r[i] for r in rows]) for i, c in enumerate(columns)}
    numerics = [c for c in columns if kinds[c] == "numeric"]
    non_numeric = [c for c in columns if kinds[c] in ("category", "temporal")]
    temporal = [c for c in columns if kinds[c] == "temporal"]
    available = _available(kinds, columns, rows)

    def spec(kind: str, x: str | None, y: list[str], series: str | None, reason: str) -> ChartSpec:
        if preferred and preferred in available and preferred != kind:
            kind, reason = preferred, f"Chart type chosen by you ({preferred})."
        return ChartSpec(type=kind, x=x, y=y, series=series, title=title, reason=reason, available_types=available)

    # a single row of numbers is a headline figure
    if len(rows) == 1 and numerics:
        return spec("metric", None, numerics, None, "A single row of numbers is shown as headline figures.")

    # time on one axis: line chart
    if temporal and numerics:
        x = temporal[0]
        others = [c for c in non_numeric if c != x]
        if others:
            return spec("line", x, numerics[:1], others[0], f"'{x}' is a date, so a line chart shows the trend, split by '{others[0]}'.")
        return spec("line", x, numerics[:4], None, f"'{x}' is a date, so a line chart shows the trend over time.")

    # two numbers and no labels: scatter
    if len(numerics) >= 2 and not non_numeric and len(rows) > 2:
        return spec("scatter", numerics[0], [numerics[1]], None, "Two numeric columns, so a scatter plot shows how they relate.")

    if non_numeric and numerics:
        x = non_numeric[0]
        n_categories = len({r[columns.index(x)] for r in rows})
        wants_share = bool(question) and any(w in question.lower() for w in _SHARE_WORDS)
        if len(non_numeric) >= 2:
            return spec("bar", x, numerics[:1], non_numeric[1], f"Two categories ('{x}', '{non_numeric[1]}') with a number, shown as grouped bars.")
        if "pie" in available and wants_share and n_categories <= _MAX_PIE_SLICES:
            return spec("pie", x, numerics[:1], None, "A small number of categories and a question about share, so a pie chart fits.")
        reason = f"Comparing '{numerics[0]}' across '{x}' categories."
        if n_categories > _MAX_BAR_CATEGORIES:
            reason += f" There are {n_categories} categories, so consider filtering to the top few."
        return spec("bar", x, numerics[:3], None, reason)

    return spec("table", None, [], None, "This data has no clear category/number structure to chart, so it is shown as a table.")
