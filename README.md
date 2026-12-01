# QueryPilot

Ask questions about your PostgreSQL data in plain English, get charts, insights, forecasts and reports.

Status: backend phases 1 (data understanding) and 2 (natural language querying) are done. Charts, insights, predictions, reporting and the React frontend come next.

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
| `POST /connections/{id}/context/refresh` | Re-read the schema after your database structure changes |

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
