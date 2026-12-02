from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.schemas import ConnectionIn, ConnectionOut, TestResult
from app.security import encrypt
from app.services import context, pg
from app.storage import Conversation, Dashboard, DashboardItem, SavedConnection, Session, Turn, get_session

router = APIRouter(prefix="/connections", tags=["connections"])


def error_text(exc: Exception) -> str:
    return str(getattr(exc, "orig", None) or exc).strip().splitlines()[0]


@router.post("/test", response_model=TestResult)
def test_connection(body: ConnectionIn):
    """Check that the credentials work without saving anything."""
    try:
        version = pg.test_connection(body.host, body.port, body.database, body.username, body.password, body.sslmode)
        return TestResult(ok=True, server_version=version)
    except SQLAlchemyError as exc:
        return TestResult(ok=False, error=error_text(exc))


@router.post("", response_model=ConnectionOut, status_code=201)
def create_connection(body: ConnectionIn, session: Session = Depends(get_session)):
    try:
        pg.test_connection(body.host, body.port, body.database, body.username, body.password, body.sslmode)
    except SQLAlchemyError as exc:
        raise HTTPException(400, f"Could not connect: {error_text(exc)}")

    conn = SavedConnection(
        name=body.name,
        host=body.host,
        port=body.port,
        database=body.database,
        username=body.username,
        password_encrypted=encrypt(body.password),
        sslmode=body.sslmode,
    )
    session.add(conn)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, f"A connection named '{body.name}' already exists")
    return conn


@router.get("", response_model=list[ConnectionOut])
def list_connections(session: Session = Depends(get_session)):
    return session.scalars(select(SavedConnection).order_by(SavedConnection.name)).all()


@router.delete("/{connection_id}", status_code=204)
def delete_connection(connection_id: int, session: Session = Depends(get_session)):
    conn = session.get(SavedConnection, connection_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    pg.forget_engine(conn.id)
    context.clear_context(conn.id)
    dash_ids = session.scalars(select(Dashboard.id).where(Dashboard.connection_id == conn.id)).all()
    if dash_ids:
        session.execute(delete(DashboardItem).where(DashboardItem.dashboard_id.in_(dash_ids)))
        session.execute(delete(Dashboard).where(Dashboard.id.in_(dash_ids)))
    conv_ids = session.scalars(select(Conversation.id).where(Conversation.connection_id == conn.id)).all()
    if conv_ids:
        session.execute(delete(Turn).where(Turn.conversation_id.in_(conv_ids)))
        session.execute(delete(Conversation).where(Conversation.id.in_(conv_ids)))
    session.delete(conn)
    session.commit()
