"""Business insights. All numbers are computed here in code; Gemini is only asked to explain them afterwards."""
import json
import logging
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.schemas import (
    Anomaly, DimensionRef, InsightReport, MetricSpec, MetricSuggestion, PeriodValue, SegmentInsight, SegmentStat,
)
from app.services import llm
from app.services.context import SchemaContext
from app.services.profiling import kind_of, qualified, quote_ident

log = logging.getLogger(__name__)

_GRAINS = {  # sql date_trunc unit, pandas frequency, one period, one year back (same weekday for day/week)
    "day": ("day", "D", pd.DateOffset(days=1), pd.DateOffset(days=364)),
    "week": ("week", "W-MON", pd.DateOffset(weeks=1), pd.DateOffset(weeks=52)),
    "month": ("month", "MS", pd.DateOffset(months=1), pd.DateOffset(months=12)),
}
_MEASURE_HINTS = ("revenue", "sales", "total", "amount", "price", "profit", "cost", "spend", "value")
_DATE_HINTS = ("order_date", "created", "date", "time")
MAX_SEGMENTS = 200
MIN_PERIODS = 3
ANOMALY_Z = 3.0


# ------------------------------------------------------------------ metric resolution and SQL

class _Resolved:
    """A MetricSpec checked against the real schema, so every identifier we put in SQL is known-good."""

    def __init__(self, engine: Engine, ctx: SchemaContext, spec: MetricSpec):
        self.engine, self.ctx, self.spec = engine, ctx, spec
        tables = {t.name: t for t in ctx.info.tables}
        if spec.table not in tables:
            raise ValueError(f"Unknown table '{spec.table}'")
        self.base = tables[spec.table]
        cols = {c.name: c for c in self.base.columns}

        if spec.date_column not in cols or kind_of(cols[spec.date_column].type) != "temporal":
            raise ValueError(f"'{spec.date_column}' is not a date or timestamp column of '{spec.table}'")
        if spec.agg in ("sum", "avg"):
            if not spec.value_column or spec.value_column not in cols:
                raise ValueError(f"'{spec.agg}' needs a value_column that exists on '{spec.table}'")
            if kind_of(cols[spec.value_column].type) != "numeric":
                raise ValueError(f"'{spec.value_column}' is not numeric")
        for f in spec.filters:
            if f.column not in cols:
                raise ValueError(f"Filter column '{f.column}' does not exist on '{spec.table}'")

        self.joins: dict[str, tuple[str, str, str]] = {}  # table -> (alias, base column, parent column)
        for d in spec.dimensions:
            self._check_dimension(d, tables, cols)

        self.label = spec.label or self._default_label()

    def _check_dimension(self, d: DimensionRef, tables, base_cols) -> None:
        if d.table is None or d.table == self.spec.table:
            if d.column not in base_cols:
                raise ValueError(f"Dimension column '{d.column}' does not exist on '{self.spec.table}'")
            return
        if d.table not in tables or d.column not in {c.name for c in tables[d.table].columns}:
            raise ValueError(f"Dimension '{d.table}.{d.column}' does not exist")
        if d.table in self.joins:
            return
        for r in self.ctx.info.relationships:
            if r.from_table == self.spec.table and r.to_table == d.table and len(r.from_columns) == 1:
                self.joins[d.table] = (f"j{len(self.joins) + 1}", r.from_columns[0], r.to_columns[0])
                return
        raise ValueError(f"'{self.spec.table}' has no foreign key to '{d.table}', so it can't be used as a dimension")

    def _default_label(self) -> str:
        s = self.spec
        if s.agg == "count":
            return f"Number of {s.table.replace('_', ' ')}"
        word = {"sum": "Total", "avg": "Average"}[s.agg]
        name = s.value_column.removeprefix("total_").replace("_", " ")
        return f"{word} {name}"

    # -- SQL pieces
    def _q(self, name: str) -> str:
        return quote_ident(self.engine, name)

    def _from_where(self, dimension: DimensionRef | None) -> tuple[str, dict[str, Any]]:
        schema = self.ctx.info.schema_name
        sql = f"FROM {qualified(self.engine, schema, self.spec.table)} AS t"
        if dimension and dimension.table in self.joins:  # only join the parent table when a dimension needs it
            table = dimension.table
            alias, base_col, parent_col = self.joins[table]
            sql += f" JOIN {qualified(self.engine, schema, table)} AS {alias} ON t.{self._q(base_col)} = {alias}.{self._q(parent_col)}"
        date = f"t.{self._q(self.spec.date_column)}"
        where, params = [f"{date} IS NOT NULL"], {}
        for i, f in enumerate(self.spec.filters):
            names = []
            for j, v in enumerate(f.values):
                params[f"f{i}_{j}"] = v
                names.append(f":f{i}_{j}")
            where.append(f"CAST(t.{self._q(f.column)} AS TEXT) IN ({', '.join(names)})")
        return f"{sql} WHERE {' AND '.join(where)}", params

    def _value_expr(self) -> str:
        s = self.spec
        if s.agg == "count":
            return "COUNT(*)"
        return f"{s.agg.upper()}(t.{self._q(s.value_column)})"

    def _period_expr(self, grain: str) -> str:
        return f"CAST(DATE_TRUNC('{_GRAINS[grain][0]}', t.{self._q(self.spec.date_column)}) AS DATE)"

    def series_sql(self, grain: str) -> tuple[str, dict]:
        base, params = self._from_where(None)
        return f"SELECT {self._period_expr(grain)} AS period, {self._value_expr()} AS value {base} GROUP BY 1 ORDER BY 1", params

    def segment_sql(self, grain: str, d: DimensionRef) -> tuple[str, dict]:
        base, params = self._from_where(d)
        owner = "t" if d.table in (None, self.spec.table) else self.joins[d.table][0]
        seg = f"COALESCE(CAST({owner}.{self._q(d.column)} AS TEXT), '(missing)')"
        sql = (
            f"SELECT {self._period_expr(grain)} AS period, {seg} AS segment, {self._value_expr()} AS value "
            f"{base} GROUP BY 1, 2 ORDER BY 1, 2"
        )
        return sql, params

    def max_date_sql(self) -> tuple[str, dict]:
        base, params = self._from_where(None)
        return f"SELECT MAX(t.{self._q(self.spec.date_column)}) {base}", params


def _run(engine: Engine, sql: str, params: dict) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql), params)]


# ------------------------------------------------------------------ analysis

def _naive(ts: Any) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo else ts


def _fmt(ts: pd.Timestamp, grain: str) -> str:
    return ts.strftime("%Y-%m" if grain == "month" else "%Y-%m-%d")


def _num(x: Any) -> float:
    return round(float(x), 4)


def _pct(new: float, old: float) -> float | None:
    return None if old == 0 else round((new - old) / abs(old) * 100, 2)


def _to_series(rows: list[tuple], grain: str, agg: str, max_date: Any) -> tuple[pd.Series, pd.Timestamp | None]:
    df = pd.DataFrame(rows, columns=["period", "value"])
    s = pd.Series(df["value"].astype(float).values, index=pd.to_datetime(df["period"]))
    s = s.reindex(pd.date_range(s.index.min(), s.index.max(), freq=_GRAINS[grain][1]))
    s = s.fillna(0.0) if agg != "avg" else s.dropna()

    partial = None
    last = s.index[-1]
    period_end = last + _GRAINS[grain][2]
    if period_end - pd.Timedelta(days=1) > _naive(max_date):
        partial, s = last, s.iloc[:-1]
    return s, partial


def _trend(s: pd.Series, grain: str) -> dict[str, Any]:
    n = len(s)
    if n < MIN_PERIODS:
        return {"note": f"Only {n} complete periods, not enough to describe a trend."}
    x, y = np.arange(n), s.values
    slope, intercept = np.polyfit(x, y, 1)
    fit = slope * x + intercept
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float(((y - fit) ** 2).sum()) / ss_tot if ss_tot else 0.0
    mean = abs(float(y.mean())) or 1.0
    relative_change = slope * (n - 1) / mean  # how far the fitted line moves across the whole window, vs the average
    direction = "flat" if abs(relative_change) < 0.10 else ("up" if slope > 0 else "down")

    out: dict[str, Any] = {
        "direction": direction,
        "slope_per_period": _num(slope),
        "fit_r2": round(r2, 3),
        "change_first_to_last_pct": _pct(y[-1], y[0]),
        "best_period": {"period": _fmt(s.idxmax(), grain), "value": _num(s.max())},
        "worst_period": {"period": _fmt(s.idxmin(), grain), "value": _num(s.min())},
        "average": _num(y.mean()),
    }
    if n >= 6:
        recent, earlier = y[-3:].mean(), y[-6:-3].mean()
        out["last_3_vs_previous_3_pct"] = _pct(recent, earlier)
    return out


def _comparison(s: pd.Series, grain: str) -> dict[str, Any]:
    if len(s) < 2:
        return {"note": "Need at least two complete periods to compare."}
    latest, prev = s.iloc[-1], s.iloc[-2]
    out: dict[str, Any] = {
        "latest": {"period": _fmt(s.index[-1], grain), "value": _num(latest)},
        "previous": {"period": _fmt(s.index[-2], grain), "value": _num(prev)},
        "change_abs": _num(latest - prev),
        "change_pct": _pct(latest, prev),
    }
    year_ago_ts = s.index[-1] - _GRAINS[grain][3]
    if year_ago_ts in s.index:
        ya = s.loc[year_ago_ts]
        out["year_ago"] = {"period": _fmt(year_ago_ts, grain), "value": _num(ya)}
        out["change_vs_year_ago_pct"] = _pct(latest, ya)
    return out


def _anomalies(s: pd.Series, grain: str) -> list[Anomaly]:
    n = len(s)
    if n < 6:
        return []
    x, y = np.arange(n), s.values
    slope, intercept = np.polyfit(x, y, 1)
    fit = slope * x + intercept
    resid = y - fit
    centre = np.median(resid)
    spread = 1.4826 * np.median(np.abs(resid - centre))  # robust to the outliers we are looking for
    if spread < 1e-9:
        spread = resid.std()
    if spread < 1e-9:
        return []
    z = (resid - centre) / spread
    flagged = [i for i in np.argsort(-np.abs(z)) if abs(z[i]) >= ANOMALY_Z][:5]
    return [
        Anomaly(
            period=_fmt(s.index[i], grain), value=_num(y[i]), expected=_num(fit[i]),
            z_score=round(float(z[i]), 2), direction="above" if z[i] > 0 else "below",
        )
        for i in flagged
    ]


def _segments(rows: list[tuple], dim_label: str, agg: str, last: pd.Timestamp, prev: pd.Timestamp | None) -> SegmentInsight:
    df = pd.DataFrame(rows, columns=["period", "segment", "value"])
    df["period"] = pd.to_datetime(df["period"])
    df["value"] = df["value"].astype(float)
    df = df[df["period"] <= last]
    if df.empty:
        return SegmentInsight(dimension=dim_label, top=[], bottom=[], biggest_movers=[], note="No data.")
    if df["segment"].nunique() > MAX_SEGMENTS:
        raise ValueError(f"'{dim_label}' has more than {MAX_SEGMENTS} distinct values. Pick a column with fewer categories.")

    pivot = df.pivot_table(index="segment", columns="period", values="value", aggfunc="sum").fillna(0.0)
    latest = pivot[last] if last in pivot.columns else pd.Series(0.0, index=pivot.index)
    previous = pivot[prev] if prev is not None and prev in pivot.columns else pd.Series(0.0, index=pivot.index)
    total = pivot.mean(axis=1) if agg == "avg" else pivot.sum(axis=1)
    grand = float(total.sum())

    stats = [
        SegmentStat(
            segment=str(seg), total=_num(total[seg]),
            share_pct=None if agg == "avg" or grand == 0 else round(float(total[seg]) / grand * 100, 2),
            latest=_num(latest[seg]), previous=_num(previous[seg]),
            change_abs=_num(latest[seg] - previous[seg]), change_pct=_pct(float(latest[seg]), float(previous[seg])),
        )
        for seg in pivot.index
    ]
    ranked = sorted(stats, key=lambda s: -s.total)
    top = ranked[:5]
    bottom = [s for s in reversed(ranked) if s not in top][:5]
    movers = sorted(stats, key=lambda s: -abs(s.change_abs))[:3] if prev is not None else []
    return SegmentInsight(dimension=dim_label, top=top, bottom=bottom, biggest_movers=[m for m in movers if m.change_abs])


# ------------------------------------------------------------------ explanation

_EXPLAIN_SYSTEM = """You are a business analyst explaining computed metrics to a non-technical manager.
You are given facts as JSON. Write a short explanation: what is happening with the metric, how the latest period
compares, what looks unusual, and which segments are driving the change. Use only numbers present in the facts.
Say 'may be' for causes you cannot see in the data, and never invent causes. If a period was excluded as partial, mention that
the latest figures leave it out. End with up to 3 bullet points of things worth checking next.
Plain text, no headings, under 180 words."""


def _explain(report: InsightReport) -> str | None:
    facts = {
        "metric": report.metric_label,
        "grain": report.grain,
        "recent_series": [p.model_dump() for p in report.series[-12:]],
        "excluded_partial_period": report.excluded_partial_period,
        "trend": report.trend,
        "comparison": report.comparison,
        "anomalies": [a.model_dump() for a in report.anomalies],
        "segments": [
            {
                "dimension": s.dimension,
                "top": [x.model_dump() for x in s.top[:3]],
                "bottom": [x.model_dump() for x in s.bottom[:3]],
                "biggest_movers": [x.model_dump() for x in s.biggest_movers],
            }
            for s in report.segments
        ],
    }
    try:
        return llm.generate_text(_EXPLAIN_SYSTEM, json.dumps(facts, default=str)) or None
    except llm.LLMError as exc:
        log.warning("Explanation failed: %s", exc)
        report.notes.append(f"Written explanation unavailable: {exc}")
        return None


# ------------------------------------------------------------------ public API

def load_series(engine: Engine, ctx: SchemaContext, spec: MetricSpec, grain: str):
    """Returns (resolved metric, complete-period series, partial period or None). Shared with forecasting."""
    res = _Resolved(engine, ctx, spec)
    max_date = _run(engine, *res.max_date_sql())[0][0]
    rows = _run(engine, *res.series_sql(grain))
    if max_date is None or not rows:
        raise ValueError("That metric has no data (check the filters and date column).")
    series, partial = _to_series(rows, grain, spec.agg, max_date)
    return res, series, partial


def period_label(ts: pd.Timestamp, grain: str) -> str:
    return _fmt(ts, grain)


def grain_step(grain: str) -> tuple[str, pd.DateOffset]:
    """(pandas frequency, one period) for a grain."""
    return _GRAINS[grain][1], _GRAINS[grain][2]


def analyse(engine: Engine, ctx: SchemaContext, spec: MetricSpec, grain: str, explain: bool) -> InsightReport:
    res, series, partial = load_series(engine, ctx, spec, grain)
    notes: list[str] = []
    if partial is not None:
        notes.append(f"{_fmt(partial, grain)} is still in progress, so it is excluded from the calculations below.")
    if len(series) < MIN_PERIODS:
        notes.append(f"Only {len(series)} complete {grain}s of data. Try a finer grain such as 'week' or 'day'.")

    report = InsightReport(
        metric=spec, metric_label=res.label, grain=grain,
        series=[PeriodValue(period=_fmt(i, grain), value=_num(v)) for i, v in series.items()],
        first_period=_fmt(series.index[0], grain) if len(series) else None,
        last_period=_fmt(series.index[-1], grain) if len(series) else None,
        excluded_partial_period=_fmt(partial, grain) if partial is not None else None,
        trend=_trend(series, grain), comparison=_comparison(series, grain),
        anomalies=_anomalies(series, grain), notes=notes,
    )

    if len(series):
        last = series.index[-1]
        prev = series.index[-2] if len(series) >= 2 else None
        for d in spec.dimensions:
            label = f"{d.table}.{d.column}" if d.table and d.table != spec.table else d.column
            seg_rows = _run(engine, *res.segment_sql(grain, d))
            if seg_rows:
                report.segments.append(_segments(seg_rows, label, spec.agg, last, prev))

    if explain and len(series) >= 2:
        report.explanation = _explain(report)
    return report


def _distinct_text_columns(engine: Engine, ctx: SchemaContext, table_name: str, limit: int = 30) -> list[str]:
    table = next(t for t in ctx.info.tables if t.name == table_name)
    fk_cols = {c for r in ctx.info.relationships if r.from_table == table_name for c in r.from_columns}
    out: list[str] = []
    for col in table.columns:
        if kind_of(col.type) != "text" or col.is_primary_key or col.name in fk_cols:
            continue
        q = quote_ident(engine, col.name)
        sql = f"SELECT COUNT(*) FROM (SELECT DISTINCT {q} FROM {qualified(engine, ctx.info.schema_name, table_name)} WHERE {q} IS NOT NULL LIMIT {limit + 1}) s"
        n = _run(engine, sql, {})[0][0]
        if 2 <= n <= limit:
            out.append(col.name)
    return out[:4]


def suggest_metrics(engine: Engine, ctx: SchemaContext, max_suggestions: int = 8) -> list[MetricSuggestion]:
    """Finds tables with a date column and something to measure, plus category columns to break results down by."""
    fk_by_table: dict[str, list[tuple[str, str]]] = {}
    for r in ctx.info.relationships:
        if len(r.from_columns) == 1:
            fk_by_table.setdefault(r.from_table, []).append((r.to_table, r.from_columns[0]))
    fk_cols = {(r.from_table, c) for r in ctx.info.relationships for c in r.from_columns}

    scored: list[tuple[float, MetricSuggestion]] = []
    for table in ctx.info.tables:
        dates = [c for c in table.columns if kind_of(c.type) == "temporal"]
        if not dates:
            continue
        date_col = max(dates, key=lambda c: sum(h in c.name.lower() for h in _DATE_HINTS)).name
        measures = [
            c for c in table.columns
            if kind_of(c.type) == "numeric" and not c.is_primary_key and (table.name, c.name) not in fk_cols
            and not c.name.lower().endswith("_id")
        ]
        dims = [DimensionRef(column=c) for c in _distinct_text_columns(engine, ctx, table.name)]
        for parent, _ in fk_by_table.get(table.name, [])[:3]:
            dims += [DimensionRef(table=parent, column=c) for c in _distinct_text_columns(engine, ctx, parent)[:3]]
        dims = dims[:6]

        rows = table.estimated_rows or 1
        for m in sorted(measures, key=lambda c: -sum(h in c.name.lower() for h in _MEASURE_HINTS))[:2]:
            score = 10 + sum(h in m.name.lower() for h in _MEASURE_HINTS) * 5 + np.log10(rows + 1)
            spec = MetricSpec(table=table.name, date_column=date_col, agg="sum", value_column=m.name, dimensions=dims[:3])
            scored.append((score, MetricSuggestion(description=f"Total {m.name.replace('_', ' ')} from {table.name} over time", metric=spec)))
        spec = MetricSpec(table=table.name, date_column=date_col, agg="count", dimensions=dims[:3])
        scored.append((np.log10(rows + 1), MetricSuggestion(description=f"Number of {table.name.replace('_', ' ')} over time (by {date_col})", metric=spec)))

    return [s for _, s in sorted(scored, key=lambda x: -x[0])][:max_suggestions]
