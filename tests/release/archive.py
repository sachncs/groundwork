# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: an evaluation run's output is copied to Cloud Storage."""

import pathlib
import tempfile
import types
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.release import archive

RUN = "20261201T000000Z"
PREFIX = "gs://acme-runs/groundwork"


def folder(
    home: pathlib.Path, names: tuple[str, ...] = archive.FILES
) -> pathlib.Path:
    """Writes a run folder holding some of a run's files.

    Args:
        home: Where the run folder goes.
        names: The files to write.

    Returns:
        The run folder.
    """
    run = home / RUN
    run.mkdir()
    for name in names:
        (run / name).write_text(name, encoding="utf-8")
    return run


def test_store() -> None:
    """The report and evidence go under the run's own name."""
    sent: list[tuple[str, str]] = []
    keeper = archive.Archive(
        lambda file, uri: sent.append((file.read_text(), uri))
    )
    with tempfile.TemporaryDirectory() as scratch:
        run = folder(pathlib.Path(scratch))
        stored = keeper.store(run, PREFIX + "/")
    assert stored == tuple(f"{PREFIX}/{RUN}/{name}" for name in archive.FILES)
    assert sent == list(zip(archive.FILES, stored))


def test_missing() -> None:
    """A run without its evidence uploads nothing."""
    sent: list[str] = []
    keeper = archive.Archive(lambda file, uri: sent.append(uri))
    with tempfile.TemporaryDirectory() as scratch:
        run = folder(pathlib.Path(scratch), ("report.md", "report.json"))
        with pytest.raises(errors.Invalid, match="evidence.json"):
            keeper.store(run, PREFIX)
    assert not sent


@pytest.mark.parametrize(
    "prefix", ["s3://acme/runs", "gs://", "gs://A/runs", "/tmp/runs"]
)
def test_prefix(prefix: str) -> None:
    """Only a gs:// prefix with a valid bucket is accepted.

    Args:
        prefix: The refused prefix.
    """
    keeper = archive.Archive(lambda file, uri: None)
    with tempfile.TemporaryDirectory() as scratch:
        run = folder(pathlib.Path(scratch))
        with pytest.raises(errors.Invalid):
            keeper.store(run, prefix)


def library(uploads: list[tuple[str, str, str]]) -> Any:
    """Builds a stand-in for google.cloud.storage.

    Args:
        uploads: Where each upload is recorded, as (bucket, object,
            file).

    Returns:
        A module whose Client writes nothing and records uploads.
    """

    def client() -> Any:
        """Makes a client, as the library does, from the default login.

        Returns:
            A client whose objects record their uploads.
        """

        def bucket(name: str) -> Any:
            """Opens a bucket.

            Args:
                name: The bucket name.

            Returns:
                A bucket whose objects record their uploads.
            """

            def blob(path: str) -> Any:
                """Opens an object.

                Args:
                    path: The object name.

                Returns:
                    An object that records its upload.
                """

                def upload(file: str) -> None:
                    """Records an upload.

                    Args:
                        file: The local file name.
                    """
                    uploads.append((name, path, file))

                return types.SimpleNamespace(upload_from_filename=upload)

            return types.SimpleNamespace(blob=blob)

        return types.SimpleNamespace(bucket=bucket)

    return types.SimpleNamespace(Client=client)


def test_cloud() -> None:
    """The default upload imports the library late, then writes."""
    uploads: list[tuple[str, str, str]] = []
    loaded: list[str] = []

    def loader(name: str) -> Any:
        """Returns the stand-in library.

        Args:
            name: The module asked for.

        Returns:
            The stand-in.
        """
        loaded.append(name)
        return library(uploads)

    upload = archive.Cloud(loader)
    assert not loaded
    with tempfile.TemporaryDirectory() as scratch:
        run = folder(pathlib.Path(scratch))
        archive.Archive(upload).store(run, PREFIX)
        assert uploads == [
            ("acme-runs", f"groundwork/{RUN}/{name}", str(run / name))
            for name in archive.FILES
        ]
    assert loaded == ["google.cloud.storage"] * 3


def test_default() -> None:
    """Without an upload, the archive uses Cloud Storage."""
    assert isinstance(archive.Archive().upload, archive.Cloud)
