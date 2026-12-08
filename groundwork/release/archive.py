# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Archive: keeping an evaluation run's output after its container ends.

An evaluate job writes runs/<timestamp>/ inside its container, which
is lost when the task ends, yet the gate reads evidence.json from it
before a deploy. The Archive copies the three files a run leaves,
report.md, report.json and evidence.json, to a gs:// prefix, under
the run folder's own name, so runs never overwrite each other.

The upload is injected. The default, Cloud, imports
google-cloud-storage only when it uploads, and its client takes the
application default credentials: on Cloud Run, the job's own
service account.

For example:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.release import archive
    >>> sent = []
    >>> keeper = archive.Archive(lambda file, uri: sent.append(uri))
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     run = pathlib.Path(folder) / "20261201T000000Z"
    ...     run.mkdir()
    ...     for name in archive.FILES:
    ...         _ = (run / name).write_text("{}")
    ...     stored = keeper.store(run, "gs://acme-runs/groundwork")
    >>> stored[0]
    'gs://acme-runs/groundwork/20261201T000000Z/report.md'
"""

import importlib
import pathlib
import re
from collections.abc import Callable
from typing import Any

from groundwork.core import errors

FILES = ("report.md", "report.json", "evidence.json")
SCHEME = "gs://"
BUCKET = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")

Upload = Callable[[pathlib.Path, str], None]


def split(uri: str) -> tuple[str, str]:
    """Splits a gs:// URI into its bucket and object name.

    Args:
        uri: A URI such as "gs://bucket/runs/report.md".

    Returns:
        The bucket and the object name, which may be empty.

    Raises:
        groundwork.core.errors.Invalid: The URI is not gs:// or its
            bucket name is malformed.
    """
    if not uri.startswith(SCHEME):
        raise errors.Invalid(f"{uri!r} is not a gs:// URI")
    bucket, _, name = uri.removeprefix(SCHEME).partition("/")
    if not BUCKET.match(bucket):
        raise errors.Invalid(f"{uri!r} names no valid bucket")
    return bucket, name


class Cloud:
    """The upload that writes one file to Cloud Storage.

    Attributes:
        loader: Imports a module by its dotted name; tests pass a
            fake that returns a stand-in library.
    """

    def __init__(
        self, loader: Callable[[str], Any] = importlib.import_module
    ) -> None:
        """Creates the upload; the library is not imported yet.

        Args:
            loader: Imports a module by its dotted name.
        """
        self.loader = loader

    def __call__(self, file: pathlib.Path, uri: str) -> None:
        """Uploads one file to one object.

        The client takes the application default credentials, which
        on Cloud Run are the job's service account.

        Args:
            file: The local file.
            uri: The gs:// URI of the object written.

        Raises:
            groundwork.core.errors.Invalid: The URI is malformed.
        """
        bucket, name = split(uri)
        storage = self.loader("google.cloud.storage")
        client = storage.Client()
        client.bucket(bucket).blob(name).upload_from_filename(str(file))


class Archive:
    """Copies an evaluation run's report and evidence to Cloud Storage.

    Attributes:
        upload: Writes one local file to one gs:// URI.
    """

    def __init__(self, upload: Upload | None = None) -> None:
        """Creates the archive.

        Args:
            upload: Writes one local file to one gs:// URI; Cloud
                when not given.
        """
        self.upload: Upload = upload if upload is not None else Cloud()

    def store(self, run: pathlib.Path, prefix: str) -> tuple[str, ...]:
        """Uploads a run's report.md, report.json and evidence.json.

        Every file is checked before any is sent, so a run missing
        one uploads nothing.

        Args:
            run: The run folder, such as runs/20261201T000000Z.
            prefix: The gs:// prefix the run folder goes under.

        Returns:
            The URIs written, in the order of FILES.

        Raises:
            groundwork.core.errors.Invalid: The prefix is not a gs://
                URI with a valid bucket, or a file is missing.
        """
        split(prefix)
        missing = [name for name in FILES if not (run / name).is_file()]
        if missing:
            raise errors.Invalid(f"{run} lacks " + ", ".join(missing))
        home = prefix.rstrip("/")
        stored = []
        for name in FILES:
            uri = f"{home}/{run.name}/{name}"
            self.upload(run / name, uri)
            stored.append(uri)
        return tuple(stored)
