# ADR-0020: Flink counts, verifies and publishes; Airflow only calls its REST API

- Status: Accepted
- Date: 2026-12-23
- Amends: [ADR-0002](0002-bounded-batch-execution.md) and [ADR-0010](0010-pyflink-runner.md) (written rows come from Flink's record count, not from Parquet footers), [ADR-0004](0004-lake-layout-and-delta-commit.md) (staging path, how the rename is done), [ADR-0019](0019-runner-on-the-prototype-cluster.md) (runs no longer write to the table path; `--target` is gone)

## Context

Until now a run overwrote the table's partition directly, and `wait` only logged how many rows it found there: nothing compared that number with the source, and `verify.row_count` in the job file had no effect. A bad load replaced good data and still started dbt.

The count itself was made with DuckDB from dbt's environment in the Airflow image, plus a hand-written client for Azure's blob listing. Ingestion should need one engine, so that it is easy to maintain: **ingestion is Flink, transformation is dbt with DuckDB.**

## Decision

The DAG is `validate → submit → wait → verify → publish`. Airflow talks to nothing but Flink's REST API; it has no database driver, storage client or lake key for ingestion.

- **submit** starts the runner. Before the read it runs the template's `preflight.count` on the source, over JDBC in the Flink JVM, for at most 600 s. The load carries the number as the job parameter `expected_rows`.
- **Staging** is `_staging/<job>/<run_id>-try<n>/`. The job name is needed because Airflow gives DAGs with the same schedule the same run id; the try number, because a repeated task would add to the files of the first one.
- **verify** compares `expected_rows` with the records the sink received (`read-records` of the sink vertex). Flink only counts records between tasks, so the runner turns operator chaining off; with chaining it reports 0. Rules:

  | `verify.row_count` | The run passes when |
  |---|---|
  | `exact` (default) | both numbers are equal |
  | `tolerance` | they differ by at most `tolerance_pct` percent of the source |
  | `skip` | always; the source isn't counted |

  A count that can't be made fails the run. So does a run of 0 rows, whatever the policy: an empty result is more likely a fault than the truth.
- **publish** starts the runner with `--publish-rows`. On the JobManager, with Flink's file system classes, it writes `_manifest.json` and `_SUCCESS` into the staged partition, renames the current partition into the run's staging folder, and renames the staged one into the table. If the second rename fails, the old partition goes back. Then the staging folder is deleted, with failed runs of the job older than 7 days. The table Asset is emitted here, so dbt starts only after a verified publish.

Publishing can be repeated, so Airflow retries it twice. Other tasks don't retry on their own.

## Consequences

- A failed read, a killed TaskManager or a mismatch leaves the table as it was; the staged files stay for a week.
- Between the two renames readers see no partition for that date. If the JobManager dies exactly there, the date stays missing until `publish` runs again (automatic retry, or clear the task). The old data is then in `_staging/<job>/<run>/_previous`, which clean-up never deletes.
- The count is what Flink handed to the sink, not a reading of the files. A `FINISHED` job has committed its files, and the folder belongs to one attempt, so the two are the same.
- No chaining costs time: 10M PostgreSQL rows took 8-12 s instead of 6-9 s. Batch exchanges go through the TaskManager's disk, so it needs room for the largest table being loaded.
- Tables that change during the read fail with `exact`; their jobs need `tolerance`.
- A partitioned read skips rows whose `partition_column` is NULL. The check now catches this.
- `/jars/run` answers with an error when the program submits no job, so publishing ends with a one-row job named `publish <job> <run>`.
- The runner and the DAG factory change together: deploy this repository and data-onboarding-orchestration one right after the other.
- API sources still can't be loaded: `fetch` lands the records on Redpanda, and the runner only reads JDBC ([ADR-0015](0015-rest-api-source-via-redpanda.md)).

## Tested

2026-12-23, in local Docker: Airflow 3.3.2 (`airflow dags test`), Flink 1.20.5, PostgreSQL 16, MySQL 8.4, SQL Server 2022, with a local folder as the lake. Every database loaded and published, with a partitioned read on each; 10M PostgreSQL rows in 22 s from trigger to publish. A TaskManager killed during a load, a NULL partition column and an empty source all failed the run and left the table unchanged. **Not tested: the renames on ADLS Gen2.** Check the first run after the deploy by hand.

## Alternatives considered

- **Python database drivers and an Azure client in Airflow.** Every source and storage would be configured twice, and the source passwords and lake key would be needed in Airflow too.
- **Count the Parquet footers (DuckDB).** A second engine in ingestion.
- **Take the source count from Flink's source as well.** Rows that Flink never reads would be missing from both numbers.
- **Keep writing to the table path as a fallback.** Two write paths to maintain, one of them unsafe.
