from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.routers.connections import error_text
from app.schemas import (
    AnomalyReport, AnomalyRequest, ForecastReport, ForecastRequest, PredictSetup, SegmentationReport, SegmentationRequest,
)
from app.services import context, insights, pg, predict
from app.storage import SavedConnection, Session, get_session

router = APIRouter(prefix="/connections/{connection_id}/predict", tags=["predictive analytics"])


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


def _guard(fn):
    try:
        return fn()
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.get("/setup", response_model=PredictSetup)
def predict_setup(connection_id: int, schema: str = "public", session: Session = Depends(get_session)):
    """Suggested inputs for each prediction below, found from your schema. Copy one into the matching request."""
    engine, ctx = _engine_and_ctx(connection_id, schema, session)
    return _guard(lambda: predict.setup(engine, ctx))


@router.post("/forecast", response_model=ForecastReport)
def forecast(connection_id: int, body: ForecastRequest, session: Session = Depends(get_session)):
    """Forecast a revenue, sales or count metric. The most accurate of several models (picked by backtesting) is used."""
    engine, ctx = _engine_and_ctx(connection_id, body.schema_name, session)

    def run():
        spec = body.metric
        if spec is None:
            found = insights.suggest_metrics(engine, ctx, max_suggestions=1)
            if not found:
                raise ValueError("No table with a date column was found to forecast.")
            spec = found[0].metric
        return predict.forecast(engine, ctx, spec, body.grain, body.horizon)

    return _guard(run)


@router.post("/anomalies", response_model=AnomalyReport)
def anomalies(connection_id: int, body: AnomalyRequest, session: Session = Depends(get_session)):
    """Find unusual rows in a table (Isolation Forest), with the columns that make each one stand out."""
    engine, ctx = _engine_and_ctx(connection_id, body.schema_name, session)
    return _guard(lambda: predict.detect_anomalies(engine, ctx, body))


@router.post("/segments", response_model=SegmentationReport)
def segments(connection_id: int, body: SegmentationRequest, session: Session = Depends(get_session)):
    """Customer segmentation on recency, frequency and value (RFM) using KMeans."""
    engine, ctx = _engine_and_ctx(connection_id, body.schema_name, session)
    return _guard(lambda: predict.segment_entities(engine, ctx, body))
