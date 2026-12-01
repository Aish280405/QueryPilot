from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.exc import SQLAlchemyError

from app.routers.connections import error_text
from app.schemas import DictionaryEntry, SchemaInfo, TableProfile
from app.services import dictionary, introspection, pg, profiling
from app.storage import SavedConnection, Session, get_session

router = APIRouter(prefix="/connections/{connection_id}", tags=["data understanding"])


def _engine(connection_id: int, session: Session):
    conn = session.get(SavedConnection, connection_id)
    if conn is None:
        raise HTTPException(404, "Connection not found")
    return pg.get_engine(conn)


def _schema(engine, schema: str) -> SchemaInfo:
    try:
        return introspection.discover_schema(engine, schema)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.get("/schemas", response_model=list[str])
def list_schemas(connection_id: int, session: Session = Depends(get_session)):
    try:
        return introspection.list_schemas(_engine(connection_id, session))
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.get("/schema", response_model=SchemaInfo)
def get_schema(connection_id: int, schema: str = "public", session: Session = Depends(get_session)):
    """Tables, columns, keys and relationships (declared foreign keys plus ones inferred from names)."""
    return _schema(_engine(connection_id, session), schema)


@router.get("/profile", response_model=list[TableProfile])
def profile(
    connection_id: int,
    schema: str = "public",
    table: str | None = Query(None, description="Profile one table; omit for all tables"),
    session: Session = Depends(get_session),
):
    """Missing values, duplicates and inconsistencies for each table."""
    engine = _engine(connection_id, session)
    info = _schema(engine, schema)
    tables = info.tables
    if table is not None:
        tables = [t for t in tables if t.name == table]
        if not tables:
            raise HTTPException(404, f"Table '{table}' not found in schema '{schema}'")
    try:
        return [profiling.profile_table(engine, schema, t) for t in tables]
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")


@router.get("/dictionary", response_model=list[DictionaryEntry])
def get_dictionary(
    connection_id: int,
    schema: str = "public",
    format: str = Query("json", pattern="^(json|csv)$"),
    session: Session = Depends(get_session),
):
    """Data dictionary: every column with its type, key role, plain-English description and sample values."""
    engine = _engine(connection_id, session)
    info = _schema(engine, schema)
    try:
        entries = dictionary.build_dictionary(engine, info)
    except SQLAlchemyError as exc:
        raise HTTPException(502, f"Database error: {error_text(exc)}")
    if format == "csv":
        return Response(
            dictionary.to_csv(entries),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="data_dictionary_{schema}.csv"'},
        )
    return entries
