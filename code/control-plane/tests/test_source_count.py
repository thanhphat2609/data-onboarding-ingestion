"""Expected rows of a run (ADR-0020): the template's COUNT around the job's query, with the caller's timeout."""

from __future__ import annotations

from typing import Any

import psycopg
import pymssql
import pymysql
import pytest

from ingestion.settings import REPO_ROOT
from ingestion.sources import SourceError, client_for
from ingestion.sources.base import count_statement
from ingestion.sources.mysql import MySqlClient
from ingestion.sources.postgres import PostgresClient
from ingestion.sources.sqlserver import SqlServerClient
from ingestion.templates import TemplateRegistry

TEMPLATES = TemplateRegistry(REPO_ROOT / "code" / "templates")
PARAMS = {"host": "db", "database": "sales", "username": "ro", "password": "env://COUNT_TEST_PASSWORD"}
SOURCES = [
    ("postgresql@1", PostgresClient, psycopg.OperationalError("canceling statement due to statement timeout")),
    ("mysql@1", MySqlClient, pymysql.OperationalError(3024, "maximum statement execution time exceeded")),
    ("sqlserver@1", SqlServerClient, pymssql.OperationalError(20003, b"Adaptive Server connection timed out")),
]


class FakeConnection:
    """One connection and cursor in one: records what is run, answers 42 or raises on the COUNT."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.options: dict[str, Any] = {}
        self.closed = False

    def __call__(self, **options: Any) -> FakeConnection:
        self.options = options
        return self

    def cursor(self) -> FakeConnection:
        return self

    def execute(self, statement: str) -> None:
        self.statements.append(statement)
        if self.error and "COUNT" in statement:
            raise self.error

    def fetchone(self) -> tuple[int]:
        return (42,)

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COUNT_TEST_PASSWORD", "x")


@pytest.mark.parametrize(("ref", "client", "_error"), SOURCES)
def test_count_wraps_the_query_and_uses_the_callers_timeout(ref: str, client: Any, _error: Exception) -> None:
    connection = FakeConnection()
    rows = client(PARAMS, TEMPLATES.source(ref), connect=connection).count("SELECT id FROM orders", 600)

    assert rows == 42
    assert connection.statements[-1].startswith("SELECT COUNT")
    assert "FROM (SELECT id FROM orders) AS q" in connection.statements[-1]
    assert "600" in f"{connection.options} {connection.statements}"
    assert connection.closed


@pytest.mark.parametrize(("ref", "client", "error"), SOURCES)
def test_a_count_that_fails_is_a_source_error(ref: str, client: Any, error: Exception) -> None:
    connection = FakeConnection(error)
    with pytest.raises(SourceError):
        client(PARAMS, TEMPLATES.source(ref), connect=connection).count("SELECT id FROM orders", 1)
    assert connection.closed


def test_ctes_go_in_front_and_order_by_is_dropped() -> None:
    statement = count_statement(TEMPLATES.source("sqlserver@1"), "WITH x AS (SELECT 1 AS a) SELECT a FROM x ORDER BY a")
    assert statement == "WITH x AS (SELECT 1 AS a) SELECT COUNT_BIG(*) FROM (SELECT a FROM x) AS q"


def test_a_source_without_a_client_says_so() -> None:
    with pytest.raises(SourceError, match="not available"):
        client_for({"params": {}}, TEMPLATES.source("rest_api@1"))
