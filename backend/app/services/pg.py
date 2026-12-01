"""Builds engines for the user's PostgreSQL databases. Every session is forced read-only with a timeout."""
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

from app.config import settings
from app.security import decrypt
from app.storage import SavedConnection

_engines: dict[int, Engine] = {}


def _make_engine(host, port, database, username, password, sslmode) -> Engine:
    url = URL.create(
        "postgresql+psycopg",
        username=username,
        password=password or None,
        host=host,
        port=port,
        database=database,
    )
    options = f"-c statement_timeout={settings.statement_timeout_ms} -c default_transaction_read_only=on"
    return create_engine(
        url,
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args={"sslmode": sslmode, "options": options, "connect_timeout": 10},
    )


def get_engine(conn: SavedConnection) -> Engine:
    if conn.id not in _engines:
        _engines[conn.id] = _make_engine(
            conn.host, conn.port, conn.database, conn.username, decrypt(conn.password_encrypted), conn.sslmode
        )
    return _engines[conn.id]


def forget_engine(conn_id: int) -> None:
    engine = _engines.pop(conn_id, None)
    if engine is not None:
        engine.dispose()


def test_connection(host, port, database, username, password, sslmode) -> str:
    """Returns the server version, or raises."""
    engine = _make_engine(host, port, database, username, password, sslmode)
    try:
        with engine.connect() as c:
            return c.execute(text("SHOW server_version")).scalar_one()
    finally:
        engine.dispose()
