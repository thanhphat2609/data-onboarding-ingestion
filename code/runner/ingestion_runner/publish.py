"""Moves a verified run from staging to the table path (ADR-0020).

Runs on the JobManager with Flink's own file system classes (py4j), so the lake credentials stay in the Flink
configuration and Airflow needs no storage client. Every step can be repeated: running it again after a crash finishes
the move, and running it again after success changes nothing.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

from ingestion_runner.plan import Plan

MANIFEST = "_manifest.json"
PREVIOUS = "_previous"
KEEP_STAGING_DAYS = 7


class PublishError(Exception):
    """The run could not be published; the message says what is in the table now."""


class Files(Protocol):
    """What publishing needs from a file system. Paths are full URIs."""

    def exists(self, path: str) -> bool: ...
    def read(self, path: str) -> str: ...
    def write(self, path: str, text: str) -> None: ...
    def mkdirs(self, path: str) -> None: ...
    def rename(self, source: str, target: str) -> None: ...
    def delete(self, path: str) -> None: ...
    def children(self, path: str) -> list[tuple[str, float]]:
        """(URI, modification time in epoch seconds) of everything directly in the folder."""
        ...


class FlinkFiles:
    """``Files`` over ``org.apache.flink.core.fs.FileSystem`` (abfss:// through the Flink plugin, file://)."""

    def __init__(self, uri: str) -> None:
        """The file system of ``uri``."""
        from pyflink.java_gateway import get_gateway

        self._jvm: Any = get_gateway().jvm
        self._fs: Any = self._path(uri).getFileSystem()

    def _path(self, uri: str) -> Any:
        return self._jvm.org.apache.flink.core.fs.Path(uri)

    def exists(self, path: str) -> bool:
        return bool(self._fs.exists(self._path(path)))

    def read(self, path: str) -> str:
        stream = self._fs.open(self._path(path))
        try:
            return bytes(stream.readAllBytes()).decode()
        finally:
            stream.close()

    def write(self, path: str, text: str) -> None:
        overwrite = self._jvm.org.apache.flink.core.fs.FileSystem.WriteMode.OVERWRITE
        stream = self._fs.create(self._path(path), overwrite)
        try:
            stream.write(text.encode())
        finally:
            stream.close()

    def mkdirs(self, path: str) -> None:
        self._fs.mkdirs(self._path(path))

    def rename(self, source: str, target: str) -> None:
        if not self._fs.rename(self._path(source), self._path(target)):
            raise OSError(f"renaming {source} to {target} was refused")

    def delete(self, path: str) -> None:
        self._fs.delete(self._path(path), True)

    def children(self, path: str) -> list[tuple[str, float]]:
        found = self._fs.listStatus(self._path(path)) or []
        return [(str(status.getPath().toString()), status.getModificationTime() / 1000) for status in found]


def publish(plan: Plan, files: Files, rows: int) -> str:
    """Replaces the table's ``ingest_date`` partition with the staged one; returns the partition's URI.

    The old partition waits in the run's staging folder, never next to the table (dbt reads ``<table>/*/part-*``), and
    goes back if the new one can't be moved in. Between the two renames readers see no partition for that date.
    """
    partition = f"ingest_date={plan.ingest_date}"
    staged, final = f"{plan.staging_uri}/{partition}", f"{plan.table_uri}/{partition}"
    previous = f"{plan.staging_uri}/{PREVIOUS}"

    if files.exists(staged):
        manifest = {"job": plan.job_name, "run_id": plan.run_id, "ingest_date": plan.ingest_date, "rows": rows}
        # Written before the move, so the data and its markers appear together.
        files.write(f"{staged}/{MANIFEST}", json.dumps(manifest))
        files.write(f"{staged}/_SUCCESS", "")
        files.mkdirs(plan.table_uri)
        if files.exists(final):
            if files.exists(previous):
                raise PublishError(f"{final} and {previous} both exist: another run published during this one")
            files.rename(final, previous)
        try:
            files.rename(staged, final)
        except Exception as error:
            # A lost answer looks like a failure: the storage may have done the move all the same.
            if not _published(files, final, plan.run_id):
                if not files.exists(previous):
                    raise PublishError(f"{final} was not published: {error}") from error
                files.rename(previous, final)
                raise PublishError(f"{final} was not published, the previous data is back: {error}") from error
    elif not _published(files, final, plan.run_id):
        raise PublishError(f"nothing to publish: {staged} does not exist")
    _clean_up(plan, files)
    return final


def _published(files: Files, final: str, run_id: str) -> bool:
    """True when the partition in the table is already the one of this run."""
    manifest = f"{final}/{MANIFEST}"
    return files.exists(manifest) and bool(json.loads(files.read(manifest))["run_id"] == run_id)


def _clean_up(plan: Plan, files: Files) -> None:
    """Deletes this run's staging folder and the job's failed runs older than a week; never fails the run.

    A folder that still holds a previous partition is kept: its publish crashed, and that may be the only copy.
    """
    try:
        files.delete(plan.staging_uri)
        oldest = time.time() - KEEP_STAGING_DAYS * 86400
        for uri, modified in files.children(plan.staging_uri.rsplit("/", 1)[0]):
            if modified < oldest and not files.exists(f"{uri.rstrip('/')}/{PREVIOUS}"):
                files.delete(uri)
    except Exception as error:
        print(f"Staging clean-up failed, the run is published: {error}")
