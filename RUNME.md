# Supply Chain Stress Testing – How to Run

This project has two parts:

1. **Stress-testing notebooks** (`00`–`04` in the root folder): generate the operational data and run the time-to-recover (TTR) and time-to-survive (TTS) optimization models at scale.
2. **Supply chain agent** (`agent/`): an LLM agent that uses the optimization models as tools, served with a chat UI as a **Databricks App** (`app.yaml`, `frontend_application/`).

## Prerequisites

- A Databricks workspace with Unity Catalog, Databricks Apps and Lakebase enabled.
- A Foundation Model API endpoint for the agent (default: `databricks-claude-sonnet-5-5`).
- A cluster with **Databricks Runtime 17.3 LTS ML** (see each notebook for the tested node types; `03_stress_testing (large network)` needs a multi-node cluster for Ray).

No personal access tokens, secrets, local Node.js or local Python environment are required.

## Step 1 – Clone the project into your workspace

Create a [Git folder](https://docs.databricks.com/aws/en/repos/) from `https://github.com/databricks-industry-solutions/supply-chain-stress-test`.

## Step 2 – Run the stress-testing notebooks

Run the notebooks in order. Each notebook has `catalog` / `schema` / `volume` widgets (defaults: `supply_chain_stress_test` / `data` / `operational`); set them to a location you can write to.

| Notebook | What it does |
|----------|--------------|
| `00_introduction` | Background on the methodology |
| `01_operational_data` | Generates a small and a large synthetic 3-tier network and writes them to the Volume |
| `02_stress_testing (small network)` | Runs TTR and TTS for every disruption scenario of the small network |
| `03_stress_testing (large network)` | Runs thousands of scenarios in parallel with Ray and saves the results to Delta tables (`write_schema` widget) |
| `04_appendix` | Mathematical formulation of the models |

## Step 3 – Build, evaluate and deploy the agent

Run the notebooks in `agent/` with the same `catalog` / `schema` / `volume` values:

| Notebook | What it does |
|----------|--------------|
| `agent/01_build_agent` | Introduces the agent (`agent/supply_chain_agent.py`) and tests it interactively, with MLflow tracing |
| `agent/02_evaluate_agent` | Evaluates the agent with MLflow GenAI scorers and custom judges |
| `agent/03_deploy_agent` | Creates a Lakebase project and an MLflow experiment, then creates and deploys the Databricks App |

`03_deploy_agent` prints the app URL when the deployment finishes. Share the app by granting users **CAN USE** on it.

### What the app runs

```
Browser ──► Databricks App (FastAPI + React)
              ├─ SupplyChainAgent (LangGraph, in-process)
              │    ├─ LLM: serving endpoint (resource "llm")
              │    ├─ data_analysis_tool ─► UC Volume (resource "operational-volume")
              │    └─ optimization_tool  ─► Pyomo + HiGHS (TTR / TTS models)
              ├─ Chat history ─► Lakebase Postgres (resource "postgres")
              └─ Traces + feedback ─► MLflow experiment (resource "experiment")
```

The app authenticates as its own service principal; the resources above grant it the minimum permissions it needs. Users are identified from the headers Databricks Apps forwards with every request.

## Local development (optional)

Requires [uv](https://docs.astral.sh/uv/), Node.js 20+ and a Databricks CLI profile (`databricks auth login`).

```bash
make install          # Python dependencies from uv.lock (+ dev tools) and frontend packages
cp env.example .env   # then edit: profile, Volume, optional MLflow experiment / Lakebase endpoint
make build-frontend   # build the React UI into frontend_application/frontend/build-chat-app
make dev              # http://localhost:8000
make test             # offline tests (no workspace needed)
```

Without Lakebase settings in `.env`, chat history is stored in a local SQLite file (`chat_history.db`). For UI development with hot reload, run `npm start` in `frontend_application/frontend` (proxies the API to port 8000).

## Dependencies

- **App and agent:** `pyproject.toml` lists the direct dependencies; `uv.lock` pins the full set and is what Databricks Apps installs. To change dependencies, edit `pyproject.toml` and run `uv lock`. `uv.lock` must reference public PyPI (`https://pypi.org/simple`).
- **Frontend:** `frontend_application/frontend/package.json` and `package-lock.json`. The root `package.json` only contains the build hook Databricks Apps runs during deployment.
- **Notebooks:** install their few extra packages with `%pip` on top of Databricks Runtime ML.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| App shows *Lakebase not configured* in logs | Check that the app has the `postgres` resource (re-run `agent/03_deploy_agent`). |
| `permission denied for schema chatbot_schema` | The schema was created by someone else (e.g. local development before the first deployment). Drop it or set `SCHEMA_NAME` in `app.yaml` to a new schema. |
| Agent replies with a dataset error | Run `01_operational_data` and make sure the app's `operational-volume` resource points to the same Volume. |
| App creation fails with `REQUEST_LIMIT_EXCEEDED` while granting a resource | Transient platform rate limit. If the app shows a fatal error, delete it and re-run `agent/03_deploy_agent`; otherwise just re-run the notebook, which updates the existing app. |
| Cluster fails with `SKU_RESTRICTED` / capacity errors | Choose another node type with the same cores and memory (the bundle exposes `driver_node_type` / `worker_node_type`). |
| App logs | App page → **Logs**, or `databricks apps logs <app-name>`. |
