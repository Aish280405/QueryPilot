# QueryPilot

Ask questions about your PostgreSQL data in plain English, get charts, insights, forecasts and reports.

Status: backend phase 1 (data understanding) is done. Natural language querying, charts, insights, predictions, reporting and the React frontend come next.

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

## Safety

All connections to your databases run with `default_transaction_read_only=on` and a statement timeout.
There is no user login yet, so only run this on a trusted machine or network.
