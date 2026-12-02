from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.routers.connections import error_text
from app.schemas import (
    DashboardCreate, DashboardData, DashboardDetail, DashboardGenerate, DashboardItemOut, DashboardOut, ItemData, PinIn,
)
from app.services import context, llm, nlq, pg, retrieval, runner, saved_queries, sqlguard, viz
from app.storage import Conversation, Dashboard, DashboardItem, SavedConnection, Session, Turn, get_session

router = APIRouter(tags=["dashboards"])


def _connection(connection_id: int, session: Session) -> SavedConnection:
    conn = session.get(SavedConnection, connection_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    return conn


def _dashboard(dashboard_id: int, session: Session) -> Dashboard:
    dash = session.get(Dashboard, dashboard_id)
    if dash is None:
        raise HTTPException(404, "Dashboard not found")
    return dash


def _items(dashboard_id: int, session: Session) -> list[DashboardItem]:
    return list(session.scalars(select(DashboardItem).where(DashboardItem.dashboard_id == dashboard_id).order_by(DashboardItem.id)))


def _load_item(conn: SavedConnection, item: DashboardItem) -> ItemData:
    base = dict(id=item.id, title=item.title, question=item.question, sql=item.sql)
    try:
        columns, rows, truncated = saved_queries.run_saved(conn, item.sql, settings.max_result_rows)
    except sqlguard.UnsafeSQL as exc:
        return ItemData(**base, error=str(exc))
    except SQLAlchemyError as exc:
        return ItemData(**base, error=f"Database error: {error_text(exc)}")
    chart = viz.suggest_chart(columns, rows, item.title, preferred=item.chart_type)
    return ItemData(**base, columns=columns, rows=rows, truncated=truncated, chart=chart)


@router.post("/connections/{connection_id}/dashboards", response_model=DashboardOut, status_code=201)
def create_dashboard(connection_id: int, body: DashboardCreate, session: Session = Depends(get_session)):
    _connection(connection_id, session)
    dash = Dashboard(connection_id=connection_id, name=body.name)
    session.add(dash)
    session.commit()
    return dash


@router.get("/connections/{connection_id}/dashboards", response_model=list[DashboardOut])
def list_dashboards(connection_id: int, session: Session = Depends(get_session)):
    _connection(connection_id, session)
    return session.scalars(select(Dashboard).where(Dashboard.connection_id == connection_id).order_by(Dashboard.id.desc())).all()


@router.get("/dashboards/{dashboard_id}", response_model=DashboardDetail)
def get_dashboard(dashboard_id: int, session: Session = Depends(get_session)):
    dash = _dashboard(dashboard_id, session)
    return DashboardDetail(
        **DashboardOut.model_validate(dash).model_dump(),
        items=[DashboardItemOut.model_validate(i) for i in _items(dashboard_id, session)],
    )


@router.get("/dashboards/{dashboard_id}/data", response_model=DashboardData)
def get_dashboard_data(dashboard_id: int, session: Session = Depends(get_session)):
    """Re-runs every pinned query so the dashboard always shows current data."""
    dash = _dashboard(dashboard_id, session)
    conn = _connection(dash.connection_id, session)
    return DashboardData(
        dashboard=DashboardOut.model_validate(dash),
        items=[_load_item(conn, i) for i in _items(dashboard_id, session)],
    )


@router.delete("/dashboards/{dashboard_id}", status_code=204)
def delete_dashboard(dashboard_id: int, session: Session = Depends(get_session)):
    dash = _dashboard(dashboard_id, session)
    session.execute(delete(DashboardItem).where(DashboardItem.dashboard_id == dashboard_id))
    session.delete(dash)
    session.commit()


@router.post("/dashboards/{dashboard_id}/items", response_model=DashboardItemOut, status_code=201)
def pin_item(dashboard_id: int, body: PinIn, session: Session = Depends(get_session)):
    """Pin an answered question (by its turn_id) to a dashboard."""
    dash = _dashboard(dashboard_id, session)
    turn = session.get(Turn, body.turn_id)
    conversation = session.get(Conversation, turn.conversation_id) if turn else None
    if turn is None or not turn.sql or conversation.connection_id != dash.connection_id:
        raise HTTPException(404, "That answer doesn't exist for this dashboard's connection, or it has no SQL to pin")
    item = DashboardItem(
        dashboard_id=dashboard_id,
        title=body.title or turn.question[:200],
        question=turn.question,
        sql=turn.sql,
        chart_type=body.chart_type,
    )
    session.add(item)
    session.commit()
    return item


@router.delete("/dashboards/{dashboard_id}/items/{item_id}", status_code=204)
def unpin_item(dashboard_id: int, item_id: int, session: Session = Depends(get_session)):
    item = session.get(DashboardItem, item_id)
    if item is None or item.dashboard_id != dashboard_id:
        raise HTTPException(404, "Item not found")
    session.delete(item)
    session.commit()


@router.get("/dashboards/{dashboard_id}/items/{item_id}/csv")
def export_item_csv(dashboard_id: int, item_id: int, session: Session = Depends(get_session)):
    dash = _dashboard(dashboard_id, session)
    item = session.get(DashboardItem, item_id)
    if item is None or item.dashboard_id != dashboard_id:
        raise HTTPException(404, "Item not found")
    conn = _connection(dash.connection_id, session)
    try:
        columns, rows, truncated = saved_queries.run_saved(conn, item.sql, saved_queries.EXPORT_ROW_LIMIT)
    except sqlguard.UnsafeSQL as exc:
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")
    return Response(
        runner.to_csv(columns, rows),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="dashboard_{dashboard_id}_item_{item_id}.csv"',
            "X-Truncated": str(truncated).lower(),
        },
    )


class _Questions(BaseModel):
    questions: list[str] = Field(description="Distinct analytical questions, each answerable with one SQL query")


_PLANNER_SYSTEM = """You design business dashboards. Given a database schema, propose analytical questions
that a business owner would want charted. Each question must be answerable by ONE SQL query over the schema
and return a small result suited to a chart: a trend over time, a ranking of top segments, a comparison
across categories, a composition or share, or a single headline KPI. Make the questions different from each
other and phrase each as a complete question a person would ask. Do not reference columns that are not in the schema."""


@router.post("/connections/{connection_id}/dashboards/generate", response_model=DashboardData, status_code=201)
def generate_dashboard(connection_id: int, body: DashboardGenerate, session: Session = Depends(get_session)):
    """Ask Gemini for analytical questions about this database, answer each one, and pin the results to a new dashboard."""
    conn = _connection(connection_id, session)
    engine = pg.get_engine(conn)
    try:
        ctx = context.get_context(connection_id, engine, body.schema_name)
        tables = retrieval.select_tables(ctx, body.topic, None) if body.topic else [t.name for t in ctx.info.tables]
        prompt = (
            f"SCHEMA\n{retrieval.describe_schema(ctx, tables)}\n\n"
            f"Propose exactly {body.num_charts} questions."
            + (f" Focus on: {body.topic}." if body.topic else "")
        )
        questions = llm.generate_structured(_PLANNER_SYSTEM, prompt, _Questions).questions[: body.num_charts]
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except llm.LLMError as exc:
        raise HTTPException(503, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")

    dash = Dashboard(connection_id=connection_id, name=body.name or (f"{body.topic} dashboard" if body.topic else "Overview dashboard"))
    session.add(dash)
    session.flush()

    items: list[ItemData] = []
    skipped: list[str] = []
    for question in questions:
        try:
            state = nlq.ask(question, engine, ctx, [], with_insight=False)
        except llm.LLMError:
            skipped.append(question)
            continue
        if state.get("error") or state.get("message") or state.get("rows") is None:
            skipped.append(question)
            continue
        item = DashboardItem(dashboard_id=dash.id, title=question[:200], question=question, sql=state["safe_sql"])
        session.add(item)
        session.flush()
        items.append(
            ItemData(
                id=item.id, title=item.title, question=question, sql=item.sql,
                columns=state["columns"], rows=state["rows"], truncated=state["truncated"],
                chart=viz.suggest_chart(state["columns"], state["rows"], question),
            )
        )

    if not items:
        session.rollback()
        raise HTTPException(502, "None of the generated questions could be answered. Try a different topic or try again.")
    session.commit()
    return DashboardData(dashboard=DashboardOut.model_validate(dash), items=items, skipped_questions=skipped)
