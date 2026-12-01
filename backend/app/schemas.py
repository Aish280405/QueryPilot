from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=255)
    password: str = ""
    sslmode: str = Field(default="prefer", pattern="^(disable|allow|prefer|require|verify-ca|verify-full)$")


class ConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    host: str
    port: int
    database: str
    username: str
    sslmode: str
    created_at: datetime


class TestResult(BaseModel):
    ok: bool
    server_version: str | None = None
    error: str | None = None


class ColumnInfo(BaseModel):
    name: str
    type: str
    nullable: bool
    default: str | None = None
    comment: str | None = None
    is_primary_key: bool = False


class Relationship(BaseModel):
    from_table: str
    from_columns: list[str]
    to_table: str
    to_columns: list[str]
    kind: str  # "declared" (a real foreign key) or "inferred" (guessed from column names)


class TableInfo(BaseModel):
    name: str
    comment: str | None = None
    estimated_rows: int | None = None
    columns: list[ColumnInfo]
    primary_key: list[str]


class SchemaInfo(BaseModel):
    schema_name: str
    tables: list[TableInfo]
    relationships: list[Relationship]


class Issue(BaseModel):
    severity: str  # "info" | "warning" | "critical"
    column: str | None = None
    message: str


class ColumnProfile(BaseModel):
    name: str
    type: str
    null_count: int
    null_pct: float
    distinct_count: int
    min: Any = None
    max: Any = None


class TableProfile(BaseModel):
    table: str
    row_count: int
    duplicate_rows: int
    columns: list[ColumnProfile]
    issues: list[Issue]


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    conversation_id: int | None = Field(None, description="Pass the id from a previous answer to ask a follow-up")
    schema_name: str = "public"


class AskOut(BaseModel):
    conversation_id: int
    turn_id: int
    question: str
    sql: str | None = None
    answer: str | None = Field(None, description="Plain-English answer, or the model's message if it could not write SQL")
    columns: list[str] = []
    rows: list[list[Any]] = []
    row_count: int = 0
    truncated: bool = False
    error: str | None = None
    tables_considered: list[str] = []
    attempts: int = 0
    trace: list[dict] = []


class TurnOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    question: str
    sql: str | None
    answer: str | None
    row_count: int | None
    error: str | None
    created_at: datetime


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    connection_id: int
    title: str
    created_at: datetime


class DictionaryEntry(BaseModel):
    table: str
    column: str
    type: str
    nullable: bool
    key: str | None = None
    description: str
    sample_values: list[str] = []
