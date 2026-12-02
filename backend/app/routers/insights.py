from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.routers.connections import error_text
from app.schemas import InsightReport, InsightRequest, MetricSuggestion
from app.services import context, insights, pg
from app.storage import SavedConnection, Session, get_session

router = APIRouter(prefix="/connections/{connection_id}/insights", tags=["insights"])


def _engine_and_ctx(connection_id: int, schema: str, session: Session):
    conn = session.get(SavedConnection, connection_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    engine = pg.get_engine(conn)
    try:
        return engine, context.get_context(connection_id, engine, schema)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.get("/metrics", response_model=list[MetricSuggestion])
def suggest_metrics(connection_id: int, schema: str = "public", session: Session = Depends(get_session)):
    """Metrics worth analysing, found automatically. Pass one back to POST /insights."""
    engine, ctx = _engine_and_ctx(connection_id, schema, session)
    try:
        return insights.suggest_metrics(engine, ctx)
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.post("", response_model=InsightReport)
def run_insights(connection_id: int, body: InsightRequest, session: Session = Depends(get_session)):
    """Trend, period-over-period comparison, anomalies, top/bottom segments and a written explanation."""
    engine, ctx = _engine_and_ctx(connection_id, body.schema_name, session)
    try:
        spec = body.metric
        if spec is None:
            found = insights.suggest_metrics(engine, ctx, max_suggestions=1)
            if not found:
                raise HTTPException(404, "No table with a date column was found to analyse.")
            spec = found[0].metric
        return insights.analyse(engine, ctx, spec, body.grain, body.explain)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")
