from datetime import datetime
from typing import Any, Literal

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


class DimensionRef(BaseModel):
    column: str
    table: str | None = Field(None, description="A parent table reached through a foreign key. Omit for a column on the metric's own table")


class FilterSpec(BaseModel):
    column: str = Field(description="Column on the metric's table")
    values: list[str] = Field(min_length=1, max_length=50, description="Keep rows where the column equals any of these")


class MetricSpec(BaseModel):
    table: str
    date_column: str
    agg: Literal["sum", "count", "avg"] = "sum"
    value_column: str | None = Field(None, description="Required for sum and avg, ignored for count")
    label: str | None = None
    filters: list[FilterSpec] = []
    dimensions: list[DimensionRef] = Field([], max_length=3, description="Columns to break the metric down by")


class MetricSuggestion(BaseModel):
    description: str
    metric: MetricSpec


class InsightRequest(BaseModel):
    metric: MetricSpec | None = Field(None, description="Omit to analyse the best metric found automatically")
    grain: Literal["day", "week", "month"] = "month"
    explain: bool = Field(True, description="Ask Gemini for a written explanation (1 call)")
    schema_name: str = "public"


class PeriodValue(BaseModel):
    period: str
    value: float


class Anomaly(BaseModel):
    period: str
    value: float
    expected: float
    z_score: float
    direction: str


class SegmentStat(BaseModel):
    segment: str
    total: float
    share_pct: float | None
    latest: float
    previous: float
    change_abs: float
    change_pct: float | None


class SegmentInsight(BaseModel):
    dimension: str
    top: list[SegmentStat]
    bottom: list[SegmentStat]
    biggest_movers: list[SegmentStat]
    note: str | None = None


class InsightReport(BaseModel):
    metric: MetricSpec
    metric_label: str
    grain: str
    series: list[PeriodValue]
    first_period: str | None = None
    last_period: str | None = None
    excluded_partial_period: str | None = Field(None, description="The latest period was still in progress, so it is left out of every calculation")
    trend: dict[str, Any] = {}
    comparison: dict[str, Any] = {}
    anomalies: list[Anomaly] = []
    segments: list[SegmentInsight] = []
    explanation: str | None = None
    notes: list[str] = []


class ForecastRequest(BaseModel):
    metric: MetricSpec | None = Field(None, description="Omit to forecast the best metric found automatically")
    grain: Literal["day", "week", "month"] = "month"
    horizon: int = Field(6, ge=1, le=52, description="How many periods ahead")
    schema_name: str = "public"


class ForecastPoint(BaseModel):
    period: str
    value: float
    lower: float
    upper: float


class ModelScore(BaseModel):
    model: str
    error_pct: float | None = Field(None, description="Backtest error (sMAPE) on the most recent periods. Lower is better")


class ForecastReport(BaseModel):
    metric_label: str
    grain: str
    method: str
    confidence: Literal["low", "medium", "high"]
    horizon: int
    history: list[PeriodValue]
    forecast: list[ForecastPoint]
    backtest: list[ModelScore]
    summary: dict[str, Any] = {}
    excluded_partial_period: str | None = None
    notes: list[str] = []


class AnomalyRequest(BaseModel):
    table: str
    columns: list[str] | None = Field(None, description="Numeric columns to examine. Omit to use all suitable numeric columns")
    contamination: float = Field(0.01, gt=0.0, le=0.2, description="Rough share of rows expected to be unusual")
    top: int = Field(20, ge=1, le=100)
    schema_name: str = "public"


class AnomalyReason(BaseModel):
    column: str
    value: float
    typical: float
    z_score: float


class AnomalyRow(BaseModel):
    row_id: Any = None
    score: float = Field(description="Higher means more unusual (0 to 1)")
    values: dict[str, float | None]
    reasons: list[AnomalyReason]


class AnomalyReport(BaseModel):
    table: str
    columns_used: list[str]
    rows_scanned: int
    sampled: bool
    anomalies_found: int
    anomalies: list[AnomalyRow]
    notes: list[str] = []


class SegmentationRequest(BaseModel):
    entity_table: str = Field(description="Who is being segmented, e.g. customers")
    fact_table: str = Field(description="Table of events by that entity, e.g. orders")
    date_column: str = Field(description="Event date on the fact table")
    value_column: str | None = Field(None, description="Money or quantity column on the fact table. Omit to segment on recency and frequency only")
    k: int | None = Field(None, ge=2, le=8, description="Number of segments. Omit to choose automatically")
    include_assignments: bool = Field(False, description="Also return which segment each entity belongs to (first 5000)")
    schema_name: str = "public"


class SegmentProfile(BaseModel):
    label: str
    description: str
    size: int
    share_pct: float
    avg_days_since_last_event: float
    avg_events: float
    avg_value: float | None = None
    total_value: float | None = None
    value_share_pct: float | None = None


class SegmentationReport(BaseModel):
    entity_table: str
    entities_segmented: int
    entities_without_events: int
    k: int
    silhouette: float | None = Field(None, description="How well separated the segments are (-1 to 1, above 0.25 is reasonable)")
    reference_date: str
    segments: list[SegmentProfile]
    assignments: list[dict[str, Any]] = []
    notes: list[str] = []


class PredictSetup(BaseModel):
    forecast_metrics: list[MetricSuggestion]
    anomaly_tables: list[dict[str, Any]]
    segmentation: list[SegmentationRequest]


class DictionaryEntry(BaseModel):
    table: str
    column: str
    type: str
    nullable: bool
    key: str | None = None
    description: str
    sample_values: list[str] = []
