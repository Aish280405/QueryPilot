# QueryPilot

Ask questions about your PostgreSQL data in plain English, get charts, insights, forecasts and reports.

Status: backend phases 1 (data understanding), 2 (natural language querying), 3 (charts, dashboards, CSV export), 4 (business insights) and most of 5 (forecasting, anomalies, segmentation) are done. Churn prediction, reporting and the React frontend come next.

## Run it

Requirements: Docker, [uv](https://docs.astral.sh/uv/).

```bash
# 1. Sample database (e-commerce data with some deliberate quality problems), on port 5433
docker compose up -d

# 2. Backend
cd backend
cp .env.example .env
uv sync
uv run uvicorn app.main:app --reload
```

Open http://localhost:8000/docs to try every endpoint.

Sample database connection details:
`host=localhost port=5433 database=shop username=querypilot_ro password=readonly`
(`querypilot_ro` is a read-only user. Use a read-only user for your own databases too.)

## Endpoints so far

| Endpoint | What it does |
| --- | --- |
| `POST /connections/test` | Check credentials without saving |
| `POST /connections`, `GET /connections`, `DELETE /connections/{id}` | Manage saved connections (passwords are encrypted) |
| `GET /connections/{id}/schemas` | List schemas |
| `GET /connections/{id}/schema` | Tables, columns, keys, declared and inferred relationships |
| `GET /connections/{id}/profile` | Missing values, duplicates, inconsistencies |
| `GET /connections/{id}/dictionary` | Data dictionary (`?format=csv` to download) |
| `POST /connections/{id}/ask` | Ask a question in English. Returns SQL, rows and a plain-English answer. Pass `conversation_id` to ask a follow-up |
| `GET /connections/{id}/conversations`, `GET /conversations/{id}/turns` | Conversation history |
| `GET /turns/{turn_id}/csv` | Download an answer's full result as CSV (up to 50,000 rows) |
| `POST /connections/{id}/dashboards`, `GET /connections/{id}/dashboards` | Create and list dashboards |
| `POST /dashboards/{id}/items` | Pin an answer (by `turn_id`) to a dashboard. Optional `chart_type` overrides the automatic choice |
| `GET /dashboards/{id}/data` | Every pinned chart with live data |
| `GET /dashboards/{id}/items/{item_id}/csv`, `DELETE /dashboards/{id}/items/{item_id}`, `DELETE /dashboards/{id}` | Export, unpin, delete |
| `POST /connections/{id}/dashboards/generate` | Gemini proposes questions (optionally on a `topic`), answers them and builds a dashboard |
| `GET /connections/{id}/insights/metrics` | Metrics worth analysing, found automatically (date column, measure, category columns) |
| `POST /connections/{id}/insights` | Trend, period-over-period and year-over-year comparison, anomalies, top/bottom segments and a written explanation. Send `{}` to analyse the best metric automatically, or pass a `metric` from the endpoint above. `grain` is `day`, `week` or `month` |
| `GET /connections/{id}/predict/setup` | Suggested inputs for the three predictions below, found from your schema |
| `POST /connections/{id}/predict/forecast` | Revenue, sales or count forecast with prediction intervals. Send `{}` for the best metric automatically |
| `POST /connections/{id}/predict/anomalies` | Unusual rows in a table (Isolation Forest), with the columns that make each stand out |
| `POST /connections/{id}/predict/segments` | Customer segmentation by recency, frequency and value (KMeans) |
| `POST /connections/{id}/context/refresh` | Re-read the schema after your database structure changes |

## Charts

Every answer includes a `chart` spec: the chart type (bar, line, pie, scatter, metric or table), which columns go on which axis, why it was chosen, and the other types that suit the data. The choice uses fixed rules (dates give a line, categories give a bar, a share question with few categories gives a pie), so it costs no Gemini calls. The frontend draws the chart from this spec and the rows.
Dashboards store only the SQL. Opening one re-runs the queries, so the numbers are current. Dashboards currently use the `public` schema.

## Insights

All figures in an insight report are computed in code with pandas. Gemini only writes the explanation from those figures (1 call, can be turned off with `"explain": false`).
A period that is still in progress (for example the current month) is left out of every comparison, so a partial month is never reported as a collapse.
Anomalies are periods far from the fitted trend line (robust z-score of 3 or more). The method does not model seasonality, so a regular yearly peak can be flagged.

## Predictions

Forecasting tries several models (naive, linear trend, damped Holt, and Holt-Winters when there are two years of data), hides the most recent periods from each, and keeps whichever predicts them best. The report shows the backtest error of every model and a confidence rating, and says so when the history is too short to trust.
Anomaly detection and segmentation run in scikit-learn. None of the predictions use Gemini.
Segment names (Champions, At risk and so on) are assigned by rule from each cluster's averages. They describe the clusters, they are not learned labels.

## How asking works

Each question runs through a LangGraph pipeline: pick the relevant tables, ask Gemini for SQL, check the SQL, run it, then summarise the result.
If the SQL is rejected or the database returns an error, the error goes back to Gemini for up to two fixes.

The SQL check allows a single `SELECT` only, and only on known tables. It blocks write statements, system catalogs and risky functions such as `pg_sleep` and `set_config`.
Results are capped at 1000 rows.

Gemini setup: put `GEMINI_API_KEY` in `backend/.env`. The default model is `gemini-3.5-flash-lite` (set `GEMINI_MODEL` to change it), chosen for its larger free daily quota. Each question uses 2 Gemini calls.
The free tier may use your prompts to improve Google products. Table structure and a few sample text values per column are sent. Set `SEND_SAMPLE_VALUES=false` to stop sample values being sent, and don't use the free tier with sensitive data.

## Safety

All connections to your databases run with `default_transaction_read_only=on` and a statement timeout.
There is no user login yet, so only run this on a trusted machine or network.
