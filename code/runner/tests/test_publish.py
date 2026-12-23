"""Publishing on a local folder: the old partition survives every failure, and every step can be repeated."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from ingestion_runner.plan import Plan
from ingestion_runner.publish import PublishError, publish

DATE = "ingest_date=2026-11-02"


class LocalFiles:
    """Plain folders; ``fail_on`` breaks the n-th rename, ``crash`` as a killed process would (no handler runs)."""

    def __init__(self, fail_on: int = 0, crash: bool = False) -> None:
        self.fail_on, self.crash, self.renames = fail_on, crash, 0

    def exists(self, path: str) -> bool:
        return Path(path).exists()

    def read(self, path: str) -> str:
        return Path(path).read_text()

    def write(self, path: str, text: str) -> None:
        Path(path).write_text(text)

    def mkdirs(self, path: str) -> None:
        Path(path).mkdir(parents=True, exist_ok=True)

    def rename(self, source: str, target: str) -> None:
        self.renames += 1
        if self.renames == self.fail_on:
            raise KeyboardInterrupt if self.crash else OSError("storage said no")
        assert not Path(target).exists()  # abfss:// would move the folder inside it
        os.rename(source, target)

    def delete(self, path: str) -> None:
        shutil.rmtree(path)

    def children(self, path: str) -> list[tuple[str, float]]:
        return [(str(child), child.stat().st_mtime) for child in Path(path).iterdir()]


@pytest.fixture
def plan(tmp_path: Path) -> Plan:
    staging, table = tmp_path / "_staging" / "orders" / "run-2", tmp_path / "parquet" / "orders"
    (staging / DATE).mkdir(parents=True)
    (staging / DATE / "part-new").write_text("new")
    (table / DATE).mkdir(parents=True)
    (table / DATE / "part-old").write_text("old")
    return Plan(
        job_name="orders",
        run_id="run-2",
        ingest_date="2026-11-02",
        ingested_at="",
        dialect="mysql",
        driver="",
        jdbc_url="",
        username="",
        password="",
        query="",
        count_sql=None,
        fetch_size=1,
        partition_column=None,
        partition_num=1,
        parallelism=None,
        compression="",
        staging_uri=str(staging),
        table_uri=str(table),
    )


def names(plan: Plan) -> list[str]:
    return sorted(path.name for path in (Path(plan.table_uri) / DATE).iterdir())


def test_the_partition_is_replaced_and_staging_removed(plan: Plan) -> None:
    final = publish(plan, LocalFiles(), 7)
    assert names(plan) == ["_SUCCESS", "_manifest.json", "part-new"]
    assert json.loads((Path(final) / "_manifest.json").read_text())["rows"] == 7
    assert not Path(plan.staging_uri).exists()
    assert [path.name for path in Path(plan.table_uri).iterdir()] == [DATE]


def test_the_first_load_of_a_table(plan: Plan) -> None:
    shutil.rmtree(plan.table_uri)
    publish(plan, LocalFiles(), 7)
    assert "part-new" in names(plan)


def test_publishing_twice_changes_nothing(plan: Plan) -> None:
    publish(plan, LocalFiles(), 7)
    publish(plan, LocalFiles(), 7)
    assert "part-new" in names(plan)


def test_a_refused_rename_puts_the_old_data_back(plan: Plan) -> None:
    with pytest.raises(PublishError, match="previous data is back"):
        publish(plan, LocalFiles(fail_on=2), 7)
    assert names(plan) == ["part-old"]
    publish(plan, LocalFiles(), 7)
    assert "part-new" in names(plan)


def test_a_move_whose_answer_got_lost_counts_as_published(plan: Plan) -> None:
    class LostAnswer(LocalFiles):
        def rename(self, source: str, target: str) -> None:
            super().rename(source, target)
            if self.renames == 2:
                raise OSError("connection reset")

    publish(plan, LostAnswer(), 7)
    assert "part-new" in names(plan) and "part-old" not in names(plan)


@pytest.mark.parametrize("step", [1, 2])
def test_after_a_crash_a_retry_finishes_the_move(plan: Plan, step: int) -> None:
    with pytest.raises(KeyboardInterrupt):
        publish(plan, LocalFiles(fail_on=step, crash=True), 7)
    publish(plan, LocalFiles(), 7)
    assert "part-new" in names(plan) and "part-old" not in names(plan)


def test_a_run_without_staged_data_leaves_the_table_alone(plan: Plan) -> None:
    shutil.rmtree(plan.staging_uri)
    with pytest.raises(PublishError, match="nothing to publish"):
        publish(plan, LocalFiles(), 7)
    assert names(plan) == ["part-old"]


def test_old_failed_runs_are_removed_unless_they_hold_the_only_copy(plan: Plan) -> None:
    runs = Path(plan.staging_uri).parent
    long_ago = time.time() - 30 * 86400
    for name in ("old", "old-with-copy", "recent"):
        (runs / name).mkdir()
    (runs / "old-with-copy" / "_previous").mkdir()
    for name in ("old", "old-with-copy"):
        os.utime(runs / name, (long_ago, long_ago))
    publish(plan, LocalFiles(), 7)
    assert sorted(path.name for path in runs.iterdir()) == ["old-with-copy", "recent"]
