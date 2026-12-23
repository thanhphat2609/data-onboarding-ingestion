"""Only queries that the runner can read may be saved."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ingestion.api import create_app
from ingestion.settings import Settings
from ingestion.sql import PLAIN_SELECT, check_sql

REPO_ROOT = Path(__file__).resolve().parents[3]
CONNECTION = {
    "kind": "Connection",
    "name": "shop-mysql-connection",
    "template": "mysql@1",
    "owner": "de-team",
    "params": {"host": "h", "database": "shop", "username": "u", "password": "env://SHOP_MYSQL_RO_PASSWORD"},
}


def job(query: str) -> dict[str, Any]:
    return {
        "kind": "IngestionJob",
        "name": "shop-orders-daily",
        "owner": "de-team",
        "connection": "shop-mysql-connection",
        "source": {"query": query},
        "sink": {"template": "adls_parquet@1", "params": {"storage_account": "acct", "path": "shop/orders"}},
    }


def test_the_pattern_is_the_one_of_the_runner() -> None:
    source = (REPO_ROOT / "code/runner/ingestion_runner/flink_sql.py").read_text(encoding="utf-8")
    wanted = {"_IDENT", "_PLAIN_SELECT"}
    nodes = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in wanted
    ]
    scope: dict[str, Any] = {"re": __import__("re")}
    exec(compile(ast.Module(nodes, []), "flink_sql.py", "exec"), scope)  # noqa: S102
    assert scope["_PLAIN_SELECT"] == PLAIN_SELECT


@pytest.mark.parametrize(
    ("query", "dialect"),
    [
        ("SELECT a, b FROM orders;\n", "mysql"),
        ("SELECT `a` FROM `shop`.`orders`", "mysql"),
        ("SELECT [a] FROM dbo.[orders]", "tsql"),
        ('SELECT "a" FROM "sales"."orders"', "postgres"),
    ],
)
def test_a_plain_select_is_valid(query: str, dialect: str) -> None:
    assert check_sql(query, dialect).issues == []


@pytest.mark.parametrize(
    "query",
    [
        "SELECT a FROM t WHERE a > 1",
        "SELECT t.a FROM t JOIN u ON t.id = u.id",
        "SELECT a AS b FROM t",
        "SELECT a FROM t ORDER BY a",
        "SELECT a FROM t -- comment",
        "WITH x AS (SELECT a FROM t) SELECT a FROM x",
    ],
)
def test_a_query_that_would_fail_in_the_runner_is_an_error(query: str) -> None:
    result = check_sql(query, "mysql")
    assert ["The runner reads only" in issue.message for issue in result.issues] == [True]
    assert not result.ok


def test_a_job_with_such_a_query_is_not_saved(tmp_path: Path) -> None:
    settings = replace(
        Settings.from_env(),
        pipelines_dir=tmp_path / "pipelines",
        templates_dir=REPO_ROOT / "code" / "templates",
        save_mode="disk",
        reference_pipelines_dir=None,
    )
    api = TestClient(create_app(settings))
    assert api.post("/api/connections", json=CONNECTION).status_code == 201
    refused = api.post("/api/jobs", json=job("SELECT a FROM t WHERE a > 1"))
    assert refused.status_code == 422
    assert refused.json()["errors"][0].startswith("source/query: The runner reads only")
    assert not list((tmp_path / "pipelines" / "jobs").glob("*.yaml"))
    assert api.post("/api/jobs", json=job("SELECT a FROM t")).status_code == 201
