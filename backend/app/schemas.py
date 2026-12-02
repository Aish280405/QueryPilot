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


class ChartSpec(BaseModel):
    type: str = Field(description="bar | line | pie | scatter | metric | table")
    x: str | None = None
    y: list[str] = []
    series: str | None = Field(None, description="Column whose values split the data into several lines/bars")
    title: str
    reason: str = Field(description="Why this chart type was chosen")
    available_types: list[str] = Field(description="Chart types that make sense for this data, so the UI can offer a switch")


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
    chart: ChartSpec | None = None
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


class DashboardCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DashboardGenerate(BaseModel):
    topic: str | None = Field(None, max_length=300, description="What the dashboard should focus on, e.g. 'sales performance'")
    num_charts: int = Field(5, ge=2, le=8)
    name: str | None = None
    schema_name: str = "public"


class PinIn(BaseModel):
    turn_id: int
    title: str | None = Field(None, max_length=200)
    chart_type: str | None = Field(None, pattern="^(bar|line|pie|scatter|metric|table)$")


class DashboardOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    connection_id: int
    name: str
    created_at: datetime


class DashboardItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    question: str
    sql: str
    chart_type: str | None


class DashboardDetail(DashboardOut):
    items: list[DashboardItemOut]


class ItemData(BaseModel):
    id: int
    title: str
    question: str
    sql: str
    columns: list[str] = []
    rows: list[list[Any]] = []
    truncated: bool = False
    chart: ChartSpec | None = None
    error: str | None = None


class DashboardData(BaseModel):
    dashboard: DashboardOut
    items: list[ItemData]
    skipped_questions: list[str] = []


class DictionaryEntry(BaseModel):
    table: str
    column: str
    type: str
    nullable: bool
    key: str | None = None
    description: str
    sample_values: list[str] = []
