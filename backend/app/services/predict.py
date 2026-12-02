"""Predictive analytics: forecasting, row-level anomaly detection and customer segmentation (RFM + KMeans).

Everything is computed with statsmodels / scikit-learn on data read from the user's database.
No LLM is involved, so none of this uses Gemini quota.
"""
import warnings
from typing import Any

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import IsolationForest
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler
from sqlalchemy import text
from sqlalchemy.engine import Engine
from statsmodels.tsa.holtwinters import ExponentialSmoothing

from app.schemas import (
    AnomalyReason, AnomalyReport, AnomalyRequest, AnomalyRow, ForecastPoint, ForecastReport, MetricSpec, ModelScore,
    PeriodValue, PredictSetup, SegmentationReport, SegmentationRequest, SegmentProfile,
)
from app.services import insights, runner
from app.services.context import SchemaContext
from app.services.profiling import kind_of, qualified, quote_ident

SEASON = {"day": 7, "week": 52, "month": 12}
HISTORY_SHOWN = 36
Z95 = 1.96


# ------------------------------------------------------------------ forecasting

def _smape(actual: np.ndarray, forecast: np.ndarray) -> float | None:
    denom = np.abs(actual) + np.abs(forecast)
    mask = denom > 0
    if not mask.any():
        return None
    return float(np.mean(2 * np.abs(actual - forecast)[mask] / denom[mask]) * 100)


def _predict(name: str, y: np.ndarray, h: int, season: int, with_interval: bool = False):
    """Returns (point, lower, upper). lower/upper are None unless with_interval is set."""
    n = len(y)
    if name == "naive":
        point = np.full(h, y[-1])
        sigma = float(np.std(np.diff(y))) if n > 2 else 0.0
        spread = Z95 * sigma * np.sqrt(np.arange(1, h + 1))
        return point, point - spread, point + spread

    if name == "linear_trend":
        window = y[-36:]
        m = len(window)
        x = np.arange(m)
        slope, intercept = np.polyfit(x, window, 1)
        x_new = np.arange(m, m + h)
        point = slope * x_new + intercept
        resid = window - (slope * x + intercept)
        sigma = float(resid.std(ddof=2)) if m > 2 else 0.0
        sxx = float(((x - x.mean()) ** 2).sum()) or 1.0
        spread = Z95 * sigma * np.sqrt(1 + 1 / m + (x_new - x.mean()) ** 2 / sxx)
        return point, point - spread, point + spread

    seasonal = name == "holt_winters"
    model = ExponentialSmoothing(
        y, trend="add", damped_trend=True,
        seasonal="add" if seasonal else None, seasonal_periods=season if seasonal else None,
        initialization_method="estimated",
    )
    fit = model.fit()
    point = np.asarray(fit.forecast(h))
    if not with_interval:
        return point, None, None
    sims = np.asarray(fit.simulate(h, repetitions=500, error="add", random_state=0))
    return point, np.percentile(sims, 2.5, axis=1), np.percentile(sims, 97.5, axis=1)


def _candidates(n_train: int, season: int) -> list[str]:
    names = ["naive"]
    if n_train >= 4:
        names.append("linear_trend")
    if n_train >= 6:
        names.append("holt_damped")
    if n_train >= 2 * season + 2:
        names.append("holt_winters")
    return names


def forecast(engine: Engine, ctx: SchemaContext, spec: MetricSpec, grain: str, horizon: int) -> ForecastReport:
    res, series, partial = insights.load_series(engine, ctx, spec, grain)
    notes: list[str] = []
    n = len(series)
    if n < 4:
        raise ValueError(f"Only {n} complete {grain}s of history. At least 4 are needed to forecast. Try a finer grain.")
    if partial is not None:
        notes.append(f"{insights.period_label(partial, grain)} is still in progress and was left out of the history.")

    y = series.values.astype(float)
    season = SEASON[grain]

    # Backtest: hide the last few periods, forecast them with each model, keep the most accurate one
    scores: list[ModelScore] = []
    best_name, best_error = "linear_trend" if n >= 4 else "naive", None
    if n >= 8:
        h_b = min(horizon, max(2, n // 4))
        train, test = y[:-h_b], y[-h_b:]
        results: dict[str, float] = {}
        for name in _candidates(len(train), season):
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    point, _, _ = _predict(name, train, h_b, season)
                err = _smape(test, point)
            except Exception:  # a model that can't fit this data is simply not a candidate
                err = None
            scores.append(ModelScore(model=name, error_pct=None if err is None else round(err, 2)))
            if err is not None:
                results[name] = err
        if results:
            best_name = min(results, key=results.get)
            best_error = results[best_name]
    else:
        notes.append("Very short history, so models could not be compared. The forecast is a simple trend line.")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            point, lower, upper = _predict(best_name, y, horizon, season, with_interval=True)
        except Exception:
            best_name = "linear_trend"
            point, lower, upper = _predict(best_name, y, horizon, season, with_interval=True)

    if y.min() >= 0:  # counts and revenue can't go below zero
        point, lower, upper = np.maximum(point, 0), np.maximum(lower, 0), np.maximum(upper, 0)

    freq, step = insights.grain_step(grain)
    future = pd.date_range(series.index[-1] + step, periods=horizon, freq=freq)

    if best_error is None or n < 12:
        confidence = "low"
    elif best_error < 15:
        confidence = "high"
    elif best_error < 35:
        confidence = "medium"
    else:
        confidence = "low"
    if n < 12:
        notes.append(f"Under 12 {grain}s of history, so seasonal patterns can't be learned.")
    if confidence == "low":
        notes.append("Low confidence: treat this as a rough guide rather than a prediction to plan around.")

    recent_total = float(y[-horizon:].sum()) if n >= horizon else None
    summary: dict[str, Any] = {
        "next_period": {"period": insights.period_label(future[0], grain), "value": round(float(point[0]), 2)},
        "total_forecast": round(float(point.sum()), 2),
    }
    if recent_total:
        summary["vs_previous_same_length_pct"] = round((float(point.sum()) - recent_total) / abs(recent_total) * 100, 2)

    return ForecastReport(
        metric_label=res.label, grain=grain, method=best_name, confidence=confidence, horizon=horizon,
        history=[PeriodValue(period=insights.period_label(i, grain), value=round(float(v), 2)) for i, v in series.iloc[-HISTORY_SHOWN:].items()],
        forecast=[
            ForecastPoint(period=insights.period_label(d, grain), value=round(float(p), 2), lower=round(float(lo), 2), upper=round(float(up), 2))
            for d, p, lo, up in zip(future, point, lower, upper)
        ],
        backtest=scores, summary=summary,
        excluded_partial_period=insights.period_label(partial, grain) if partial is not None else None,
        notes=notes,
    )


# ------------------------------------------------------------------ anomaly detection (rows)

MAX_ANOMALY_ROWS = 50_000
MAX_ANOMALY_COLUMNS = 12


def _numeric_measure_columns(ctx: SchemaContext, table_name: str) -> list[str]:
    table = next(t for t in ctx.info.tables if t.name == table_name)
    fk_cols = {c for r in ctx.info.relationships if r.from_table == table_name for c in r.from_columns}
    return [
        c.name for c in table.columns
        if kind_of(c.type) == "numeric" and not c.is_primary_key and c.name not in fk_cols and not c.name.lower().endswith("_id")
    ]


def detect_anomalies(engine: Engine, ctx: SchemaContext, req: AnomalyRequest) -> AnomalyReport:
    table = next((t for t in ctx.info.tables if t.name == req.table), None)
    if table is None:
        raise ValueError(f"Unknown table '{req.table}'")
    suitable = _numeric_measure_columns(ctx, req.table)
    if req.columns:
        bad = [c for c in req.columns if c not in suitable]
        if bad:
            raise ValueError(f"Not usable numeric columns of '{req.table}': {', '.join(bad)}. Usable: {', '.join(suitable) or 'none'}")
        columns = req.columns
    else:
        columns = suitable[:MAX_ANOMALY_COLUMNS]
    if not columns:
        raise ValueError(f"'{req.table}' has no numeric columns to examine.")

    pk = table.primary_key[0] if len(table.primary_key) == 1 else None
    select_cols = ([pk] if pk else []) + columns
    q = lambda c: quote_ident(engine, c)  # noqa: E731
    sql = f"SELECT {', '.join(q(c) for c in select_cols)} FROM {qualified(engine, ctx.info.schema_name, req.table)}"
    notes: list[str] = []
    sampled = False
    if table.estimated_rows and table.estimated_rows > MAX_ANOMALY_ROWS * 4:
        pct = max(0.01, min(100.0, 100.0 * MAX_ANOMALY_ROWS / table.estimated_rows))
        sql += f" TABLESAMPLE BERNOULLI ({pct:.4f})"
        sampled = True
        notes.append(f"Table is large, so a random sample of about {MAX_ANOMALY_ROWS:,} rows was examined.")
    sql += f" LIMIT {MAX_ANOMALY_ROWS * 2}"

    with engine.connect() as conn:
        raw = [tuple(runner.cell(v) for v in row) for row in conn.execute(text(sql))]
    df = pd.DataFrame(raw, columns=select_cols)
    if len(df) < 50:
        raise ValueError(f"Only {len(df)} rows. At least 50 are needed to spot unusual ones.")

    X = df[columns].apply(pd.to_numeric, errors="coerce")
    X = X.loc[:, X.notna().any() & (X.nunique() > 1)]
    if X.shape[1] == 0:
        raise ValueError("Every numeric column is empty or constant, so nothing can be unusual.")
    used = list(X.columns)
    medians = X.median()
    filled = X.fillna(medians)

    forest = IsolationForest(n_estimators=200, contamination=req.contamination, random_state=0)
    flags = forest.fit_predict(filled.values)
    score = -forest.score_samples(filled.values)

    mad = (filled - medians).abs().median() * 1.4826
    scale = mad.where(mad > 1e-9, filled.std()).replace(0, 1.0)
    z = (filled - medians) / scale

    flagged = np.where(flags == -1)[0]
    order = flagged[np.argsort(-score[flagged])][: req.top]
    rows: list[AnomalyRow] = []
    for i in order:
        zi = z.iloc[i]
        strongest = zi.abs().sort_values(ascending=False).index[:3]
        reasons = [
            AnomalyReason(column=c, value=_f(filled.iloc[i][c]), typical=_f(medians[c]), z_score=round(float(zi[c]), 2))
            for c in strongest if abs(zi[c]) >= 3
        ] or [AnomalyReason(column=strongest[0], value=_f(filled.iloc[i][strongest[0]]), typical=_f(medians[strongest[0]]), z_score=round(float(zi[strongest[0]]), 2))]
        rows.append(
            AnomalyRow(
                row_id=df[pk].iloc[i].item() if pk and hasattr(df[pk].iloc[i], "item") else (df[pk].iloc[i] if pk else None),
                score=round(float(score[i]), 4),
                values={c: (None if pd.isna(X.iloc[i][c]) else _f(X.iloc[i][c])) for c in used},
                reasons=reasons,
            )
        )
    notes.append("Unusual does not mean wrong. These rows differ from the typical pattern and are worth a look.")
    return AnomalyReport(
        table=req.table, columns_used=used, rows_scanned=len(df), sampled=sampled,
        anomalies_found=len(flagged), anomalies=rows, notes=notes,
    )


def _f(x: Any) -> float:
    return round(float(x), 4)


# ------------------------------------------------------------------ customer segmentation (RFM + KMeans)

def segment_entities(engine: Engine, ctx: SchemaContext, req: SegmentationRequest) -> SegmentationReport:
    tables = {t.name: t for t in ctx.info.tables}
    for name in (req.entity_table, req.fact_table):
        if name not in tables:
            raise ValueError(f"Unknown table '{name}'")
    link = next(
        (r for r in ctx.info.relationships
         if r.from_table == req.fact_table and r.to_table == req.entity_table and len(r.from_columns) == 1),
        None,
    )
    if link is None:
        raise ValueError(f"'{req.fact_table}' has no foreign key to '{req.entity_table}'.")
    fact_cols = {c.name: c for c in tables[req.fact_table].columns}
    if req.date_column not in fact_cols or kind_of(fact_cols[req.date_column].type) != "temporal":
        raise ValueError(f"'{req.date_column}' is not a date column of '{req.fact_table}'")
    if req.value_column and (req.value_column not in fact_cols or kind_of(fact_cols[req.value_column].type) != "numeric"):
        raise ValueError(f"'{req.value_column}' is not a numeric column of '{req.fact_table}'")

    q = lambda c: quote_ident(engine, c)  # noqa: E731
    fk, date = q(link.from_columns[0]), q(req.date_column)
    value_sql = f", SUM(f.{q(req.value_column)}) AS value" if req.value_column else ""
    sql = (
        f"SELECT f.{fk} AS entity_id, MAX(f.{date}) AS last_date, COUNT(*) AS events{value_sql} "
        f"FROM {qualified(engine, ctx.info.schema_name, req.fact_table)} AS f "
        f"WHERE f.{date} IS NOT NULL AND f.{fk} IS NOT NULL GROUP BY 1"
    )
    with engine.connect() as conn:
        rows = [tuple(runner.cell(v) for v in r) for r in conn.execute(text(sql))]
        total_entities = conn.execute(text(f"SELECT COUNT(*) FROM {qualified(engine, ctx.info.schema_name, req.entity_table)}")).scalar_one()

    cols = ["entity_id", "last_date", "events"] + (["value"] if req.value_column else [])
    df = pd.DataFrame(rows, columns=cols)
    n = len(df)
    if n < 20:
        raise ValueError(f"Only {n} entities have events. At least 20 are needed to form segments.")

    last = pd.to_datetime(df["last_date"], utc=True).dt.tz_localize(None)
    ref = last.max()
    df["recency"] = (ref - last).dt.days.astype(float)
    df["events"] = df["events"].astype(float)
    has_value = req.value_column is not None
    if has_value:
        df["value"] = df["value"].astype(float).fillna(0.0)

    feats = [np.log1p(df["recency"]), np.log1p(df["events"])]
    if has_value:
        feats.append(np.log1p(df["value"].clip(lower=0)))
    Z = StandardScaler().fit_transform(np.column_stack(feats))

    if req.k:
        k_values = [req.k]
    else:
        k_max = min(6, n // 10)
        if k_max < 2:
            raise ValueError("Too few entities to choose a number of segments automatically.")
        k_values = list(range(2, k_max + 1))

    best: tuple[float, int, np.ndarray] | None = None
    for k in k_values:
        if k >= n:
            continue
        labels = KMeans(n_clusters=k, n_init=10, random_state=0).fit_predict(Z)
        sil = float(silhouette_score(Z, labels, sample_size=min(5000, n), random_state=0)) if len(set(labels)) > 1 else -1.0
        if best is None or sil > best[0]:
            best = (sil, k, labels)
    if best is None:
        raise ValueError("Could not form segments from this data.")
    sil, k, labels = best
    df["cluster"] = labels

    # Name each cluster from how its centre compares with the others on recency / frequency / value
    centres = np.array([Z[labels == c].mean(axis=0) for c in range(k)])
    spread = centres.std(axis=0)
    spread[spread == 0] = 1.0
    zc = (centres - centres.mean(axis=0)) / spread
    z_recency, z_freq = zc[:, 0], zc[:, 1]
    z_value = zc[:, 2] if has_value else np.zeros(k)
    strength = z_freq + z_value - z_recency
    ranking = list(np.argsort(-strength))

    names: dict[int, tuple[str, str]] = {}
    for pos, c in enumerate(ranking):
        engaged = z_freq[c] + z_value[c] > 0
        if pos == 0:
            names[c] = ("Champions", "Active recently, often, and with the highest value.")
        elif pos == k - 1:
            names[c] = (("Dormant", "Long inactive with low activity.") if z_recency[c] > 0
                        else ("Low activity", "Active recently but with little activity or value."))
        elif z_recency[c] > 0.25:
            names[c] = (("At risk", "Used to be valuable but have gone quiet.") if engaged
                        else ("Lapsing", "Light activity that is fading."))
        else:
            names[c] = (("Loyal", "Regular activity with solid value.") if engaged
                        else ("Promising", "Recent but still light activity."))
    seen: dict[str, int] = {}
    for c in ranking:
        label, desc = names[c]
        seen[label] = seen.get(label, 0) + 1
        if seen[label] > 1:
            names[c] = (f"{label} ({seen[label]})", desc)

    total_value = float(df["value"].sum()) if has_value else 0.0
    profiles = []
    for c in ranking:
        g = df[df["cluster"] == c]
        label, desc = names[c]
        profiles.append(
            SegmentProfile(
                label=label, description=desc, size=len(g), share_pct=round(len(g) / n * 100, 2),
                avg_days_since_last_event=round(float(g["recency"].mean()), 1),
                avg_events=round(float(g["events"].mean()), 2),
                avg_value=round(float(g["value"].mean()), 2) if has_value else None,
                total_value=round(float(g["value"].sum()), 2) if has_value else None,
                value_share_pct=round(float(g["value"].sum()) / total_value * 100, 2) if has_value and total_value else None,
            )
        )

    notes = ["Segments are found by clustering on recency, frequency" + (" and value" if has_value else "") + ". Names are assigned by rule from each cluster's averages."]
    if sil < 0.25:
        notes.append("The segments overlap a fair amount (low silhouette score), so treat the boundaries as soft.")
    missing = int(total_entities) - n
    return SegmentationReport(
        entity_table=req.entity_table, entities_segmented=n, entities_without_events=max(missing, 0), k=k,
        silhouette=round(sil, 3), reference_date=ref.date().isoformat(), segments=profiles,
        assignments=(
            [{"entity_id": e, "segment": names[int(c)][0]} for e, c in zip(df["entity_id"].head(5000).tolist(), df["cluster"].head(5000).tolist())]
            if req.include_assignments else []
        ),
        notes=notes,
    )


# ------------------------------------------------------------------ setup helper

def setup(engine: Engine, ctx: SchemaContext) -> PredictSetup:
    anomaly_tables = []
    for t in ctx.info.tables:
        cols = _numeric_measure_columns(ctx, t.name)
        if cols:
            anomaly_tables.append({"table": t.name, "columns": cols[:MAX_ANOMALY_COLUMNS], "estimated_rows": t.estimated_rows})

    tables = {t.name: t for t in ctx.info.tables}
    seg: list[SegmentationRequest] = []
    for r in ctx.info.relationships:
        if len(r.from_columns) != 1 or r.from_table not in tables:
            continue
        cols = tables[r.from_table].columns
        dates = [c.name for c in cols if kind_of(c.type) == "temporal"]
        measures = _numeric_measure_columns(ctx, r.from_table)
        if dates:
            seg.append(SegmentationRequest(
                entity_table=r.to_table, fact_table=r.from_table, date_column=dates[0],
                value_column=measures[0] if measures else None,
            ))
    return PredictSetup(forecast_metrics=insights.suggest_metrics(engine, ctx, max_suggestions=5), anomaly_tables=anomaly_tables, segmentation=seg)
