# Configuration Spec

Status: **Draft (Phase 0)**. This spec is formalized as JSON Schemas in Phases 1 (SQL Server, `IngestionJob`) and 3 (all kinds); until then this document is the reference. The files under `code/templates/` are the source of truth for template contents; the snippets below are copies.

All configuration is YAML. Every document has a `kind` and a `name`. Names are lowercase kebab-case (`^[a-z][a-z0-9-]{2,62}$`) and unique per kind. Templates are referenced as `<name>@<version>`.

| Kind | Location | Owner |
|---|---|---|
| `SourceTemplate` | `code/templates/sources/<name>.yaml` | Platform team |
| `SinkTemplate` | `code/templates/sinks/<name>.yaml` | Platform team |
| `Connection` | `pipelines/connections/<name>.yaml` | DE team |
| `IngestionJob` | `pipelines/jobs/<name>.yaml`, written by hand or by the UI; one file = one Airflow DAG | Users, data team |

The file name must equal `name` (`pipelines/connections/<name>.yaml`, `pipelines/jobs/<name>.yaml`); the API, `ingestctl validate` and CI reject a mismatch. A job's `name` cannot change once the job exists, because it is also the DAG id ([ADR-0008](adr/0008-airflow-dag-per-job.md)).

## Common types

| Type | Meaning |
|---|---|
| `string`, `int`, `bool` | Scalars |
| `enum` | One of `values` |
| `secret_ref` | `env://<VAR>` (non-prod) or `kv://<vault-name>/<secret-name>` (prod). Resolved at runtime only; never stored resolved |
| `duration` | `30s`, `15m`, `2h` |
| `list` | List of scalars |

Template parameters are declared as `<param>: { type, required, default, min, max, values, description }`.

---

## SourceTemplate

Describes a source **type**. Adding a new database of an existing type does not require a new template.

| Field | Required | Description |
|---|---|---|
| `kind` | yes | `SourceTemplate` |
| `name`, `version` | yes | Version is an integer; bump on any breaking change |
| `connector` | yes | `jdbc`, `bigquery`, or `kafka` (API sources: Flink reads a landing topic, [ADR-0015](adr/0015-rest-api-source-via-redpanda.md)) |
| `dialect` | yes | sqlglot dialect: `tsql`, `postgres`, `mysql`, `bigquery`; `flink` for API sources (Flink SQL over the table `landing`) |
| `driver` | jdbc | JDBC driver class |
| `url` | jdbc | Jinja template for the JDBC URL |
| `connection_params` | yes | Parameters a `Connection` must provide |
| `read_params` | yes | Parameters an `IngestionJob` may set under `source.read` |
| `fetch` | no | A task the DAG runs before `submit` to land the data first. Only `rest_api` (API → Redpanda, [ADR-0015](adr/0015-rest-api-source-via-redpanda.md)); omitted: Flink reads the source itself |
| `landing` | kafka | `topic` (per job, `{{ job }}`) and `table`: the Flink `CREATE TABLE landing` with `{{ topic }}`, `{{ bootstrap_servers }}`, `{{ start_offset }}`, `{{ end_offset }}` |
| `preflight` | jdbc, bigquery | Dialect-specific SQL templates: `preview`, `count`, `bounds`. `{{ query }}` is an AST-rewritten query, never raw user text |
| `type_mapping` | jdbc, bigquery | Source type → Flink SQL type |
| `unsupported_types` | no | Types rejected at preflight with a `CAST` suggestion |

### `code/templates/sources/sqlserver.yaml`

```yaml
kind: SourceTemplate
name: sqlserver
version: 1
connector: jdbc
dialect: tsql
driver: com.microsoft.sqlserver.jdbc.SQLServerDriver
url: "jdbc:sqlserver://{{ host }}:{{ port }};databaseName={{ database }};encrypt={{ encrypt }};trustServerCertificate={{ trust_server_certificate }};applicationIntent=ReadOnly"

connection_params:
  host:                     { type: string, required: true }
  port:                     { type: int, default: 1433 }
  database:                 { type: string, required: true }
  username:                 { type: string, required: true }
  password:                 { type: secret_ref, required: true }
  encrypt:                  { type: bool, default: true }
  trust_server_certificate: { type: bool, default: false }

read_params:
  fetch_size:       { type: int, default: 10000, min: 100, max: 100000 }
  partition_column: { type: string, description: "Numeric or date output column" }
  partition_num:    { type: int, default: 4, min: 1, max: 32 }

preflight:
  preview: "SELECT TOP ({{ limit }}) * FROM ({{ query }}) AS q"
  count:   "SELECT COUNT_BIG(*) FROM ({{ query }}) AS q"
  bounds:  "SELECT MIN({{ column }}), MAX({{ column }}) FROM ({{ query }}) AS q"

type_mapping:
  bit: BOOLEAN
  tinyint: SMALLINT
  smallint: SMALLINT
  int: INT
  bigint: BIGINT
  decimal: "DECIMAL({{ precision }}, {{ scale }})"
  numeric: "DECIMAL({{ precision }}, {{ scale }})"
  money: DECIMAL(19, 4)
  real: FLOAT
  float: DOUBLE
  char: STRING
  varchar: STRING
  nchar: STRING
  nvarchar: STRING
  uniqueidentifier: STRING
  date: DATE
  datetime: TIMESTAMP(3)
  datetime2: "TIMESTAMP({{ scale }})"
  varbinary: BYTES

unsupported_types: [sql_variant, hierarchyid, geography, geometry, xml, datetimeoffset]
```

### `code/templates/sources/postgresql.yaml` (differences)

```yaml
kind: SourceTemplate
name: postgresql
version: 1
connector: jdbc
dialect: postgres
driver: org.postgresql.Driver
url: "jdbc:postgresql://{{ host }}:{{ port }}/{{ database }}?sslmode={{ sslmode }}"

connection_params:
  host:     { type: string, required: true }
  port:     { type: int, default: 5432 }
  database: { type: string, required: true }
  username: { type: string, required: true }
  password: { type: secret_ref, required: true }
  sslmode:  { type: enum, values: [require, verify-ca, verify-full], default: require }

read_params:
  fetch_size:       { type: int, default: 10000 }
  auto_commit:      { type: bool, default: false, description: "Must be false for fetch_size to stream" }
  partition_column: { type: string }
  partition_num:    { type: int, default: 4, min: 1, max: 32 }

preflight:
  preview: "SELECT * FROM ({{ query }}) AS q LIMIT {{ limit }}"
  count:   "SELECT COUNT(*) FROM ({{ query }}) AS q"
  bounds:  "SELECT MIN({{ column }}), MAX({{ column }}) FROM ({{ query }}) AS q"

# uuid, json, jsonb, arrays -> STRING; timestamptz -> TIMESTAMP_LTZ(6)
```

### `code/templates/sources/bigquery.yaml` (differences)

```yaml
kind: SourceTemplate
name: bigquery
version: 1
connector: bigquery
dialect: bigquery

connection_params:
  project_id:      { type: string, required: true }
  location:        { type: string, default: US }
  billing_project: { type: string }
  credentials:     { type: secret_ref, description: "Service account JSON; omit to use the host identity (prod)" }
  temp_dataset:    { type: string, required: true, description: "Dataset for materialized query results" }

read_params:
  max_streams:       { type: int, default: 8 }
  max_bytes_billed:  { type: int, description: "Dry-run limit; run is rejected above it" }

# Query mode: CREATE TABLE `{{ temp_dataset }}.ingest_{{ run_id }}`
#   OPTIONS (expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR))
#   AS {{ query }}
```

### `code/templates/sources/rest_api.yaml` (differences)

API sources ([ADR-0015](adr/0015-rest-api-source-via-redpanda.md)). The Airflow task `fetch` calls the API and lands one message per record on the job's Redpanda topic; Flink reads the run's offsets as the table `landing`. No `preflight` or `type_mapping`: the row count comes from `fetch`, and the record's JSON stays a `STRING`.

```yaml
kind: SourceTemplate
name: rest_api
version: 1
connector: kafka
dialect: flink
fetch: rest_api    # adds the task `fetch` before `submit` in the DAG

connection_params:
  base_url:                { type: string, required: true }
  auth:                    { type: enum, values: [none, bearer, header, query], default: bearer }
  auth_name:               { type: string, description: "Header or query parameter name (auth: header / query)" }
  token:                   { type: secret_ref, description: "Required unless auth is none" }
  timeout:                 { type: duration, default: 30s }
  max_requests_per_second: { type: int, default: 5, min: 1, max: 100 }

read_params:
  endpoint:        { type: string, required: true, description: "{{ ingest_date }} is replaced" }
  query_string:    { type: string, description: "updated_date={{ ingest_date }}&status=all" }
  records_path:    { type: string, description: "Dot path to the list of records; empty = the response is the list" }
  pagination:      { type: enum, values: [none, page, offset, cursor], default: none }
  page_param:      { type: string, default: page }
  page_size_param: { type: string, default: page_size }
  page_size:       { type: int, default: 100, min: 1, max: 10000 }
  cursor_path:     { type: string }
  cursor_param:    { type: string, default: cursor }
  max_pages:       { type: int, default: 1000, min: 1, max: 100000 }

landing:
  topic: "ingest.{{ job }}"
  table: |
    CREATE TABLE landing (payload STRING, _offset BIGINT METADATA FROM 'offset' VIRTUAL,
      _fetched_at TIMESTAMP_LTZ(3) METADATA FROM 'timestamp' VIRTUAL)
    WITH ('connector' = 'kafka', 'format' = 'raw', 'scan.startup.mode' = 'specific-offsets',
      'scan.bounded.mode' = 'specific-offsets', ...)   # full text in the file
```

Pagination: `page` sends `page_param` = 1, 2, ... and `page_size_param`; `offset` sends `page_param` = 0, 100, ... (the records read so far). Both stop at a page shorter than `page_size`. `cursor` sends the value at `cursor_path` of the previous response as `cursor_param` and stops when it is empty. The run fails beyond `max_pages`, on HTTP 4xx other than 429, and after 5 failed attempts on 429 or 5xx.

Example job (`infrastructure/non-prod/example-sources/examples/jobs/shop-api-orders-daily.yaml`, created in the Web UI during a demo):

```yaml
connection: shop-api-nonprod
source:
  query: |
    SELECT CAST(JSON_VALUE(payload, '$.order_id') AS BIGINT) AS order_id, payload, _fetched_at
    FROM landing
  read:
    endpoint: /orders
    query_string: updated_date={{ ingest_date }}
    records_path: data
    pagination: page
    page_size: 50
```

---

## SinkTemplate

| Field | Required | Description |
|---|---|---|
| `kind` | yes | `SinkTemplate` |
| `name`, `version` | yes | |
| `format` | yes | `parquet` or `delta` |
| `uri` | yes | Jinja template for the table root URI |
| `staging_uri` | Parquet sinks | Jinja template for where the runner writes: the parameters plus `job` and `run_id`. After the row check the runner renames `<staging>/ingest_date=<date>` into the table root ([ADR-0004](adr/0004-lake-layout-and-delta-commit.md)) |
| `params` | yes | Parameters an `IngestionJob` sets under `sink.params` |
| `partition_by` | yes | Always starts with `ingest_date` in v1 |
| `publish` | yes | Publisher strategy: `rename_partition` (Parquet) or `delta_commit` (Delta) |

### `code/templates/sinks/adls_parquet.yaml`

```yaml
kind: SinkTemplate
name: adls_parquet
version: 1
format: parquet
uri: "abfss://{{ container }}@{{ storage_account }}.dfs.core.windows.net/parquet/{{ path }}"
staging_uri: "abfss://{{ container }}@{{ storage_account }}.dfs.core.windows.net/_staging/{{ job }}/{{ run_id }}"

params:
  storage_account:     { type: string, required: true }
  container:           { type: string, default: raw }
  path:                { type: string, required: true, description: "<system>/<schema>/<table>" }
  compression:         { type: enum, values: [snappy, zstd], default: snappy }
  target_file_size_mb: { type: int, default: 256 }

partition_by: [ingest_date]
publish: rename_partition
```

### `code/templates/sinks/adls_delta.yaml`

```yaml
kind: SinkTemplate
name: adls_delta
version: 1
format: delta
uri: "abfss://{{ container }}@{{ storage_account }}.dfs.core.windows.net/delta/{{ path }}"

params:
  storage_account:     { type: string, required: true }
  container:           { type: string, default: raw }
  path:                { type: string, required: true }
  target_file_size_mb: { type: int, default: 256 }
  schema_evolution:    { type: enum, values: [fail, add_columns], default: fail }

partition_by: [ingest_date]
publish: delta_commit
```

---

## Connection

One onboarded source. Created by the DE team through the UI or a pull request.

| Field | Required | Description |
|---|---|---|
| `kind` | yes | `Connection` |
| `name` | yes | |
| `template` | yes | `<source-template>@<version>` |
| `owner` | yes | Team responsible for the connection |
| `params` | yes | Values for the template's `connection_params` |
| `limits.max_concurrent_runs` | no | Default `2`; becomes the size of the Airflow pool `conn__<name>` |
| `limits.max_partition_num` | no | Caps `read.partition_num`, so the connections one job opens at the same time, for every job on this connection |
| `limits.run_window` | no | Allowed local time window, for example `"19:00-06:00"`. **Not applied yet**, so the Web UI doesn't offer it |
| `access.groups` | no | Entra ID groups allowed to create jobs on this connection (enforced once SSO exists, Phase 6) |

```yaml
kind: Connection
name: crm-sqlserver-prod
template: sqlserver@1
owner: de-team
params:
  host: crm-ag-listener.internal
  database: CRM
  username: svc_ingest_ro
  password: kv://kv-dataplatform/crm-sqlserver-ro   # non-prod: env://CRM_SQLSERVER_PASSWORD
limits:
  max_concurrent_runs: 2
  max_partition_num: 8
access:
  groups: [data-team, analytics]
```

---

## IngestionJob

| Field | Required | Description |
|---|---|---|
| `kind` | yes | `IngestionJob` |
| `name` | yes | Immutable; DAG id is `ingest__<name>`. Recommended pattern `<system>-<dataset>-<frequency>` |
| `owner` | yes | Team or person accountable for the job |
| `connection` | yes | `Connection` name |
| `source.query` | yes | `SELECT <columns or *> FROM <table or view>`: the only form the runner reads from a database so far ([ADR-0010](adr/0010-pyflink-runner.md)); a save with anything else is refused. Put filters, joins and expressions in a view on the source. For API sources: Flink SQL over the table `landing` |
| `source.read` | no | Overrides for the template's `read_params` |
| `sink.template` | yes | `<sink-template>@<version>` |
| `sink.params` | yes | Values for the sink template's `params` |
| `verify.row_count` | no | `exact` (default), `tolerance`, or `skip` |
| `verify.tolerance_pct` | with `tolerance` | Allowed relative difference, for example `0.1` |
| `runtime.parallelism` | no | Default: `partition_num` when there is a `partition_column`, otherwise 1. More tasks than free slots wait their turn |
| `runtime.timeout` | no | Default `2h` |
| `runtime.retries` | no | **Not applied yet**, so the Web UI doesn't offer it: a failed run is repeated by clearing it in Airflow |
| `schedule` | no | Cron expression or Airflow preset (`@daily`); becomes the DAG schedule. Omitted: manual runs only |
| `tags` | no | Free-form labels; added to the DAG tags |

### DAG mapping

The DAG factory turns each job into one DAG ([ADR-0008](adr/0008-airflow-dag-per-job.md)):

| Job field | DAG setting |
|---|---|
| `name` | `dag_id = ingest__<name>` |
| `schedule` | `schedule`; `None` when omitted |
| `owner` | DAG owner, tag `owner:<owner>` |
| `connection` | Tag `connection:<connection>`, pool `conn__<connection>` |
| connection template | Tag `source:<template>` |
| `tags` | DAG tags, plus `ingestion` |
| `fetch` in the connection's source template | A `fetch` task before `submit` (`rest_api`: API → Redpanda) |
| `runtime.timeout` | `wait` cancels the Flink job after it |
| `sink` | Outlet `Asset(<table root URI>)` on the `publish` task, for downstream DAGs |

Every DAG uses `max_active_runs=1` and `catchup=False`.

```yaml
kind: IngestionJob
name: crm-customers-daily
owner: data-team
connection: crm-sqlserver-prod
source:
  query: |
    WITH active AS (
      SELECT customer_id, segment_id, updated_at
      FROM dbo.customers
      WHERE is_deleted = 0
    )
    SELECT a.customer_id, a.updated_at, s.segment_name
    FROM active AS a
    JOIN dbo.segments AS s ON s.segment_id = a.segment_id
  read:
    partition_column: customer_id
    partition_num: 8
sink:
  template: adls_delta@1
  params:
    storage_account: stdatalakeprod
    path: crm/dbo/customers
verify:
  row_count: exact
runtime:
  timeout: 1h
schedule: "0 2 * * *"
tags: [crm, daily]
```

### Run request

"Trigger DAG" in the Airflow UI or `ingestctl run <name>` (the Web UI has no Run now since ADR-0017). Both trigger the DAG `ingest__<name>` through the Airflow REST API and pass the fields below as DAG run `conf`:

| Field | Default | Description |
|---|---|---|
| `ingest_date` | Logical date of the DAG run in `Asia/Ho_Chi_Minh` | Target partition; any past date enables backfill |
| `triggered_by` | Caller identity | `user:<id>`, `schedule`, `cli:<user>` |
| `dry_run` | `false` | Validate, preflight and render only |

---

## Rendered output (per run, never edited by hand)

- **Flink submission request** for the session cluster ([ADR-0007](adr/0007-flink-standalone-session-cluster.md)), rendered with the defaults in `code/templates/runtime/`.

It is stored in `runs` for audit and can be re-submitted with `ingestctl submit --run <run_id>`.

```http
POST /jars/<flink-python-jar-id>/run
Content-Type: application/json

{
  "entryClass": "org.apache.flink.client.python.PythonDriver",
  "parallelism": 8,
  "programArgsList": ["-py", "/opt/runner/main.py", "--job", "/opt/ingestion/pipelines/jobs/<name>.yaml", "--run-id", "<run_id>", "--ingest-date", "<date>"]
}
```

The response contains the Flink job id; the `wait` task polls `GET /jobs/<job_id>` until the job reaches a terminal state.
