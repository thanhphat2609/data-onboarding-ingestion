"""Command line of the runner: loads one run into staging, or publishes one that Airflow has verified (ADR-0020)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from ingestion_runner import flink_sql, jdbc_meta
from ingestion_runner.plan import Plan, build_plan
from ingestion_runner.publish import FlinkFiles, publish


def parse(argv: list[str] | None) -> argparse.Namespace:
    """Command line arguments of the runner."""
    parser = argparse.ArgumentParser(description="Copies the result of an ingestion job's query to Parquet.")
    parser.add_argument("--job", type=Path, required=True, help="IngestionJob file, for example pipelines/jobs/x.yaml")
    parser.add_argument("--connections-dir", type=Path, help="default: the connections folder next to the job's folder")
    parser.add_argument(
        "--templates-dir",
        type=Path,
        default=Path(os.environ.get("INGESTION_TEMPLATES_DIR", "/opt/ingestion/templates")),
    )
    parser.add_argument("--run-id", default=f"manual-{uuid.uuid4().hex[:12]}")
    parser.add_argument("--ingest-date", default=dt.datetime.now(dt.UTC).date().isoformat())
    parser.add_argument("--output-root", help="replaces the sink's storage root, e.g. file:///opt/ingestion/spike-out")
    parser.add_argument(
        "--publish-rows",
        type=int,
        metavar="ROWS",
        help="don't read the source: move the run's staged partition, verified to have ROWS rows, to the table path",
    )
    parser.add_argument("--no-wait", action="store_true", help="return once the job is submitted")
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> None:
    """Loads the run into staging or, with ``--publish-rows``, publishes it; prints ``RUNNER_RESULT``."""
    args = parse(argv)
    plan = build_plan(
        args.job,
        args.connections_dir or args.job.parent.parent / "connections",
        args.templates_dir,
        args.run_id,
        args.ingest_date,
        args.output_root,
    )
    summary = _load(plan, args.no_wait) if args.publish_rows is None else _publish(plan, args.publish_rows)
    print("RUNNER_RESULT " + json.dumps({"job": plan.job_name, "run_id": plan.run_id, **summary}))


def _load(plan: Plan, no_wait: bool) -> dict[str, Any]:
    """Counts the source, then runs the bounded job that copies it to staging."""
    from pyflink.table import EnvironmentSettings, TableEnvironment

    columns = jdbc_meta.describe(plan)
    bounds = jdbc_meta.bounds(plan, columns)
    expected = jdbc_meta.count(plan)

    env = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    config = env.get_config()
    if plan.parallelism:
        config.set("parallelism.default", str(plan.parallelism))
    config.set("pipeline.name", f"load {plan.job_name} {plan.run_id}")
    # Flink counts records between tasks only: with source and sink chained into one task it reports 0 (ADR-0020).
    config.set("pipeline.operator-chaining.enabled", "false")
    if expected is not None:
        # The only way back to Airflow: the REST call that starts the runner returns nothing but the job id.
        config.set("pipeline.global-job-parameters", f"expected_rows:{expected}")
    env.execute_sql(flink_sql.source_ddl(plan, columns, bounds))
    env.execute_sql(flink_sql.sink_ddl(plan, columns))

    started = time.monotonic()
    result = env.execute_sql(flink_sql.insert_sql(plan, columns))
    client = result.get_job_client()
    summary: dict[str, Any] = {
        "ingest_date": plan.ingest_date,
        # A py4j JobID, not a str: json.dumps fails on it, and after the job was already submitted.
        "flink_job_id": str(client.get_job_id()) if client else None,
        "columns": len(columns),
        "partitioned": bounds is not None,
        "expected_rows": expected,
        "staging": plan.staging_uri,
    }
    if not no_wait:
        result.wait()
        summary["seconds"] = round(time.monotonic() - started, 1)
    return summary


def _publish(plan: Plan, rows: int) -> dict[str, Any]:
    """Moves the staged partition to the table path, then submits a one-row job."""
    from pyflink.table import EnvironmentSettings, TableEnvironment

    published = publish(plan, FlinkFiles(plan.table_uri), rows)
    # Flink's REST API answers with an error when the program it started submitted no job.
    env = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    env.get_config().set("pipeline.name", f"publish {plan.job_name} {plan.run_id}")
    env.get_config().set("parallelism.default", "1")
    env.execute_sql("CREATE TABLE published (`rows` BIGINT) WITH ('connector' = 'blackhole')")
    env.execute_sql(f"INSERT INTO published SELECT CAST({rows} AS BIGINT)")
    return {"published": published, "rows": rows}
