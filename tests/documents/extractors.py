# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: all three extractors pass the Extractor conformance suite."""

import sys
import types
from collections.abc import Mapping, Sequence

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import ledger
from groundwork.documents.extractors import bigquery
from groundwork.documents.extractors import documentai
from groundwork.documents.extractors import figures
from groundwork.documents.extractors import gemini
from tests.conformance import extractors
from tests.documents import fakes

DOCUMENT = values.Document(uri="gs://filings/acme.pdf", digest="abc", pages=3)
TEXTS = ("Cover", "Profit before tax 1,200\nTax expense 300", "Notes")
FIGURE = values.Figure(
    label="Profit before tax",
    text="1,200",
    page=2,
    heading="Year ended 31.03.2026",
    unit="(Rs. in lakhs)",
)
STRAY = values.Figure(label="Invented", text="9", page=3)


def test_gemini() -> None:
    """Gemini reads only located pages and drops stray figures."""
    writer = fakes.Scripted(fakes.reply([FIGURE, STRAY]))
    subject = gemini.Gemini(writer, lambda document: TEXTS)
    schema = fakes.kind().schema
    extractors.verify(subject, DOCUMENT, [2], schema)
    assert subject.extract(DOCUMENT, [2], schema) == (FIGURE,)
    prompt = writer.prompts[0]
    assert '<page number="2">' in prompt and "Cover" not in prompt
    assert gemini.prompt(TEXTS, [9]).endswith("\n")


def test_replies() -> None:
    """Replies that are not the schema's JSON raise Invalid."""
    for reply in ("not json", "[]", '{"figures": {}}'):
        subject = gemini.Gemini(fakes.Scripted(reply), lambda document: TEXTS)
        with pytest.raises(errors.Invalid):
            subject.extract(DOCUMENT, [2], {})
    entries: list[object] = [
        "text",
        {"page": True, "label": "x", "text": "1"},
        {"page": "2", "label": "x", "text": "1"},
        {"page": 2, "label": " ", "text": "1"},
        {"page": 2, "label": "x", "text": 1},
    ]
    assert not figures.parse(entries, [2])


class Tables:
    """A fake Document AI client returning fixed tables.

    Attributes:
        found: The tables it returns.
    """

    def __init__(self, found: Sequence[documentai.Table]) -> None:
        """Creates the client.

        Args:
            found: The tables it returns.
        """
        self.found = found

    def tables(
        self, document: values.Document, pages: Sequence[int]
    ) -> Sequence[documentai.Table]:
        """Returns the fixed tables.

        Args:
            document: Ignored.
            pages: Ignored.

        Returns:
            The tables.
        """
        del document, pages  # The tables are fixed.
        return self.found


def test_documentai() -> None:
    """Document AI cells map to figures with headings and units."""
    table = documentai.Table(
        page=2,
        header=("Particulars", "Year ended 31.03.2026"),
        rows=(
            ("Profit before tax", "1,200", "extra"),
            ("", "5"),
            ("Tax expense", ""),
            (),
        ),
        text="Statement\n(Rs. in lakhs)\nProfit before tax 1,200",
    )
    other = documentai.Table(page=3, header=(), rows=(("Invented", "9"),))
    cues = fakes.kind().cues["units"]
    assert isinstance(cues, list)
    subject = documentai.Documentai(Tables([table, other]), cues)
    extractors.verify(subject, DOCUMENT, [2], {})
    found = subject.extract(DOCUMENT, [2], {})
    assert found[0] == FIGURE
    assert found[1].text == "extra" and found[1].heading == ""
    assert len(found) == 2
    assert documentai.unit("no unit here", ["in lakhs"]) == ""


def anchor(start: int, end: int) -> types.SimpleNamespace:
    """Builds a fake Document AI layout over a text span.

    Args:
        start: The span's first character.
        end: The character after the span.

    Returns:
        The layout.
    """
    part = types.SimpleNamespace(start_index=str(start), end_index=end)
    return types.SimpleNamespace(
        text_anchor=types.SimpleNamespace(text_segments=[part])
    )


def test_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Document AI client maps parser tables, and connect works.

    Args:
        monkeypatch: Replaces the Document AI library with a fake.
    """
    text = "Year ended(Rs. in lakhs)Profit before tax1,200"
    cell = types.SimpleNamespace
    page = types.SimpleNamespace(
        page_number=2,
        layout=anchor(0, len(text)),
        tables=[
            types.SimpleNamespace(
                header_rows=[
                    cell(cells=[cell(layout=anchor(0, 0))]),
                    cell(cells=[cell(layout=anchor(0, 10))]),
                ],
                body_rows=[
                    cell(
                        cells=[
                            cell(layout=anchor(24, 41)),
                            cell(layout=anchor(41, 46)),
                        ]
                    )
                ],
            )
        ],
    )
    requests: list[Mapping[str, object]] = []

    def respond(request: Mapping[str, object]) -> types.SimpleNamespace:
        """Records a request and returns the parsed fake document.

        Args:
            request: The process request.

        Returns:
            The fake response.
        """
        requests.append(request)
        return types.SimpleNamespace(
            document=types.SimpleNamespace(text=text, pages=[page])
        )

    def options(**arguments: object) -> dict[str, object]:
        """Stands in for documentai.ProcessOptions.

        Args:
            **arguments: The keyword arguments.

        Returns:
            The arguments.
        """
        return dict(arguments)

    setattr(options, "IndividualPageSelector", dict)
    module = types.SimpleNamespace(
        ProcessOptions=options,
        ProcessRequest=dict,
        GcsDocument=dict,
        DocumentProcessorServiceClient=lambda **settings: (
            types.SimpleNamespace(process_document=respond)
        ),
    )
    monkeypatch.setitem(sys.modules, "google.cloud.documentai", module)
    client = documentai.connect("projects/p/locations/us/processors/x")
    found = client.tables(DOCUMENT, [2])
    assert found[0].header == ("Year ended",)
    assert found[0].rows == (("Profit before tax", "1,200"),)
    assert requests[0]["name"] == "projects/p/locations/us/processors/x"


class Rows:
    """A fake BigQuery client that returns fixed rows.

    Attributes:
        rows: The rows it returns.
        calls: The statements and parameters it received.
    """

    def __init__(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Creates the client.

        Args:
            rows: The rows it returns.
        """
        self.rows = rows
        self.calls: list[tuple[str, Mapping[str, object]]] = []

    def query(
        self, statement: str, parameters: Mapping[str, object]
    ) -> Sequence[Mapping[str, object]]:
        """Records the call and returns the rows.

        Args:
            statement: The SQL.
            parameters: The parameters.

        Returns:
            The fixed rows.
        """
        self.calls.append((statement, parameters))
        return self.rows


def test_bigquery() -> None:
    """AI.GENERATE rows become figures; names and schema are safe."""
    entries = [
        {
            "label": FIGURE.label,
            "text": FIGURE.text,
            "page": FIGURE.page,
            "heading": FIGURE.heading,
            "unit": FIGURE.unit,
        },
        {"label": "Invented", "text": "9", "page": 3},
    ]
    client = Rows([{"figures": entries}, {"figures": None}])
    subject = bigquery.Bigquery(
        client, "p.filings.objects", "p.us.vertex", "gemini-2.5-flash"
    )
    schema = fakes.kind().schema
    extractors.verify(subject, DOCUMENT, [2], schema)
    assert subject.extract(DOCUMENT, [2], schema) == (FIGURE,)
    statement, parameters = client.calls[0]
    assert "AI.GENERATE" in statement and "`p.filings.objects`" in statement
    assert "figures ARRAY<STRUCT<label STRING, text STRING, page INT64" in (
        statement
    )
    assert parameters["uri"] == DOCUMENT.uri
    assert "pages 2 " in str(parameters["prompt"])
    unsafe = bigquery.Bigquery(client, "t`; DROP", "c", "e")
    with pytest.raises(errors.Invalid):
        unsafe.extract(DOCUMENT, [2], schema)


def test_schema() -> None:
    """Unsupported schemas cannot be written into SQL."""
    good = {"type": "object", "properties": {"flag": {"type": "boolean"}}}
    assert bigquery.columns(good) == "flag BOOL"
    nested = {"type": "object", "properties": {"inner": good}}
    assert bigquery.columns(nested) == "inner STRUCT<flag BOOL>"
    broken: Sequence[Mapping[str, object]] = (
        {"type": "array"},
        {"type": "object", "properties": {"two_words": {"type": "string"}}},
        {"type": "object", "properties": {"x": "string"}},
        {"type": "object", "properties": {"x": {"type": "null"}}},
    )
    for schema in broken:
        with pytest.raises(errors.Invalid):
            bigquery.columns(schema)


def test_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """The BigQuery extractor's client is the ledger's real client.

    Args:
        monkeypatch: Replaces the BigQuery library with a fake.
    """
    module = types.SimpleNamespace(Client=lambda project: project)
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", module)
    client = bigquery.connect("acme")
    assert isinstance(client, ledger.Remote) and client.client == "acme"
