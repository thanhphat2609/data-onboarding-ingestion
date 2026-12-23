# Architecture

Status: **Draft (Phase 0)** · Last updated: 2026-10-22

This document describes the target architecture of the self-service ingestion platform. Decisions with meaningful trade-offs are recorded separately as [ADRs](adr/README.md); this document links to them instead of repeating the reasoning.

## 1. Context and goals

Data consumers (analysts, the data team, other DE teams) regularly need a copy of an operational table or query result in the data lake. Today each request becomes a hand-written pipeline. The platform replaces that with a declarative flow:

1. The DE team onboards a source once (a `Connection`).
2. A user writes a `SELECT` query against that connection and picks a destination, in the Web UI or as a YAML file.
3. The job becomes its own Airflow DAG. Each run compiles the request into a bounded Apache Flink batch job, runs it, verifies the result, and publishes it to the lake.

The design is inspired by Grab's [one-click ingestion platform](https://engineering.grab.com/one-click-data-ingestion-platform-with-apache-flink), scoped down to batch snapshots for v1.

### Goals (v1)

- Sources: **SQL Server**, **PostgreSQL**, **MySQL**, **BigQuery**, and **REST APIs** through a landing topic on Redpanda ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)).
- Destination: **Azure Data Lake Storage Gen2** (Blob Storage with hierarchical namespace).
- Formats: **Parquet** and **Delta Lake**, partitioned by `ingest_date`.
- Users can write **free-form read-only SQL** (joins, CTEs, aggregations).
- Every source type and sink type is described by a **versioned YAML template**; adding a new source of an existing type requires no code.
- A job **stops by itself** when the source data is exhausted, and a run is only marked successful after **row-count verification**.
- Every job is a **YAML file**. The Web UI writes the same files the DE team can edit and review in Git.

### Non-goals (v1)

- Change data capture and streaming ingestion.
- A custom scheduler: Airflow schedules and orchestrates runs ([ADR-0008](adr/0008-airflow-dag-per-job.md)).
- Kubernetes: v1 runs on virtual machines with Docker Compose ([ADR-0007](adr/0007-flink-standalone-session-cluster.md)).
- Transformations beyond what the user's `SELECT` expresses.
- Sinks other than ADLS Gen2 (S3 and GCS are planned; the design keeps them pluggable).

## 2. Overview

![Architecture](assets/architecture.svg)

| Plane | Responsibility | Runs on (prod) |
|---|---|---|
| **Control plane** | Web UI, Ingestion API: templates, validation, preview, YAML files | VM 1 |
| **Orchestration** | Airflow: one DAG per job; preflight, render, submit, wait, verify, publish | VM 1 |
| **Execution plane** | Flink 1.20 standalone session cluster | JobManager on VM 1, TaskManagers on VM 2 |
| **Storage plane** | Sources (read-only) and the lake (ADLS Gen2) | Existing infrastructure |

In non-prod every component runs in one Docker Compose project on GitHub Codespaces ([ADR-0009](adr/0009-environments.md)).

The control plane and Airflow never move data, with one exception: for API sources, Airflow's `fetch` task lands the API's records on Redpanda, so Flink never calls an API ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)). Flink never decides whether a run succeeded.

## 3. Components

### 3.1 Web UI

React, Vite, TypeScript and shadcn/ui (Base UI), with a CodeMirror 6 editor for SQL and YAML. Three main screens:

| Screen | Content |
|---|---|
| **Connections** | List of connections; "New connection" form; "Test connection" |
| **New job** | Wizard: Source (connection, SQL editor, validation, preview) → Sink → Schedule → Review (form and live YAML side by side) → Save or Export YAML |
| **Jobs** | The saved jobs, a link to each job's Airflow DAG and the Flink web UI, invalid files flagged. Runs and history are watched in Airflow ([ADR-0017](adr/0017-ui-opens-pull-requests-on-orchestration.md)) |

Forms are generated from the parameter declarations of each template by a small renderer in the UI, so a new template appears without frontend changes. The UI holds no business logic; it calls the Ingestion API. Until the API exists it runs against an in-browser mock with the same interface.

The UI is kept small because non-prod runs in Codespaces: CodeMirror instead of Monaco, no form library, and the editor and form pages are lazy-loaded.

UI references: Airbyte (connection setup with a connection test), Kestra (form and YAML side by side), Apache StreamPark (job list linking to the native Flink web UI).

### 3.2 Ingestion API

Python 3.12 / FastAPI. Business logic lives in a shared library in `code/control-plane/` that the API, the `ingestctl` CLI and the Airflow tasks all use.

| Module | Responsibility |
|---|---|
| **Template registry** | Loads `code/templates/**`, keeps every version, exposes JSON Schemas |
| **Spec / SQL validator** | Validates YAML against JSON Schema; parses and checks user SQL with `sqlglot` ([ADR-0005](adr/0005-free-form-sql.md)) |
| **Config store** | Reads and writes the working copy `pipelines/connections/<name>.yaml` and `pipelines/jobs/<name>.yaml` (git-ignored; the real files are in the orchestration repository); enforces file name = `name` and immutable names |
| **Preview / preflight** | Preview, schema introspection, partition bounds and `COUNT(*)` against the source |
| **Renderer** | Jinja2: template + connection + job + preflight results → Flink submission request (the runner reads the YAML files itself) |
| **Flink client** | Starts the PyFlink runner, polls and cancels jobs through the Flink REST API |
| **Publisher** | Verifies row counts and atomically publishes staged output ([ADR-0004](adr/0004-lake-layout-and-delta-commit.md)) |
| **Pull request publisher** | Opens a pull request on data-onboarding-orchestration with the saved file through the GitHub REST API ([ADR-0017](adr/0017-ui-opens-pull-requests-on-orchestration.md)). The API has no Airflow client |

`ingestctl` wraps the same library (`validate`, `preflight`, `render`, `submit`, `run`, `status`) so the DE team can work entirely from Git.

### 3.3 Airflow

Airflow 3 orchestrates every run ([ADR-0008](adr/0008-airflow-dag-per-job.md)). It lives in [data-onboarding-orchestration](https://github.com/thanhphat2609/data-onboarding-orchestration) ([ADR-0016](adr/0016-airflow-moves-to-orchestration.md)) and reads this repository's files from a read-only checkout:

- One factory file, `dags/ingestion/ingestion_dag_factory.py` in that repository, registers **one DAG per job file**, with DAG id **`ingest__<name>`**.
- Tasks: validate → submit → wait → verify → publish, each a call to the Flink REST API ([ADR-0020](adr/0020-flink-verifies-and-publishes.md)). Airflow opens neither the source nor the lake.
- `max_active_runs=1` per DAG; pool `conn__<connection>` limits concurrent runs per connection; a slot pool limits the total parallelism sent to Flink.
- On-demand runs from the UI or the CLI trigger the same DAG through the Airflow REST API.
- **API sources** (`rest_api` template, which declares `fetch: rest_api`) get a `fetch` task before `submit`: it pages through the API, writes one Redpanda message per record to the job's topic `ingest.<job>` and hands the run's offsets to `submit` (§3.9).
- The `publish` task emits an Airflow Asset for the table root URI, so downstream DAGs (for example dbt in another repository) run when the table is published.
- Airflow is shared: DAGs for each repository live in `dags/<repo>/` of data-onboarding-orchestration.

### 3.4 Metadata DB

One PostgreSQL 16 instance holds two databases for this repository: Airflow's metadata database and the platform database. The instance is the platform's shared server, hosted by the data-onboarding-agent stack on VM 1, which also keeps its own database there. Airflow reaches it over the Docker network `data-platform`, and a standalone non-prod Codespace runs a local instance instead ([ADR-0011](adr/0011-shared-postgresql-server.md)). Connections, jobs and templates are YAML files, versioned in Git, not database tables. The platform database records run details from Phase 5:

| Table | Content |
|---|---|
| `runs` | One row per run, keyed by DAG id and run id: `ingest_date`, Flink job id, expected rows, written rows, output paths, submission request, error |
| `run_events` | Append-only state transitions and diagnostics |

Why a separate `platform` database instead of tables in `airflow`:
- **Airflow owns its schema.** `airflow db migrate` changes it on upgrades and `airflow db clean` purges old runs, so it is operational state, not a record to keep.
- **Airflow doesn't model these details:** Flink job id, expected and written rows, output paths, the submission request.
- **Own role and password** (`platform`): the run records survive Airflow upgrades and clean-ups, and Airflow's credentials can't change them.

Until Phase 5 the `platform` database exists but is empty. It is created on the first start anyway, because the server's init script only runs on an empty volume; adding it later would mean creating the role and database by hand as the superuser.

Roles on the shared server, one password each: `postgres` (superuser, admin only, stays in the agent stack's `.env`), `airflow` (Airflow, `AIRFLOW_DB_PASSWORD` here), `platform` (run records, `PLATFORM_DB_PASSWORD` once prod uses them) and `agent` (the agent's sessions). Each role can only reach its own database. How to connect and check every table: [postgresql.md](postgresql.md).

### 3.5 Ingestion runner

A single generic **PyFlink** program ([ADR-0010](adr/0010-pyflink-runner.md)), written with the Table API and Flink SQL only, so the job itself runs entirely in the JVM. It runs on the JobManager, the only Flink node that needs Python; connectors, JDBC drivers and the `flink-azure-fs-hadoop` plugin are part of the Flink image. It receives the path to a job file and reads that file, its connection and the two templates as merged: there is no resolved spec ([ADR-0010](adr/0010-pyflink-runner.md), updated 2026-11-02). It:

1. Resolves secret references when it builds the job graph (§3.7).
2. Asks the source for the query's columns and types (JDBC metadata through the Flink JVM) and, for a partitioned scan, the partition column's bounds.
3. Declares the source with `CREATE TABLE`: the Flink JDBC table connector over the job's query as a derived table `(<query>) AS q`, with a partitioned scan when the job sets a `partition_column` (table mode and query mode are the same to the runner; Phase 3's rewrites simplify the query before it gets here); or the BigQuery connector (to do).
4. Adds audit columns `ingest_date`, `_ingest_run_id`, `_ingested_at` as SQL literals.
5. Writes Parquet into the run's staging location, `_staging/<job>/<run_id>/` of the sink's storage root, with an `INSERT ... SELECT` into the filesystem connector.

The code is in `code/runner/` ([README](../code/runner/README.md)); started a second time with `--publish-rows`, it moves a verified run to the table path ([ADR-0020](adr/0020-flink-verifies-and-publishes.md)).

### 3.6 Flink session cluster

A standalone session cluster ([ADR-0007](adr/0007-flink-standalone-session-cluster.md)) with `execution.runtime-mode: BATCH` for every run:

- **JobManager** on VM 1: REST API and web UI on port 8081, RPC and blob server for the TaskManagers.
- **TaskManagers** on VM 2, each with a fixed number of task slots shared by all runs.
- Each run is one Flink job started with `POST /jars/{flink-python}/run`, entry class `org.apache.flink.client.python.PythonDriver`, arguments `-py <runner>/main.py --job <path> --run-id <run_id> --ingest-date <date>`. The job and connection files are mounted read-only on the JobManager.

### 3.7 Secrets and identity

- Connections store secret references, never values:
  - `env://<VAR>` in non-prod: values come from Codespaces secrets or a local `.env` file, injected into the API, Airflow and Flink containers.
  - `kv://<vault>/<secret>` in prod: Azure Key Vault, accessed with the VM's managed identity if the VMs run on Azure (open question, Phase 6). Until then prod uses `env://` too: the values are GitHub secrets that the Deploy workflow writes into `sources.env` on VM 1 ([ADR-0013](adr/0013-prod-settings-in-github.md)).
- The runner resolves references when it builds the job graph. Secret values never appear in program arguments, the Flink web UI or Airflow logs.
- Every source connection uses a dedicated **read-only** database principal. This is the primary security control; SQL validation is a second layer.
- ADLS Gen2 access: a service principal from Codespaces secrets in non-prod; managed identity in prod (to be confirmed). The prototype uses the account key in the Flink configuration of both VMs, and needs an account with soft delete off ([ADR-0019](adr/0019-runner-on-the-prototype-cluster.md)).
- UI sign-in: one shared login (`UI_PASSWORD`, HTTP basic auth in nginx, covers the API too) plus the firewall. Entra ID SSO (Phase 6) is postponed because of its cost.

### 3.8 Observability

- Airflow UI per DAG: schedule, run history, task logs, retries.
- Flink web UI on the JobManager for running and recently finished jobs.
- Flink metrics through the Prometheus reporter; Grafana dashboards per run and per connection; Flink History Server for older jobs (Phase 5).
- Run counts, output paths and errors in the `runs` table, exposed by the API and shown in the UI.

### 3.9 Landing topics for API sources (Redpanda)

REST APIs differ in auth, pagination, rate limits and retries; Flink has no generic HTTP source. So API data reaches Flink in two steps ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)):

```
Airflow fetch (ingestion.rest_api)          Redpanda                       Flink (runner)
API pages -> one message per record  ->  ingest.<job>, partition 0  ->  table `landing`, offsets [start, end)
          returns {topic, start_offset, end_offset, records}            -> the job's Flink SQL -> Parquet/Delta
```

- Everything API-specific lives in `fetch`, so the Flink side is the same for every API. When an API breaks, `fetch` fails with its message and Flink is never started.
- `landing` keeps each record's JSON unchanged in `payload` (plus `_offset` and `_fetched_at`). The job's query is Flink SQL over it, for example `CAST(JSON_VALUE(payload, '$.id') AS BIGINT)`, or `payload` as is, to be parsed in dbt.
- Both `scan.startup.mode` and `scan.bounded.mode` are `specific-offsets`, so the read is bounded and ends in `FINISHED` (§5). The expected row count is `fetch`'s `records`.
- Redpanda runs on VM 1 (non-prod: in the Compose project) with 7-day retention, so a run can be read again without calling the API. Airflow needs `confluent-kafka` (its image, `infrastructure/docker/airflow/`) and the control plane library on `PYTHONPATH`.

## 4. Run lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant API as Web UI + Ingestion API
    participant FS as pipelines/jobs/ files
    participant AF as Airflow
    participant SRC as Source DB
    participant JM as Flink JobManager
    participant TM as Flink TaskManagers
    participant LAKE as ADLS Gen2

    U->>API: create job (forms, SQL, preview)
    API->>SRC: validate + preview
    API->>FS: write pipelines/jobs/<name>.yaml
    AF->>FS: DAG factory parses → DAG ingest__<name>
    Note over AF: schedule fires, or "Run now" via Airflow REST API
    AF->>JM: POST /jars/{id}/run --job <path>
    JM->>SRC: schema, bounds, COUNT
    JM->>TM: deploy tasks
    TM->>SRC: bounded parallel read
    TM->>LAKE: write Parquet to _staging/<job>/<run_id>
    AF->>JM: poll job status until FINISHED
    AF->>JM: read both row counts, verify
    AF->>JM: POST /jars/{id}/run --publish-rows
    JM->>LAKE: rename staging into the table
    AF-->>API: run succeeded (Airflow API + runs table)
```

### Run states

Airflow tasks drive the run; the `runs` table records the platform state:

```
SUBMITTED → RUNNING → VERIFYING → PUBLISHING → SUCCEEDED
    └──────────┴───────────┴────────────┴──→ FAILED | TIMED_OUT | CANCELLED
```

- At most one active run per job (`max_active_runs=1`). Backfills run one `ingest_date` at a time.
- Re-running a finished `(job, ingest_date)` replaces that partition (idempotent).
- Retries re-run the whole run; partial output only ever exists in staging.

## 5. Bounded execution and completion detection

Details and alternatives: [ADR-0002](adr/0002-bounded-batch-execution.md).

| Layer | Mechanism |
|---|---|
| **L1 Bounded by design** | `execution.runtime-mode: BATCH` with bounded sources only. The set of splits is fixed at start; when every split is read the job reaches `FINISHED`. Nothing polls the source for "more data". |
| **L2 Fixed cut-off** | Preflight captures `run_ts` and partition bounds (`MIN/MAX`) and passes them as constants, so rows inserted during the run cannot extend it. An optional `snapshot_column` that adds `<= run_ts` is planned. SQL Server reads from a readable secondary with `applicationIntent=ReadOnly`; BigQuery queries are materialized into a temp table first. |
| **L3 Detection** | The Airflow `wait` task polls the Flink REST API (`GET /jobs/{job_id}`) as a deferrable task. A hard timeout per run (default `2h`) cancels the Flink job and marks the run `TIMED_OUT`. |
| **L4 Verification** | Expected rows come from a `COUNT(*)` on the source before the read; written rows are the records Flink's sink received ([ADR-0020](adr/0020-flink-verifies-and-publishes.md)). Policy per job: `exact`, `tolerance` (percentage), or `skip`. A mismatch fails the run and keeps staging for debugging. |

## 6. Configuration model

Four YAML kinds, each owned by a different role. Full field reference: [configuration-spec.md](configuration-spec.md).

| Kind | Owner | Purpose |
|---|---|---|
| `SourceTemplate` | Platform team | Describes a source type: connector, parameters, defaults, type mapping, preflight SQL per dialect |
| `SinkTemplate` | Platform team | Describes a destination type: format, URI pattern, layout, write options |
| `Connection` | DE team (UI or pull request) | One onboarded source instance plus load limits |
| `IngestionJob` | Users / data team (UI or pull request) | Connection + query + sink + verification + runtime settings + schedule; one file = one DAG |

The renderer turns the job into a **Flink submission request** (the arguments for the runner), stored per run for audit and replay; the runner reads the YAML files themselves. Why not Flink CDC pipeline YAML: [ADR-0003](adr/0003-own-yaml-model.md).

## 7. Query handling

Users write free-form read-only SQL in the source's own dialect ([ADR-0005](adr/0005-free-form-sql.md)).

1. **Parse** with `sqlglot` using the template's dialect (`tsql`, `postgres`, `mysql`, `bigquery`; `flink` for API sources, read with sqlglot's ANSI dialect, and only the table `landing` and CTEs over it are allowed).
2. **Reject** anything that is not exactly one read-only query: multiple statements, DML/DDL, `SELECT ... INTO`, procedure calls, and dialect-specific escape hatches (`OPENROWSET`, `OPENQUERY`, `dblink`, `pg_sleep`, ...).
3. **Require** unique, named output columns.
4. **Choose the mode:**
   - *Table mode*: a single table with projection and filter. Uses the Flink JDBC table connector, which supports filter push-down and partitioned scans.
   - *Query mode*: everything else. The user's SQL becomes a derived table `(<query>) AS q` for the same connector; CTEs are inlined into derived tables first (recursive CTEs are rejected).
5. **Rewrite through the AST, never by string concatenation**, to build preview, count, bounds and partitioned variants. Every variant wraps the query as a derived table, so non-recursive CTEs are inlined into derived tables (`SELECT * FROM (WITH ...)` is invalid in T-SQL), recursive CTEs are rejected, and a top-level `ORDER BY` is removed.
6. **Partitioning** is optional. With a numeric or date `partition_column` from the output, the query is split into `BETWEEN ? AND ?` ranges, read at the same time; without one the source runs with parallelism 1.
7. **BigQuery**: the query is dry-run first (bytes estimate, schema). The run materializes it into `temp_dataset.ingest_<run_id>` with a 24h expiration and reads that table through the Storage Read API.

Preflight on complex queries executes them more than once (count and bounds). Jobs can set `verify.row_count: skip` and leave `partition_column` empty to avoid that cost.

## 8. Destinations and lake layout

Details and alternatives: [ADR-0004](adr/0004-lake-layout-and-delta-commit.md).

```
abfss://raw@<account>.dfs.core.windows.net/
  parquet/<system>/<schema>/<table>/ingest_date=YYYY-MM-DD/part-*.parquet
                                   /ingest_date=YYYY-MM-DD/_SUCCESS
  delta/<system>/<schema>/<table>/_delta_log/
                                 /ingest_date=YYYY-MM-DD/part-*.parquet
  _staging/<job>/<run_id>/...
```

- **Partitioning**: every table is partitioned by `ingest_date`, so the lake keeps one snapshot per ingest day. A re-run for the same `ingest_date` replaces only that partition.
- **Parquet**: the runner writes to staging. Once the row count is verified it replaces the target `ingest_date=` directory with directory renames (each atomic on ADLS Gen2 with hierarchical namespace); `_SUCCESS` and `_manifest.json` are part of the renamed folder ([ADR-0020](adr/0020-flink-verifies-and-publishes.md)).
- **Delta** (preferred option, confirmed in the Phase 2 spikes): the runner writes Parquet files under the table root in a run-specific directory. The publisher then makes a **single Delta commit** that adds the new files and removes the previous files of that `ingest_date`. Files are invisible to readers until that commit. The fallback is the `delta-flink` sink with append plus a cleanup delete.
- **Audit columns** on every row: `ingest_date`, `_ingest_run_id`, `_ingested_at`.
- The storage account **must** have hierarchical namespace enabled. Data (`raw`) and Flink system files (`flink`: history archive) live in separate containers.

Adding S3 or GCS later means adding a sink template (URI scheme plus filesystem plugin) and a publisher strategy; the runner stays unchanged.

## 9. Triggering and scheduling

Details: [ADR-0008](adr/0008-airflow-dag-per-job.md).

- Every job file `pipelines/jobs/<name>.yaml` of the orchestration repository ([ADR-0017](adr/0017-ui-opens-pull-requests-on-orchestration.md)) becomes the DAG `ingest__<name>`; its `schedule` field becomes the DAG schedule. Without `schedule`, the job only runs on demand.
- On-demand runs (the Airflow UI, `ingestctl run <name>`) trigger the same DAG through the Airflow REST API with an optional `ingest_date` (default: the logical date in `Asia/Ho_Chi_Minh`), which also enables backfills.
- Downstream pipelines schedule on the Asset of a published table instead of a time or a DAG name.
- New and changed job files are picked up when the DAG processor re-parses the factory, without restarting Airflow. The Web UI opens a pull request there for every save and the merge is what Airflow sees; the prod sync described in ADR-0012 is reworked for this in (Phase 6).

## 10. Deployment topology

Details: [ADR-0007](adr/0007-flink-standalone-session-cluster.md), [ADR-0009](adr/0009-environments.md).

| Environment | Layout | Storage | Purpose |
|---|---|---|---|
| **non-prod** | GitHub Codespaces; two Docker Compose projects: Airflow and PostgreSQL (local `local-db` profile, or the shared server when the agent stack runs on the same host, [ADR-0011](adr/0011-shared-postgresql-server.md)) in data-onboarding-orchestration, and here Web UI, API, Flink JobManager + TaskManager, Redpanda ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)). The test sources (SQL Server, PostgreSQL, MySQL, a REST API) are a separate Compose project, `non-prod/example-sources/`, started by hand for demos; `pipelines/` starts empty | Dev ADLS Gen2 account (Azurite does not fully support `abfss://` with hierarchical namespace) | Phases 1–5 |
| **prod** | VM 1: Web UI, API, Airflow, Flink JobManager, Redpanda (landing for API sources; VM 2 reads it on port 19092), plus the data-onboarding-agent stack (agent web app, the shared PostgreSQL server, SearXNG for its web research). VM 2: Flink TaskManagers | Prod ADLS Gen2 account | Phase 6, once the VMs exist |

Prod network requirements: VM 2 reaches the JobManager RPC and blob server ports on VM 1; TaskManager ports use fixed ranges; both VMs reach the sources and ADLS Gen2.

All container definitions live in `infrastructure/`:

```
infrastructure/
  docker/            Dockerfiles: flink, api, ui
  non-prod/          docker-compose.yml, .env.example
  prod/vm1/          docker-compose.yml (Phase 6)
  prod/vm2/          docker-compose.yml (Phase 6)
.devcontainer/       Codespaces definition (GitHub requires it at the repository root)
```

## 11. Technology stack

| Concern | Choice |
|---|---|
| Engine | Apache Flink 1.20, standalone session cluster |
| Connectors | `flink-connector-jdbc` 3.3.x (`-1.20`), `flink-sql-connector-kafka` 3.3.0-1.20, Google `flink-bigquery-connector`, Flink filesystem connector + Parquet format, `flink-azure-fs-hadoop` |
| Landing for API sources | Redpanda (Kafka API), written by Airflow with `confluent-kafka` ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)) |
| Orchestration and scheduling | Apache Airflow 3 |
| Runner | PyFlink 1.20 (Python 3.11), Table API and SQL only |
| Control plane | Python 3.12, FastAPI, Pydantic v2, Jinja2, sqlglot, delta-rs, pyarrow |
| Metadata | PostgreSQL 16 (Airflow metadata + platform database), on the shared server of the agent stack ([ADR-0011](adr/0011-shared-postgresql-server.md)) |
| UI | React, Vite, TypeScript, Tailwind CSS, shadcn/ui (Base UI), CodeMirror 6, TanStack Query, nginx (static serving) |
| Infrastructure | Docker Compose; GitHub Codespaces (non-prod); two VMs (prod) |
| Secrets / identity | Environment variables (non-prod); GitHub secrets written to the VMs by the Deploy workflow (prod, [ADR-0013](adr/0013-prod-settings-in-github.md)), later Azure Key Vault (to be confirmed); Entra ID SSO |
| Observability | Airflow UI, Flink web UI, Prometheus, Grafana, Flink History Server |

Exact versions are pinned in Phase 1 (Airflow, PostgreSQL, Flink image) and at the end of the Phase 2 spikes (connectors).

## 12. Repository layout

```
.devcontainer/            GitHub Codespaces definition (starts non-prod)
.github/                  CI workflows (Phase 3)
code/                     everything the platform team writes and deploys
  ui/                     Web UI (React)
  control-plane/          shared library, Ingestion API (FastAPI), ingestctl CLI
  airflow/                DAG factory; mounted on Airflow at dags/ingestion/
  runner/                 generic Flink job (PyFlink)
  templates/              versioned source and sink templates, JSON Schemas
    sources/  sinks/  runtime/  schemas/
pipelines/                YAML owned by users and the DE team, one file per object
  connections/            onboarded sources (connections/<name>.yaml)
  jobs/                   ingestion jobs; jobs/<name>.yaml becomes DAG ingest__<name>
infrastructure/           Dockerfiles and Docker Compose per environment
  docker/  non-prod/  prod/
docs/                     architecture, roadmap, configuration spec, ADRs
```

- **`code/`** holds everything the platform team builds. Each component keeps its own language layout inside (`code/ui/src/`, `code/control-plane/src/`, ...), and its own build files at its root.
- **`pipelines/`** holds data, not code: the YAML files users create in the UI or by pull request. It is separate from `code/` because it is synced to Airflow independently of code deployments ([ADR-0008](adr/0008-airflow-dag-per-job.md)) and can have its own reviewers.
- **`infrastructure/`** holds everything that defines containers and environments ([ADR-0009](adr/0009-environments.md)). `.devcontainer/` stays at the root because GitHub only reads it there.

Directories are created in the phase that first needs them (see [roadmap.md](roadmap.md)).

## 13. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Delta commit strategy does not work as designed on ADLS Gen2 | No Delta output | Phase 2 spike; fallback to `delta-flink` sink |
| `flink-bigquery-connector` has no Flink 1.20 build | No BigQuery source | Phase 2 spike; fallback to `EXPORT DATA` to GCS and read files |
| Runs share one session cluster | A heavy run delays or starves others | Airflow pools per connection and for task slots; parallelism caps |
| JobManager is a single point of failure | Running jobs fail on restart | The run is repeated from Airflow; staging keeps the lake clean; HA in Phase 7 |
| Codespaces resources and idle stop | Slow or interrupted non-prod | Large machine type; long-running checks only in prod |
| Files written by the UI drift from Git | Jobs that nobody reviewed | Non-prod writes into the repository working tree; in prod each save opens a pull request, reviewed and merged before it reaches VM 1 ([ADR-0014](adr/0014-prod-save-flow.md), proposed) |
| Full reads overload OLTP databases | Production impact | Read replicas, per-connection concurrency and partition limits, optional run windows |
| Inconsistent snapshot with parallel reads | Missing or duplicated rows | Fixed bounds, `run_ts`, snapshot isolation, tolerance policy |
| Heavy or unsafe user SQL | Source load, BigQuery cost | Read-only principals, AST validation, `statement_timeout`, BigQuery dry-run byte limit |
| Unsupported column types | Mid-run failures | Type mapping in templates; preflight rejects unsupported types and suggests a `CAST` |
| Many small files | Slow downstream reads | Parallelism derived from row estimates, target file size, Delta compaction |
