from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.routers.connections import error_text
from app.schemas import AskIn, AskOut, ConversationOut, TurnOut
from app.services import context, llm, nlq, pg, runner, saved_queries, sqlguard, viz
from app.storage import Conversation, SavedConnection, Session, Turn, get_session

router = APIRouter(tags=["natural language"])


def _connection(connection_id: int, session: Session) -> SavedConnection:
    conn = session.get(SavedConnection, connection_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    return conn


@router.post("/connections/{connection_id}/ask", response_model=AskOut)
def ask(connection_id: int, body: AskIn, session: Session = Depends(get_session)):
    """Ask a question in plain English. Pass `conversation_id` from an earlier answer for follow-ups."""
    conn = _connection(connection_id, session)
    engine = pg.get_engine(conn)

    conversation: Conversation | None = None
    history: list[dict] = []
    if body.conversation_id is not None:
        conversation = session.get(Conversation, body.conversation_id)
        if conversation is None or conversation.connection_id != connection_id:
            raise HTTPException(404, "Conversation not found for this connection")
        previous = session.scalars(
            select(Turn)
            .where(Turn.conversation_id == conversation.id, Turn.sql.is_not(None), Turn.error.is_(None))
            .order_by(Turn.id.desc())
            .limit(4)
        ).all()
        history = [{"question": t.question, "sql": t.sql} for t in reversed(previous)]

    try:
        ctx = context.get_context(connection_id, engine, body.schema_name)
        state = nlq.ask(body.question, engine, ctx, history)
    except ValueError as exc:  # unknown schema
        raise HTTPException(404, str(exc))
    except llm.LLMError as exc:
        raise HTTPException(503, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")

    succeeded = bool(state.get("rows") is not None and not state.get("error") and not state.get("message"))
    error = None if succeeded or state.get("message") else (state.get("error") or "Could not produce a result.")
    answer = state.get("message") or state.get("insight") or None
    sql = state.get("safe_sql") if succeeded else state.get("sql")

    if conversation is None:
        conversation = Conversation(connection_id=connection_id, title=body.question[:80])
        session.add(conversation)
        session.flush()
    turn = Turn(
        conversation_id=conversation.id,
        question=body.question,
        sql=sql if succeeded else None,  # only working queries are remembered for follow-ups
        answer=answer,
        row_count=state.get("row_count") if succeeded else None,
        error=error,
    )
    session.add(turn)
    session.commit()

    columns = state.get("columns", []) if succeeded else []
    rows = state.get("rows", []) if succeeded else []
    chart = viz.suggest_chart(columns, rows, body.question) if succeeded else None

    return AskOut(
        conversation_id=conversation.id,
        turn_id=turn.id,
        question=body.question,
        sql=sql,
        answer=answer,
        columns=columns,
        rows=rows,
        row_count=state.get("row_count", 0) if succeeded else 0,
        truncated=state.get("truncated", False) if succeeded else False,
        chart=chart,
        error=error,
        tables_considered=state.get("tables", []),
        attempts=state.get("attempts", 0),
        trace=state.get("trace", []),
    )


@router.get("/turns/{turn_id}/csv")
def export_turn_csv(turn_id: int, session: Session = Depends(get_session)):
    """Download the full result of an answered question as CSV (up to 50,000 rows)."""
    turn = session.get(Turn, turn_id)
    if turn is None or not turn.sql:
        raise HTTPException(404, "No query found for this turn")
    conversation = session.get(Conversation, turn.conversation_id)
    conn = _connection(conversation.connection_id, session)
    try:
        columns, rows, truncated = saved_queries.run_saved(conn, turn.sql, saved_queries.EXPORT_ROW_LIMIT)
    except sqlguard.UnsafeSQL as exc:
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")
    return Response(
        runner.to_csv(columns, rows),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="querypilot_turn_{turn_id}.csv"',
            "X-Truncated": str(truncated).lower(),
        },
    )


@router.post("/connections/{connection_id}/context/refresh", status_code=204)
def refresh_context(connection_id: int, session: Session = Depends(get_session)):
    """Forget the cached schema (call after the database structure changes)."""
    _connection(connection_id, session)
    context.clear_context(connection_id)


@router.get("/connections/{connection_id}/conversations", response_model=list[ConversationOut])
def list_conversations(connection_id: int, session: Session = Depends(get_session)):
    _connection(connection_id, session)
    return session.scalars(
        select(Conversation).where(Conversation.connection_id == connection_id).order_by(Conversation.id.desc())
    ).all()


@router.get("/conversations/{conversation_id}/turns", response_model=list[TurnOut])
def conversation_turns(conversation_id: int, session: Session = Depends(get_session)):
    if session.get(Conversation, conversation_id) is None:
        raise HTTPException(404, "Conversation not found")
    return session.scalars(select(Turn).where(Turn.conversation_id == conversation_id).order_by(Turn.id)).all()
