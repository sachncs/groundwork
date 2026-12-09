# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Boundaries: every call the product makes into a library, checked.

The product reaches each cloud library through a thin adapter, and
the test suite runs every adapter against a fake. A fake accepts
whatever the adapter passes, so a renamed argument or a moved class
passes every test and fails only in production. This script checks
each call against the real, installed library instead: the module
imports, the attribute chain resolves, and every keyword argument
the product passes is one the real signature, pydantic model or
protocol buffer message accepts. A few facts that no signature
shows, such as how BigQuery encodes a query request, are checked
by asking the library itself.

Run it from the repository root, with every extra installed:

    uv sync --all-extras
    python -m tools.boundaries

It prints PASS, FAIL or SKIP for each call and exits non-zero when
any call fails. SKIP marks a library the lock file does not carry,
so nothing installed can be checked.
"""

import ast
import dataclasses
import datetime
import importlib
import importlib.util
import inspect
import pathlib
import sys
import textwrap
import types
from collections.abc import Callable, Iterator
from typing import Any

from groundwork.core import errors

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
FIELD = "field"


class Mismatch(errors.Error):
    """The product's call does not match the installed library."""


@dataclasses.dataclass(frozen=True, slots=True)
class Call:
    """One call, or one read, the product makes into a library.

    Attributes:
        site: Where the product makes it, as "chapter/module.py".
        target: The library object, as "module:Owner.attribute".
        count: The positional arguments the product passes, not
            counting self; None when the target is read, not called.
        keywords: The keyword arguments the product passes, or the
            keys of the request mapping it passes.
        needs: A package the module imports that the lock file does
            not carry. When it is missing, the class is read from
            the module's source instead, or skipped when the module
            itself is missing.
    """

    site: str
    target: str
    count: int | None = 0
    keywords: tuple[str, ...] = ()
    needs: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Fact:
    """A property of a library that no signature shows.

    Attributes:
        site: Where the product relies on it.
        claim: What is checked, in words.
        check: Raises Mismatch when the library breaks the claim.
    """

    site: str
    claim: str
    check: Callable[[], None]


def load(module: str) -> Any:
    """Imports a module by name.

    Args:
        module: The dotted module name.

    Returns:
        The module.
    """
    return importlib.import_module(module)


def locate(module: str) -> Any:
    """Finds where a module is installed, without importing it.

    Args:
        module: The dotted module name.

    Returns:
        Its import spec, or None when it or a parent is missing.
    """
    try:
        return importlib.util.find_spec(module)
    except ModuleNotFoundError:
        return None


def fields(owner: Any) -> frozenset[str]:
    """Names the declared fields of a model, message or dataclass.

    Args:
        owner: A class.

    Returns:
        The pydantic fields, protocol buffer fields or dataclass
        fields it declares; empty for any other class.
    """
    if not isinstance(owner, type):
        return frozenset()
    model = getattr(owner, "model_fields", None)
    if isinstance(model, dict):
        return frozenset(model)
    message = getattr(getattr(owner, "meta", None), "fields", None)
    if isinstance(message, dict):
        return frozenset(message)
    if dataclasses.is_dataclass(owner):
        return frozenset(field.name for field in dataclasses.fields(owner))
    return frozenset()


def assigned(owner: type, name: str) -> bool:
    """Reports whether a class's constructor sets an attribute.

    Args:
        owner: The class.
        name: The attribute.

    Returns:
        True when the __init__ of the class, or of a class it
        inherits from, assigns self.<name>.
    """
    for kind in owner.__mro__:
        constructor = kind.__dict__.get("__init__")
        if not isinstance(constructor, types.FunctionType):
            continue
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(constructor)))
        except (OSError, TypeError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and node.attr == name
            ):
                return True
    return False


def lookup(owner: Any, name: str) -> Any:
    """Finds one attribute, field or instance attribute of an owner.

    Args:
        owner: A module or class.
        name: The attribute.

    Returns:
        The attribute, or FIELD when it is a declared field or an
        instance attribute, which only instances carry.

    Raises:
        Mismatch: The owner has no such attribute.
    """
    try:
        return getattr(owner, name)
    except AttributeError:
        pass
    if name in fields(owner):
        return FIELD
    if isinstance(owner, type) and assigned(owner, name):
        return FIELD
    title = getattr(owner, "__name__", owner)
    raise Mismatch(f"{title} has no {name}")


def named(model: type, keyword: str) -> bool:
    """Reports whether a pydantic model takes a keyword.

    A field is taken by its alias, and by its own name too when the
    model has no alias for it or validates by name.

    Args:
        model: A pydantic model class.
        keyword: The keyword the product passes.

    Returns:
        True when the model validates that keyword into a field.
    """
    config = getattr(model, "model_config", {})
    byname = bool(
        config.get("populate_by_name") or config.get("validate_by_name")
    )
    for name, field in getattr(model, "model_fields", {}).items():
        aliases = {
            alias
            for alias in (field.alias, field.validation_alias)
            if isinstance(alias, str)
        }
        if keyword in aliases:
            return True
        if keyword == name and (byname or not aliases):
            return True
    return False


def settable(owner: Any, keyword: str) -> bool:
    """Reports whether a class has a property a keyword can set.

    Some classes, such as BigQuery's job configurations, take
    **kwargs and set each as a property.

    Args:
        owner: The class.
        keyword: The keyword.

    Returns:
        True when the class has a property with a setter by that name.
    """
    if not isinstance(owner, type):
        return False
    try:
        found = inspect.getattr_static(owner, keyword)
    except AttributeError:
        return False
    return isinstance(found, property) and found.fset is not None


def accepts(owner: Any, name: str, value: Any, call: Call) -> None:
    """Checks that a callable takes the product's arguments.

    Args:
        owner: The module or class the callable was found on.
        name: Its name on the owner.
        value: The callable.
        call: The call, with its positional count and keywords.

    Raises:
        Mismatch: An argument is not accepted.
    """
    count = call.count or 0
    declared = fields(value)
    if declared and isinstance(value, type):
        if count:
            raise Mismatch(f"{value.__name__} takes keywords only")
        model = hasattr(value, "model_fields")
        for keyword in call.keywords:
            if not (named(value, keyword) if model else keyword in declared):
                raise Mismatch(f"{value.__name__} has no field {keyword}")
        return
    try:
        signature = inspect.signature(value)
    except (TypeError, ValueError) as error:
        raise Mismatch(f"{name} has no signature: {error}") from error
    parameters = signature.parameters
    spread = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    for keyword in call.keywords:
        found = parameters.get(keyword)
        if found is not None and found.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            continue
        if spread and settable(value, keyword):
            continue
        raise Mismatch(f"{name}{signature} takes no keyword {keyword}")
    bound = isinstance(owner, type) and isinstance(
        inspect.getattr_static(owner, name, None), types.FunctionType
    )
    try:
        signature.bind(
            *[None] * (count + bound),
            **dict.fromkeys(call.keywords),
        )
    except TypeError as error:
        raise Mismatch(f"{name}{signature}: {error}") from error


def source(call: Call, module: str, chain: list[str]) -> str:
    """Checks a class from its module's source, without importing it.

    Used when the module imports a package the lock does not carry.
    The class's own annotated fields and methods count, and so do
    those of the classes it inherits from, which must import.

    Args:
        call: The call.
        module: The module that cannot be imported.
        chain: The class name, then at most one attribute.

    Returns:
        A note on how the call was checked.

    Raises:
        LookupError: The module itself is not installed.
        Mismatch: The class, attribute or a keyword is missing, or
            the chain is longer than a class and one attribute.
    """
    spec = locate(module)
    if spec is None or spec.origin is None:
        raise LookupError(f"{module} is not installed")
    tree = ast.parse(pathlib.Path(spec.origin).read_text("utf-8"))
    classes = {
        node.name: node for node in tree.body if isinstance(node, ast.ClassDef)
    }
    if not chain or len(chain) > 2 or chain[0] not in classes:
        raise Mismatch(f"{module} defines no class {chain[0]}")
    names = members(classes[chain[0]], tree, spec.parent or "")
    for wanted in chain[1:] + list(call.keywords):
        if wanted not in names:
            raise Mismatch(f"{chain[0]} declares no {wanted}")
    return f"(read from source: {call.needs} is not installed)"


def members(node: ast.ClassDef, tree: ast.Module, package: str) -> set[str]:
    """Names what a class declares and inherits, read from source.

    Args:
        node: The class definition.
        tree: Its module's syntax tree.
        package: Its module's package, for relative imports.

    Returns:
        The annotated fields and methods of the class, and the
        fields and attributes of each base class it imports.
    """
    names: set[str] = set()
    for statement in node.body:
        if isinstance(statement, ast.AnnAssign) and isinstance(
            statement.target, ast.Name
        ):
            names.add(statement.target.id)
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(statement.name)
    imported = {
        alias.asname or alias.name: (statement, alias.name)
        for statement in tree.body
        if isinstance(statement, ast.ImportFrom)
        for alias in statement.names
    }
    for parent in node.bases:
        if not isinstance(parent, ast.Name) or parent.id not in imported:
            continue
        statement, name = imported[parent.id]
        origin = importlib.util.resolve_name(
            "." * statement.level + (statement.module or ""), package
        )
        inherited = getattr(load(origin), name)
        names |= fields(inherited) | set(dir(inherited))
    return names


def verify(call: Call) -> tuple[str, str]:
    """Checks one call against the installed library.

    Args:
        call: The call.

    Returns:
        PASS, FAIL or SKIP, and a note explaining it.
    """
    module, _, path = call.target.partition(":")
    chain = path.split(".")
    try:
        owner: Any = load(module)
    except ImportError as error:
        if not call.needs or locate(call.needs):
            return FAIL, f"cannot import {module}: {error}"
        try:
            return PASS, source(call, module, chain)
        except LookupError:
            return SKIP, f"({call.needs} is not installed)"
        except Mismatch as mismatch:
            return FAIL, str(mismatch)
    try:
        for index, name in enumerate(chain):
            value = lookup(owner, name)
            if value is FIELD:
                if index + 1 < len(chain) or call.count is not None:
                    raise Mismatch(f"{name} is a field, not callable")
                return PASS, ""
            if index + 1 < len(chain):
                owner = value
        if call.count is not None:
            accepts(owner, chain[-1], value, call)
    except Mismatch as mismatch:
        return FAIL, str(mismatch)
    return PASS, ""


def jobs() -> None:
    """Checks that jobs.query carries every option the product sets.

    Raises:
        Mismatch: A request built through jobs.query drops an option,
            or "QUERY" names no query method.
    """
    bigquery = load("google.cloud.bigquery")
    helpers = load("google.cloud.bigquery._job_helpers")
    bigquery.enums.QueryApiMethod("QUERY")
    config = bigquery.QueryJobConfig(
        dry_run=True,
        use_query_cache=False,
        maximum_bytes_billed=10,
        query_parameters=[
            bigquery.ScalarQueryParameter("a", "STRING", "x"),
            bigquery.ArrayQueryParameter("b", "INT64", [1]),
        ],
    )
    # The request jobs.query sends is built by a private helper.
    body = getattr(helpers, "_to_query_request")(
        job_config=config, query="SELECT 1"
    )
    wanted = {
        "dryRun": True,
        "useQueryCache": False,
        "maximumBytesBilled": "10",
    }
    for key, expected in wanted.items():
        if body.get(key) != expected:
            raise Mismatch(f"jobs.query sends {key}={body.get(key)!r}")
    if len(body.get("queryParameters", [])) != 2:
        raise Mismatch("jobs.query drops the query parameters")


def expiry() -> None:
    """Checks that a claim's expiry is stored as a Firestore timestamp.

    A TTL policy deletes documents only by a timestamp field.

    Raises:
        Mismatch: A datetime is not encoded as a timestamp value.
    """
    helpers = load("google.cloud.firestore_v1._helpers")
    moment = datetime.datetime.now(datetime.timezone.utc)
    encoded = helpers.encode_dict({"expiry": moment})["expiry"]
    kind = type(encoded).pb(encoded).WhichOneof("value_type")
    if kind != "timestamp_value":
        raise Mismatch(f"a datetime is stored as {kind}")


def sealing() -> None:
    """Checks that KMS builds the vault's requests from its mappings.

    Raises:
        Mismatch: A request mapping does not build, or drops the
            additional authenticated data.
    """
    kms = load("google.cloud.kms")
    for kind, body in (
        (kms.EncryptRequest, {"plaintext": b"p"}),
        (kms.DecryptRequest, {"ciphertext": b"c"}),
    ):
        request = kind(
            {"name": "k", "additional_authenticated_data": b"a", **body}
        )
        if request.additional_authenticated_data != b"a":
            raise Mismatch(f"{kind.__name__} drops the context")


def ocr() -> None:
    """Checks that Document AI builds the OCR request the reader sends.

    Raises:
        Mismatch: The request does not keep the bytes or the pages.
    """
    documentai = load("google.cloud.documentai")
    request = documentai.ProcessRequest(
        name="p",
        raw_document=documentai.RawDocument(
            content=b"%PDF", mime_type="application/pdf"
        ),
        process_options=documentai.ProcessOptions(
            individual_page_selector=(
                documentai.ProcessOptions.IndividualPageSelector(pages=[2, 5])
            )
        ),
    )
    selector = request.process_options.individual_page_selector
    if request.raw_document.content != b"%PDF" or list(selector.pages) != [
        2,
        5,
    ]:
        raise Mismatch("the OCR request drops the bytes or the pages")


def certs() -> None:
    """Checks how google-auth reads IAP's keys through the transport.

    The IAP verifier hands google-auth a transport whose responses
    carry status and data, and IAP publishes a JWK set.

    Raises:
        Mismatch: google-auth reads other response attributes, or
            does not accept a JWK set.
    """
    tokens = load("google.oauth2.id_token")
    fetch = inspect.getsource(getattr(tokens, "_fetch_certs"))
    for wanted in ("response.status", "response.data"):
        if wanted not in fetch:
            raise Mismatch(f"google-auth no longer reads {wanted}")
    if '"keys" in certs' not in inspect.getsource(tokens.verify_token):
        raise Mismatch("google-auth no longer accepts a JWK set")


def binding() -> None:
    """Checks that ADK's MCP toolset uses the installed MCP client.

    Raises:
        Mismatch: ADK binds another streamable HTTP client.
    """
    shim = load("google.adk.dependencies._mcp")
    client = load("mcp.client.streamable_http")
    if shim.streamable_http_client is not client.streamable_http_client:
        raise Mismatch("ADK binds another streamable_http_client")


BQ = "google.cloud.bigquery"
GCS = "google.cloud.storage"
LOGS = "google.cloud.logging_v2"
FS = "google.cloud.firestore"
KMS = "google.cloud.kms"
DAI = "google.cloud.documentai"
ADK = "google.adk"
GDA = "google.cloud.geminidataanalytics"
SM = "google.cloud.secretmanager"
SERVER = "mcp.server.mcpserver"

CALLS = (
    # BigQuery: the source, metric parameters and the ledger.
    Call("sources/bigquery.py", f"{BQ}:Client", 0, ("project", "credentials")),
    Call(
        "sources/bigquery.py",
        f"{BQ}:QueryJobConfig",
        0,
        ("dry_run", "use_query_cache", "maximum_bytes_billed"),
    ),
    Call("sources/bigquery.py", f"{BQ}:QueryJobConfig", 0),
    Call(
        "sources/bigquery.py",
        f"{BQ}:Client.query",
        1,
        ("job_config", "api_method"),
    ),
    Call("sources/bigquery.py", f"{BQ}:QueryJob.result", 0, ("max_results",)),
    Call("sources/bigquery.py", f"{BQ}:QueryJob.job_id", None),
    Call("sources/bigquery.py", f"{BQ}:QueryJob.total_bytes_processed", None),
    Call("sources/bigquery.py", f"{BQ}:QueryJob.total_bytes_billed", None),
    Call("server/parameters.py", f"{BQ}:QueryJob.total_bytes_billed", None),
    Call("sources/bigquery.py", f"{BQ}.table:RowIterator.schema", None),
    Call("sources/bigquery.py", f"{BQ}:Row.values", 0),
    Call("sources/bigquery.py", f"{BQ}:SchemaField.name", None),
    Call("sources/bigquery.py", f"{BQ}:Client.test_iam_permissions", 2),
    Call("sources/bigquery.py", f"{BQ}:Client.get_dataset", 1),
    Call("sources/bigquery.py", f"{BQ}:Dataset.location", None),
    Call(
        "server/parameters.py",
        f"{BQ}:QueryJobConfig",
        0,
        (
            "query_parameters",
            "maximum_bytes_billed",
            "dry_run",
            "use_query_cache",
        ),
    ),
    Call("server/parameters.py", f"{BQ}:ScalarQueryParameter", 3),
    Call("server/parameters.py", f"{BQ}:ArrayQueryParameter", 3),
    Call("documents/ledger.py", f"{BQ}:Client", 0, ("project",)),
    Call(
        "documents/ledger.py",
        f"{BQ}:QueryJobConfig",
        0,
        ("query_parameters",),
    ),
    Call("documents/ledger.py", f"{BQ}:Client.query", 1, ("job_config",)),
    Call("documents/ledger.py", f"{BQ}:QueryJob.result", 0),
    Call("documents/ledger.py", f"{BQ}:Row.items", 0),
    Call("documents/ledger.py", f"{BQ}:Client.insert_rows_json", 2),
    Call("sources/bigquery.py", "google.api_core.exceptions:NotFound", None),
    Call("sources/bigquery.py", "google.api_core.exceptions:Forbidden", None),
    Call("sources/bigquery.py", "google.api_core.exceptions:BadRequest", None),
    Call(
        "sources/bigquery.py",
        "google.api_core.exceptions:Unauthorized",
        None,
    ),
    Call(
        "sources/bigquery.py",
        "google.api_core.exceptions:GoogleAPICallError",
        None,
    ),
    # Cloud Storage: the source and the evaluation archive.
    Call("sources/storage.py", f"{GCS}:Client", 0, ("project", "credentials")),
    Call(
        "sources/storage.py",
        f"{GCS}:Client.list_blobs",
        1,
        ("prefix", "max_results"),
    ),
    Call("sources/storage.py", f"{GCS}:Blob.name", None),
    Call("sources/storage.py", f"{GCS}:Blob.size", None),
    Call("sources/storage.py", f"{GCS}:Blob.updated", None),
    Call("sources/storage.py", f"{GCS}:Client.bucket", 1),
    Call("sources/storage.py", f"{GCS}:Bucket.blob", 1),
    Call(
        "sources/storage.py",
        f"{GCS}:Blob.download_as_bytes",
        0,
        ("start", "end"),
    ),
    Call("sources/storage.py", f"{GCS}:Bucket.test_iam_permissions", 1),
    Call("release/archive.py", f"{GCS}:Client", 0),
    Call("release/archive.py", f"{GCS}:Blob.upload_from_filename", 1),
    # Cloud Logging: entries through the client, names through GAPIC.
    Call(
        "sources/logs.py",
        "google.cloud.logging:Client",
        0,
        ("project", "credentials"),
    ),
    Call(
        "sources/logs.py",
        "google.cloud.logging:Client.list_entries",
        0,
        ("resource_names", "filter_", "order_by", "max_results"),
    ),
    Call("sources/logs.py", f"{LOGS}.entries:LogEntry.to_api_repr", 0),
    Call(
        "sources/logs.py",
        f"{LOGS}.services.logging_service_v2:LoggingServiceV2Client",
        0,
        ("credentials",),
    ),
    Call(
        "sources/logs.py",
        f"{LOGS}.services.logging_service_v2"
        ":LoggingServiceV2Client.list_logs",
        0,
        ("parent",),
    ),
    Call("sources/logs.py", f"{LOGS}.types:ListLogsResponse.log_names", None),
    # Firestore: the vault's tokens, the OAuth code claims and the
    # callers' daily byte counts.
    Call("credentials/vault.py", f"{FS}:Client", 0, ("project",)),
    Call("credentials/vault.py", f"{FS}:Client.collection", 1),
    Call("credentials/vault.py", f"{FS}:CollectionReference.document", 1),
    Call("credentials/vault.py", f"{FS}:DocumentReference.get", 0),
    Call("credentials/vault.py", f"{FS}:DocumentReference.set", 1),
    Call("credentials/vault.py", f"{FS}:DocumentReference.delete", 0),
    Call("credentials/vault.py", f"{FS}:DocumentSnapshot.exists", None),
    Call("credentials/vault.py", f"{FS}:DocumentSnapshot.get", 1),
    Call("server/oauth.py", f"{FS}:DocumentReference.create", 1),
    Call("server/oauth.py", "google.api_core.exceptions:AlreadyExists", None),
    Call("server/budget.py", f"{FS}:Client", 0, ("project",)),
    Call("server/budget.py", f"{FS}:Client.collection", 1),
    Call("server/budget.py", f"{FS}:CollectionReference.document", 1),
    Call("server/budget.py", f"{FS}:DocumentReference.set", 1, ("merge",)),
    Call("server/budget.py", f"{FS}:DocumentReference.get", 0),
    Call("server/budget.py", f"{FS}:DocumentSnapshot.exists", None),
    Call("server/budget.py", f"{FS}:DocumentSnapshot.get", 1),
    Call("server/budget.py", f"{FS}:Increment", 1),
    Call(
        "server/budget.py",
        "google.api_core.exceptions:GoogleAPICallError",
        None,
    ),
    # Cloud KMS: sealing refresh tokens bound to the principal.
    Call("credentials/vault.py", f"{KMS}:KeyManagementServiceClient", 0),
    Call(
        "credentials/vault.py",
        f"{KMS}:KeyManagementServiceClient.encrypt",
        0,
        ("request",),
    ),
    Call(
        "credentials/vault.py",
        f"{KMS}:EncryptRequest",
        0,
        ("name", "plaintext", "additional_authenticated_data"),
    ),
    Call("credentials/vault.py", f"{KMS}:EncryptResponse.ciphertext", None),
    Call(
        "credentials/vault.py",
        f"{KMS}:KeyManagementServiceClient.decrypt",
        0,
        ("request",),
    ),
    Call(
        "credentials/vault.py",
        f"{KMS}:DecryptRequest",
        0,
        ("name", "ciphertext", "additional_authenticated_data"),
    ),
    Call("credentials/vault.py", f"{KMS}:DecryptResponse.plaintext", None),
    # google-auth: the three credentials modes and the IAP check.
    Call("credentials/service.py", "google.auth:default", 0, ("scopes",)),
    Call("credentials/group.py", "google.auth:default", 0),
    Call(
        "credentials/group.py",
        "google.auth.impersonated_credentials:Credentials",
        0,
        ("source_credentials", "target_principal", "target_scopes")
        + ("lifetime",),
    ),
    Call(
        "credentials/user.py",
        "google.oauth2.credentials:Credentials",
        0,
        ("token", "refresh_token", "client_id", "client_secret")
        + ("token_uri", "scopes"),
    ),
    Call(
        "server/identity.py",
        "google.oauth2.id_token:verify_token",
        2,
        ("audience", "certs_url"),
    ),
    Call("server/identity.py", "google.auth.exceptions:GoogleAuthError", None),
    Call("server/identity.py", "jwt:PyJWTError", None),
    Call("server/directory.py", "google.auth:default", 0, ("scopes",)),
    Call("server/directory.py", "google.auth.transport.requests:Request", 0),
    Call(
        "server/directory.py",
        "google.auth.credentials:Credentials.valid",
        None,
    ),
    Call(
        "server/directory.py",
        "google.auth.credentials:Credentials.token",
        None,
    ),
    Call(
        "server/directory.py", "google.auth.credentials:Credentials.refresh", 1
    ),
    # Document AI: the Form Parser tables and the OCR text.
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:DocumentProcessorServiceClient",
        0,
        ("client_options",),
    ),
    Call(
        "documents/extractors/documentai.py",
        "google.api_core.client_options:ClientOptions",
        0,
        ("api_endpoint",),
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:DocumentProcessorServiceClient.process_document",
        0,
        ("request",),
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:ProcessRequest",
        0,
        ("name", "gcs_document", "process_options"),
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:GcsDocument",
        0,
        ("gcs_uri", "mime_type"),
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:ProcessRequest",
        0,
        ("name", "raw_document", "process_options"),
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:RawDocument",
        0,
        ("content", "mime_type"),
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:ProcessOptions",
        0,
        ("individual_page_selector",),
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:ProcessOptions.IndividualPageSelector",
        0,
        ("pages",),
    ),
    Call("documents/reader.py", f"{DAI}:ProcessResponse.document", None),
    Call("documents/reader.py", f"{DAI}:Document.text", None),
    Call("documents/reader.py", f"{DAI}:Document.pages", None),
    Call("documents/reader.py", f"{DAI}:Document.Page.page_number", None),
    Call("documents/reader.py", f"{DAI}:Document.Page.layout", None),
    Call(
        "documents/reader.py", f"{DAI}:Document.Page.Layout.text_anchor", None
    ),
    Call(
        "documents/reader.py", f"{DAI}:Document.TextAnchor.text_segments", None
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:Document.TextAnchor.TextSegment.start_index",
        None,
    ),
    Call(
        "documents/reader.py",
        f"{DAI}:Document.TextAnchor.TextSegment.end_index",
        None,
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:Document.Page.tables",
        None,
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:Document.Page.Table.header_rows",
        None,
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:Document.Page.Table.body_rows",
        None,
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:Document.Page.Table.TableRow.cells",
        None,
    ),
    Call(
        "documents/extractors/documentai.py",
        f"{DAI}:Document.Page.Table.TableCell.layout",
        None,
    ),
    # ADK: the evaluation agent, its user simulator and the builder.
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.tools.mcp_tool:StreamableHTTPConnectionParams",
        0,
        ("url", "headers"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.tools.mcp_tool:McpToolset",
        0,
        ("connection_params",),
    ),
    Call(
        "evaluation/arms/adk.py", f"{ADK}.tools.mcp_tool:McpToolset.close", 0
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.agents:LlmAgent",
        0,
        ("name", "model", "instruction", "tools"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.runners:InMemoryRunner",
        0,
        ("agent", "app_name"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.runners:InMemoryRunner.session_service",
        None,
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.sessions:InMemorySessionService.create_session",
        0,
        ("app_name", "user_id"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.sessions:InMemorySessionService.get_session",
        0,
        ("app_name", "user_id", "session_id"),
    ),
    Call("evaluation/arms/adk.py", f"{ADK}.sessions:Session.id", None),
    Call("evaluation/arms/adk.py", f"{ADK}.sessions:Session.events", None),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.runners:InMemoryRunner.run_async",
        0,
        ("user_id", "session_id", "new_message"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.evaluation.conversation_scenarios:ConversationScenario",
        0,
        ("starting_prompt", "conversation_plan"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.evaluation.simulation.llm_backed_user_simulator"
        ":LlmBackedUserSimulatorConfig",
        0,
        ("model",),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.evaluation.simulation.llm_backed_user_simulator"
        ":LlmBackedUserSimulator",
        0,
        ("config", "conversation_scenario"),
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.evaluation.simulation.llm_backed_user_simulator"
        ":LlmBackedUserSimulator.get_next_user_message",
        1,
    ),
    Call(
        "evaluation/arms/adk.py",
        f"{ADK}.evaluation.simulation.user_simulator"
        ":NextUserMessage.user_message",
        None,
    ),
    Call(
        "evaluation/arms/adk.py",
        "google.genai.types:Content",
        0,
        ("role", "parts"),
    ),
    Call("evaluation/arms/adk.py", "google.genai.types:Part", 0, ("text",)),
    Call(
        "build/model.py",
        f"{ADK}.agents:LlmAgent",
        0,
        ("name", "model", "instruction", "generate_content_config")
        + ("before_model_callback", "output_schema"),
    ),
    Call(
        "build/model.py",
        "google.genai.types:GenerateContentConfig",
        0,
        ("temperature",),
    ),
    Call("build/model.py", f"{ADK}.models:LlmRequest.config", None),
    Call(
        "build/model.py",
        "google.genai.types:GenerateContentConfig.temperature",
        None,
    ),
    Call("build/model.py", f"{ADK}.events:Event.is_final_response", 0),
    Call("build/model.py", f"{ADK}.events:Event.content", None),
    Call("build/model.py", "google.genai.types:Part.thought", None),
    Call(
        "build/model.py",
        f"{ADK}.models.anthropic_llm:AnthropicLlm",
        0,
        ("model",),
        "anthropic",
    ),
    Call(
        "build/model.py",
        f"{ADK}.models.anthropic_llm:Claude",
        None,
        needs="anthropic",
    ),
    Call(
        "build/model.py",
        f"{ADK}.models.lite_llm:LiteLlm",
        0,
        ("model",),
        "litellm",
    ),
    # The MCP SDK: the server, and the client ADK's toolset opens.
    Call(
        "server/server.py",
        f"{SERVER}:MCPServer",
        1,
        ("instructions", "token_verifier", "auth"),
    ),
    Call(
        "server/server.py",
        f"{SERVER}:MCPServer.add_tool",
        1,
        ("name", "description"),
    ),
    Call(
        "server/server.py",
        f"{SERVER}:MCPServer.resource",
        1,
        ("name", "mime_type"),
    ),
    Call(
        "server/server.py",
        f"{SERVER}:MCPServer.custom_route",
        1,
        ("methods",),
    ),
    Call(
        "server/server.py",
        f"{SERVER}:MCPServer.streamable_http_app",
        0,
        ("streamable_http_path", "stateless_http", "json_response")
        + ("transport_security",),
    ),
    Call("server/server.py", f"{SERVER}:Context.request_context", None),
    Call(
        "server/server.py",
        "mcp.server.context:ServerRequestContext.request",
        None,
    ),
    Call("server/server.py", f"{SERVER}.exceptions:ToolError", None),
    Call(
        "server/server.py",
        "mcp.server.transport_security:TransportSecuritySettings",
        0,
        ("allowed_hosts", "allowed_origins"),
    ),
    Call(
        "server/server.py",
        "mcp.server.auth.provider:AccessToken",
        0,
        ("token", "client_id", "scopes", "resource", "subject"),
    ),
    Call(
        "server/server.py",
        "mcp.server.auth.provider:TokenVerifier.verify_token",
        1,
    ),
    Call(
        "server/server.py",
        "mcp.server.auth.settings:AuthSettings",
        0,
        ("issuer_url", "resource_server_url", "validate_token_resource"),
    ),
    Call(
        "google-adk McpToolset",
        "mcp.client.streamable_http:streamable_http_client",
        0,
        ("url", "http_client", "terminate_on_close"),
    ),
    # pypdf: each page's text layer.
    Call("documents/reader.py", "pypdf:PdfReader", 1),
    Call("documents/reader.py", "pypdf:PdfReader.pages", None),
    Call("documents/reader.py", "pypdf:PageObject.extract_text", 0),
    Call("documents/reader.py", "pypdf.errors:PyPdfError", None),
    # httpx: IAP keys, Cloud Identity, Google's token exchange, XBRL.
    Call("server/identity.py", "httpx:get", 1, ("timeout",)),
    Call(
        "server/directory.py",
        "httpx:get",
        1,
        ("params", "headers", "timeout"),
    ),
    Call("server/oauth.py", "httpx:post", 1, ("data", "timeout")),
    Call("server/oauth.py", "httpx:Response.status_code", None),
    Call("server/oauth.py", "httpx:Response.json", 0),
    Call("server/identity.py", "httpx:Response.content", None),
    Call("server/identity.py", "httpx:Response.headers", None),
    Call("server/identity.py", "httpx:HTTPError", None),
    Call(
        "sources/xbrl.py",
        "httpx:Client",
        0,
        ("transport", "headers", "timeout"),
    ),
    Call("sources/xbrl.py", "httpx:Client.get", 1),
    Call("sources/xbrl.py", "httpx:Response.raise_for_status", 0),
    Call("sources/xbrl.py", "httpx:BaseTransport", None),
    # uvicorn: the deployed server and the self-test's listeners.
    Call("cli/wiring.py", "uvicorn:run", 1, ("host", "port")),
    Call("cli/selftest.py", "uvicorn:Config", 1, ("log_level", "lifespan")),
    Call("cli/selftest.py", "uvicorn:Server", 1),
    Call("cli/selftest.py", "uvicorn:Server.run", 0, ("sockets",)),
    Call("cli/selftest.py", "uvicorn:Server.started", None),
    Call("cli/selftest.py", "uvicorn:Server.should_exit", None),
    # Libraries the lock file does not carry: checked when installed.
    Call(
        "cli/wiring.py",
        f"{SM}:SecretManagerServiceClient.access_secret_version",
        0,
        ("request",),
        SM,
    ),
    Call(
        "evaluation/arms/managed.py",
        f"{GDA}:DataChatServiceClient",
        0,
        ("credentials",),
        GDA,
    ),
    Call(
        "evaluation/arms/managed.py",
        f"{GDA}:ChatRequest",
        0,
        ("parent", "messages", "data_agent_context"),
        GDA,
    ),
    Call(
        "evaluation/arms/managed.py",
        f"{GDA}:Message",
        0,
        ("user_message",),
        GDA,
    ),
    Call(
        "evaluation/arms/managed.py",
        f"{GDA}:UserMessage",
        0,
        ("text",),
        GDA,
    ),
    Call(
        "evaluation/arms/managed.py",
        f"{GDA}:DataAgentContext",
        0,
        ("data_agent",),
        GDA,
    ),
)

FACTS = (
    Fact(
        "sources/bigquery.py",
        "jobs.query carries the dry run, byte cap, cache and parameters",
        jobs,
    ),
    Fact(
        "server/oauth.py",
        "a claim's expiry is stored as a timestamp, which TTL needs",
        expiry,
    ),
    Fact(
        "credentials/vault.py",
        "KMS requests keep the additional authenticated data",
        sealing,
    ),
    Fact(
        "documents/reader.py",
        "the OCR request keeps the PDF bytes and the page numbers",
        ocr,
    ),
    Fact(
        "server/identity.py",
        "google-auth reads status and data, and accepts a JWK set",
        certs,
    ),
    Fact(
        "evaluation/arms/adk.py",
        "ADK's toolset opens the installed MCP streamable HTTP client",
        binding,
    ),
)


def judge(fact: Fact) -> tuple[str, str]:
    """Checks one fact against the installed library.

    Args:
        fact: The fact.

    Returns:
        PASS or FAIL, and the reason for a failure.
    """
    try:
        fact.check()
    except (
        Mismatch,
        ImportError,
        AttributeError,
        TypeError,
        ValueError,
    ) as error:
        return FAIL, f"{type(error).__name__}: {error}"
    return PASS, ""


def verdicts() -> Iterator[tuple[str, str]]:
    """Checks every call and fact.

    Yields:
        Each status, with a line naming the call or fact and why it
        failed or was skipped.
    """
    for call in CALLS:
        status, note = verify(call)
        shown = ", ".join(
            [f"{call.count} positional"] * bool(call.count)
            + list(call.keywords)
        )
        suffix = "" if call.count is None else f"({shown})"
        yield status, f"{call.site}: {call.target}{suffix} {note}".rstrip()
    for fact in FACTS:
        status, note = judge(fact)
        yield status, f"{fact.site}: {fact.claim} {note}".rstrip()


def main() -> int:
    """Checks every boundary and prints one line for each.

    Returns:
        The process exit status: zero when no check failed.
    """
    found = list(verdicts())
    for status, line in found:
        print(f"{status} {line}")
    counts = {
        status: sum(1 for given, _ in found if given == status)
        for status in (PASS, FAIL, SKIP)
    }
    print(
        f"{len(found)} checks: {counts[PASS]} passed, {counts[FAIL]}"
        f" failed, {counts[SKIP]} skipped"
    )
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    sys.exit(main())
