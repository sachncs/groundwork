# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Storage: structured files under bound Cloud Storage prefixes.

The Storage source binds some gs:// prefixes. A survey reports each
prefix with its partition keys (k=v path segments) and the kinds of
file it holds. A query is one of two statements, "list gs://..." or
"read gs://...", and must stay inside a bound prefix; a read returns
at most limits.size bytes.

Platform access goes through a Client. The default, reach, wraps the
google-cloud-storage client in Cloud; tests pass a fake Client.

Typical use:

    >>> from groundwork.sources import storage
    >>> storage.split("gs://acme/raw/dt=2026-12-01/a.csv")
    ('acme', 'raw/dt=2026-12-01/a.csv')
"""

import dataclasses
import datetime
import importlib
import pathlib
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.sources import freshness

PERMISSION = "storage.objects.get"
SAMPLE = 1000
SCHEME = "gs://"
LISTED = ("uri", "size", "updated")

# The Client protocol states its contract in docstrings, so its stubs
# document returns that their bodies cannot show.
# pylint: disable=redundant-returns-doc


@dataclasses.dataclass(frozen=True, slots=True)
class Blob:
    """One stored file, as a listing reports it.

    Attributes:
        name: The file's name within its bucket.
        size: Its size in bytes.
        updated: When it was last written, if known.
    """

    name: str
    size: int = 0
    updated: datetime.datetime | None = None


class Client(Protocol):
    """The Cloud Storage calls a Storage source makes.

    Cloud adapts the google-cloud-storage client to this protocol, so
    a fake can stand in for it in tests.
    """

    def scan(self, bucket: str, prefix: str, count: int) -> Sequence[Blob]:
        """Lists the files under a prefix, in name order.

        Args:
            bucket: The bucket name.
            prefix: The name prefix, possibly empty.
            count: The maximum number of files.

        Returns:
            The files.
        """
        ...

    def read(self, bucket: str, name: str, size: int) -> bytes:
        """Reads the start of a file.

        Args:
            bucket: The bucket name.
            name: The file's name within the bucket.
            size: The maximum number of bytes to read.

        Returns:
            At most size bytes from the start of the file.
        """
        ...

    def permits(self, bucket: str, permission: str) -> bool:
        """Tests whether the client's principal holds a permission.

        Args:
            bucket: The bucket name.
            permission: The IAM permission, such as PERMISSION.

        Returns:
            True when the permission is granted on the bucket.
        """
        ...


class Cloud:
    """Adapts a google-cloud-storage client to the Client protocol.

    Attributes:
        client: A google.cloud.storage.Client.
    """

    def __init__(self, client: Any) -> None:
        """Wraps a client.

        Args:
            client: A google.cloud.storage.Client.
        """
        self.client = client

    def scan(self, bucket: str, prefix: str, count: int) -> list[Blob]:
        """Lists the files under a prefix, in name order.

        Args:
            bucket: The bucket name.
            prefix: The name prefix, possibly empty.
            count: The maximum number of files.

        Returns:
            The files.
        """
        found = self.client.list_blobs(
            bucket, prefix=prefix, max_results=count
        )
        return [
            Blob(
                name=blob.name, size=int(blob.size or 0), updated=blob.updated
            )
            for blob in found
        ]

    def read(self, bucket: str, name: str, size: int) -> bytes:
        """Reads the start of a file with a ranged download.

        Args:
            bucket: The bucket name.
            name: The file's name within the bucket.
            size: The maximum number of bytes to read.

        Returns:
            At most size bytes from the start of the file.
        """
        blob = self.client.bucket(bucket).blob(name)
        return bytes(blob.download_as_bytes(start=0, end=size - 1))

    def permits(self, bucket: str, permission: str) -> bool:
        """Calls buckets.testIamPermissions for one permission.

        Args:
            bucket: The bucket name.
            permission: The IAM permission.

        Returns:
            True when the permission is granted on the bucket.
        """
        granted = self.client.bucket(bucket).test_iam_permissions([permission])
        return permission in granted


def reach(credentials: Any) -> Client:
    """Builds a Client from a caller's Google credentials.

    Args:
        credentials: google.auth credentials for the caller.

    Returns:
        A Cloud wrapping a google-cloud-storage client.
    """
    # The library loads here, so that importing this module and testing
    # it with a fake client never touch the cloud library or a login.
    storage = importlib.import_module("google.cloud.storage")
    return Cloud(storage.Client(project=None, credentials=credentials))


def split(uri: str) -> tuple[str, str]:
    """Splits a gs:// URI into its bucket and name.

    Args:
        uri: A URI such as "gs://bucket/path/file.csv".

    Returns:
        The bucket and the name, which may be empty.

    Raises:
        errors.Breach: The URI is not a gs:// URI with a bucket.
    """
    if not uri.startswith(SCHEME):
        raise errors.Breach(f"{uri!r} is not a gs:// URI")
    bucket, _, name = uri.removeprefix(SCHEME).partition("/")
    if not bucket:
        raise errors.Breach(f"{uri!r} names no bucket")
    return bucket, name


def suffix(name: str) -> str:
    """Names the kind of a file from its extension.

    Args:
        name: A file name.

    Returns:
        The lowercase extension, such as "parquet", or "none".
    """
    return pathlib.PurePosixPath(name).suffix.lstrip(".").lower() or "none"


class Storage:
    """A Cloud Storage source bound to some gs:// prefixes.

    Attributes:
        name: The configured source name.
        client: The Client used for surveys and profiles.
        prefixes: The bound prefixes, each ending in "/".
        connect: Builds a Client from a caller's credentials.
    """

    def __init__(
        self,
        name: str,
        client: Client,
        prefixes: Sequence[str],
        connect: Callable[[Any], Client] = reach,
    ) -> None:
        """Binds the source to its prefixes.

        Args:
            name: The configured source name.
            client: The Client used for surveys and profiles.
            prefixes: gs:// prefixes such as "gs://acme/raw/".
            connect: Builds a Client from a caller's credentials.

        Raises:
            errors.Invalid: A prefix is not a gs:// URI.
        """
        try:
            for prefix in prefixes:
                split(prefix)
        except errors.Breach as error:
            raise errors.Invalid(str(error)) from error
        self.name = name
        self.client = client
        self.prefixes = tuple(
            sorted(prefix.rstrip("/") + "/" for prefix in prefixes)
        )
        self.connect = connect

    def bound(self, uri: str) -> bool:
        """Reports whether a URI lies inside a bound prefix.

        Args:
            uri: A gs:// URI.

        Returns:
            True when the URI is a bound prefix or lies below one.
        """
        return any(
            uri.startswith(prefix) or uri + "/" == prefix
            for prefix in self.prefixes
        )

    def survey(self) -> list[values.Asset]:
        """Reports each prefix's partition keys and file kinds.

        Partition keys come first, as columns of kind "PARTITION" in
        path order; file kinds follow as columns of kind "FILE".

        Returns:
            One asset per bound prefix, ordered by prefix.
        """
        assets = []
        for prefix in self.prefixes:
            bucket, path = split(prefix)
            keys: list[str] = []
            kinds: set[str] = set()
            for blob in self.client.scan(bucket, path, SAMPLE):
                *folders, file = blob.name.removeprefix(path).split("/")
                for folder in folders:
                    key, mark, _ = folder.partition("=")
                    if mark and key not in keys:
                        keys.append(key)
                if file:
                    kinds.add(suffix(file))
            columns = [
                values.Column(name=key, kind="PARTITION") for key in keys
            ]
            columns += [
                values.Column(name=kind, kind="FILE") for kind in sorted(kinds)
            ]
            assets.append(
                values.Asset(
                    source=self.name,
                    name=prefix,
                    kind="prefix",
                    columns=tuple(columns),
                )
            )
        return assets

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Hashes the asset's identity, structure and meaning.

        Args:
            asset: An asset returned by survey.

        Returns:
            The asset's fingerprint.
        """
        return fingerprints.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Reads when a prefix last received a file.

        Only the first SAMPLE files of the prefix are considered.

        Args:
            asset: The prefix to profile.
            claims: The claims to re-check; only freshness applies.

        Returns:
            No row count, the newest file's time and broken claims.

        Raises:
            errors.Invalid: A claim is not about freshness.
        """
        bucket, path = split(asset.name)
        times = [
            blob.updated
            for blob in self.client.scan(bucket, path, SAMPLE)
            if blob.updated is not None
        ]
        newest = max(times, default=None)
        now = datetime.datetime.now(datetime.timezone.utc)
        broken = []
        for claim in claims:
            if claim.kind != "freshness":
                raise errors.Invalid(f"a prefix cannot hold {claim.kind!r}")
            if freshness.stale(claim, newest, now):
                broken.append(claim)
        return values.Profile(rows=None, modified=newest, broken=tuple(broken))

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Asks Cloud Storage whether the caller may read a prefix.

        Args:
            asset: The prefix in question.
            credentials: The caller's Google credentials.

        Returns:
            True when buckets.testIamPermissions grants objects.get.
        """
        bucket, _ = split(asset.name)
        try:
            client = self.connect(credentials)
            return client.permits(bucket, PERMISSION)
        except (
            exceptions.Forbidden,
            exceptions.Unauthorized,
            exceptions.NotFound,
        ):
            return False

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Lists or reads files inside the bound prefixes.

        Args:
            statement: "list gs://bucket/prefix" or
                "read gs://bucket/object".
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            For a list, one row per file with its URI, size and update
            time; for a read, one row per line of at most limits.size
            bytes. Either way at most limits.rows rows.

        Raises:
            errors.Breach: The statement is neither form, or names a
                URI outside the bound prefixes.
            errors.Denial: Cloud Storage denied the caller.
            errors.Drift: The object no longer exists.
        """
        words = statement.split()
        if len(words) != 2 or words[0] not in ("list", "read"):
            raise errors.Breach("expected 'list gs://...' or 'read gs://...'")
        verb, uri = words
        if not self.bound(uri):
            raise errors.Breach(f"{uri} is outside the bound prefixes")
        bucket, path = split(uri)
        try:
            client = self.connect(credentials)
            if verb == "list":
                return self.list(client, bucket, path, limits)
            content = client.read(bucket, path, limits.size)[: limits.size]
        except (exceptions.Forbidden, exceptions.Unauthorized) as error:
            raise errors.Denial(str(error)) from error
        except exceptions.NotFound as error:
            raise errors.Drift(str(error)) from error
        lines = content.decode("utf-8", errors="replace").splitlines()
        return values.Receipt(
            source=self.name,
            statement=statement,
            bytes=len(content),
            columns=("line",),
            rows=tuple((line,) for line in lines[: limits.rows]),
        )

    def list(
        self, client: Client, bucket: str, path: str, limits: values.Limits
    ) -> values.Receipt:
        """Lists the files under a prefix.

        Args:
            client: The caller's Client.
            bucket: The bucket name.
            path: The name prefix.
            limits: The caps the call must obey.

        Returns:
            One row per file: its URI, size and update time.
        """
        blobs = client.scan(bucket, path, limits.rows)[: limits.rows]
        rows = tuple(
            (
                f"{SCHEME}{bucket}/{blob.name}",
                blob.size,
                blob.updated.isoformat() if blob.updated else None,
            )
            for blob in blobs
        )
        return values.Receipt(
            source=self.name,
            statement=f"list {SCHEME}{bucket}/{path}",
            columns=LISTED,
            rows=rows,
        )
