# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the Cloud Storage source, on a fake Client."""

import datetime
import types

import pytest
from google.api_core import exceptions
from google.auth import credentials as auth

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import storage
from tests.conformance import sources
from tests.sources import fakes

CREDENTIALS = object()
OLD = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
BLOBS = (
    storage.Blob("raw/dt=2026-12-01/region=eu/a.csv", 10, OLD),
    storage.Blob("raw/dt=2026-12-02/b.parquet", 20, OLD),
    storage.Blob("raw/README", 5),
    storage.Blob("raw/dt=2026-12-03/", 0),
    storage.Blob("secret/keys.csv", 1),
)


class Fake:
    """A Cloud Storage Client that answers from canned files.

    Attributes:
        blobs: The files in every bucket.
        content: The bytes of every file.
        failure: An exception every call raises, if any.
        calls: Every call, as a tuple of its name and arguments.
    """

    def __init__(
        self,
        blobs: tuple[storage.Blob, ...] = BLOBS,
        failure: Exception | None = None,
    ) -> None:
        """Prepares the fake.

        Args:
            blobs: The files in every bucket.
            failure: An exception every call raises, if any.
        """
        self.blobs = blobs
        self.content = b"id,amount\n1,10\n2,20\n3,30\n"
        self.failure = failure
        self.calls: list[tuple[object, ...]] = []

    def check(self, *call: object) -> None:
        """Records a call and raises the configured failure.

        Args:
            *call: The call's name and arguments.

        Raises:
            Exception: The configured failure.
        """
        self.calls.append(call)
        if self.failure:
            raise self.failure

    def scan(self, bucket: str, prefix: str, count: int) -> list[storage.Blob]:
        """Lists canned files under a prefix.

        Args:
            bucket: The bucket.
            prefix: The prefix.
            count: The maximum number of files.

        Returns:
            Matching files, ignoring count, so caps are tested.
        """
        self.check("scan", bucket, prefix, count)
        return [blob for blob in self.blobs if blob.name.startswith(prefix)]

    def read(self, bucket: str, name: str, size: int) -> bytes:
        """Returns the canned bytes, ignoring size.

        Args:
            bucket: The bucket.
            name: The file name.
            size: The maximum number of bytes.

        Returns:
            Every canned byte, so the cap is tested.
        """
        self.check("read", bucket, name, size)
        return self.content

    def permits(self, bucket: str, permission: str) -> bool:
        """Grants every permission.

        Args:
            bucket: The bucket.
            permission: The permission.

        Returns:
            True.
        """
        self.check("permits", bucket, permission)
        return True


def source(fake: Fake, caller: Fake | None = None) -> storage.Storage:
    """Builds a source bound to gs://acme/raw on fakes.

    Args:
        fake: The client for surveys and profiles.
        caller: The caller's client; the survey client when None.

    Returns:
        The source.
    """

    def connect(credentials: object) -> storage.Client:
        """Checks the credentials and returns the caller's client.

        Args:
            credentials: The caller's credentials.

        Returns:
            The caller's client.
        """
        assert credentials is CREDENTIALS
        return caller or fake

    return storage.Storage("lake", fake, ["gs://acme/raw"], connect)


def test_conformance() -> None:
    """The Storage source honours the Source contract."""
    writes = [
        "write gs://acme/raw/a.csv",
        "delete gs://acme/raw/a.csv",
        "SELECT 1",
        "read gs://acme/secret/keys.csv",
    ]
    sources.verify(source(Fake()), CREDENTIALS, writes)


def test_prefixes() -> None:
    """Prefixes must be gs:// URIs and are normalised with a slash."""
    with pytest.raises(errors.Invalid):
        storage.Storage("lake", Fake(), ["s3://acme/raw"])
    with pytest.raises(errors.Invalid):
        storage.Storage("lake", Fake(), ["gs:///raw"])
    assert source(Fake()).prefixes == ("gs://acme/raw/",)


def test_survey() -> None:
    """Survey reports partition keys and file kinds under prefixes."""
    fake = Fake()
    assets = source(fake).survey()
    assert len(assets) == 1
    asset = assets[0]
    assert asset.name == "gs://acme/raw/"
    assert asset.kind == "prefix"
    assert asset.columns == (
        values.Column(name="dt", kind="PARTITION"),
        values.Column(name="region", kind="PARTITION"),
        values.Column(name="csv", kind="FILE"),
        values.Column(name="none", kind="FILE"),
        values.Column(name="parquet", kind="FILE"),
    )
    assert fake.calls[0] == ("scan", "acme", "raw/", storage.SAMPLE)


def test_fingerprint() -> None:
    """A new file kind changes the structure hash."""
    subject = source(Fake())
    first = subject.fingerprint(subject.survey()[0])
    grown = source(Fake(BLOBS + (storage.Blob("raw/c.json"),)))
    second = grown.fingerprint(grown.survey()[0])
    assert first.structure != second.structure
    assert first.identity == second.identity


def test_binding() -> None:
    """Statements must name a URI inside a bound prefix."""
    subject = source(Fake())
    outside = [
        "read gs://acme/secret/keys.csv",
        "list gs://acme/rawish/",
        "list gs://other/raw/",
        "read s3://acme/raw/a.csv",
        "read",
        "list gs://acme/raw/ extra",
        "copy gs://acme/raw/a.csv",
    ]
    for statement in outside:
        with pytest.raises(errors.Breach):
            subject.query(statement, CREDENTIALS, values.Limits())
    listed = subject.query("list gs://acme/raw", CREDENTIALS, values.Limits())
    assert listed.rows


def test_list() -> None:
    """A listing gives URIs, sizes and times, capped at limits.rows."""
    caller = Fake()
    subject = source(Fake(), caller)
    receipt = subject.query(
        "list gs://acme/raw/dt=2026-12-01/",
        CREDENTIALS,
        values.Limits(rows=2),
    )
    assert caller.calls == [("scan", "acme", "raw/dt=2026-12-01/", 2)]
    assert receipt.columns == ("uri", "size", "updated")
    assert receipt.rows == (
        (
            "gs://acme/raw/dt=2026-12-01/region=eu/a.csv",
            10,
            OLD.isoformat(),
        ),
    )
    every = subject.query(
        "list gs://acme/raw/", CREDENTIALS, values.Limits(rows=2)
    )
    assert len(every.rows) == 2
    assert subject.query(
        "list gs://acme/raw/README", CREDENTIALS, values.Limits()
    ).rows == (
        ("gs://acme/raw/README", 5, None),
    )


def test_read() -> None:
    """A read is capped at limits.size bytes and limits.rows lines."""
    caller = Fake()
    subject = source(Fake(), caller)
    receipt = subject.query(
        "read gs://acme/raw/a.csv", CREDENTIALS, values.Limits(size=14)
    )
    assert caller.calls == [("read", "acme", "raw/a.csv", 14)]
    assert receipt.bytes == 14
    assert receipt.columns == ("line",)
    assert receipt.rows == (("id,amount",), ("1,10",))
    capped = subject.query(
        "read gs://acme/raw/a.csv", CREDENTIALS, values.Limits(rows=1)
    )
    assert capped.rows == (("id,amount",),)


def test_denial() -> None:
    """Permission errors are denials; a missing file is drift."""
    cases: list[tuple[Exception, type[errors.Error]]] = [
        (fakes.create(exceptions.Forbidden, "no"), errors.Denial),
        (fakes.create(exceptions.Unauthorized, "no"), errors.Denial),
        (fakes.create(exceptions.NotFound, "gone"), errors.Drift),
    ]
    for failure, expected in cases:
        subject = source(Fake(), Fake(failure=failure))
        for statement in ("read gs://acme/raw/a", "list gs://acme/raw/"):
            with pytest.raises(expected):
                subject.query(statement, CREDENTIALS, values.Limits())


def test_authorize() -> None:
    """Authorize tests objects.get on the bucket as the caller."""
    caller = Fake()
    subject = source(Fake(), caller)
    asset = subject.survey()[0]
    assert subject.authorize(asset, CREDENTIALS)
    assert caller.calls == [("permits", "acme", "storage.objects.get")]
    for failure in (
        fakes.create(exceptions.Forbidden, "no"),
        fakes.create(exceptions.NotFound, "x"),
    ):
        denied = source(Fake(), Fake(failure=failure))
        assert not denied.authorize(asset, CREDENTIALS)


def test_profile() -> None:
    """Freshness breaks when the newest file is too old."""
    now = datetime.datetime.now(datetime.timezone.utc)
    claim = values.Claim(kind="freshness", column="updated")
    asset = values.Asset(source="lake", name="gs://acme/raw/", kind="prefix")
    old = source(Fake()).profile(asset, [claim])
    assert old.modified == OLD
    assert old.rows is None
    assert old.broken == (claim,)
    fresh = BLOBS + (storage.Blob("raw/new.csv", 1, now),)
    held = source(Fake(fresh)).profile(asset, [claim])
    assert held.modified == now
    assert not held.broken
    with pytest.raises(errors.Invalid):
        source(Fake()).profile(asset, [values.Claim("unique", "dt")])


def test_cloud() -> None:
    """Cloud lists, reads with a byte range and tests permissions."""
    download = fakes.Recorder(b"abc")
    granted = fakes.Recorder(["storage.objects.get"])
    blob = types.SimpleNamespace(download_as_bytes=download.call)
    bucket = types.SimpleNamespace(
        blob=fakes.Recorder(blob).call, test_iam_permissions=granted.call
    )
    found = types.SimpleNamespace(name="raw/a.csv", size=3, updated=OLD)
    listed = fakes.Recorder([found])
    adapter = storage.Cloud(
        types.SimpleNamespace(
            list_blobs=listed.call, bucket=fakes.Recorder(bucket).call
        )
    )
    assert adapter.scan("acme", "raw/", 9) == [
        storage.Blob("raw/a.csv", 3, OLD)
    ]
    assert listed.calls[0] == (
        ("acme",),
        {"prefix": "raw/", "max_results": 9},
    )
    assert adapter.read("acme", "raw/a.csv", 100) == b"abc"
    assert download.calls[0][1] == {"start": 0, "end": 99}
    assert adapter.permits("acme", "storage.objects.get")
    assert not adapter.permits("acme", "storage.objects.delete")
    assert granted.calls[0][0] == (["storage.objects.get"],)


def test_reach() -> None:
    """The default connect wraps a real client without a login."""
    adapter = storage.reach(fakes.create(auth.AnonymousCredentials))
    assert isinstance(adapter, storage.Cloud)
    assert adapter.client is not None
