# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: page text from a PDF's text layer, and OCR for scans."""

import sys
import types
from collections.abc import Sequence
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import reader

DOCUMENT = values.Document(uri="gs://filings/acme.pdf", digest="sha")
PRINTED = "Profit before tax 1,200"


def pdf(text: str, scanned: bool = True) -> bytes:
    """Writes a PDF: printed text, then optionally a blank scan.

    The first page carries a Helvetica text stream; the second has
    no content, so it has no text layer, as a scanned page would.

    Args:
        text: The text printed on the first page.
        scanned: True to add the blank second page.

    Returns:
        The PDF's bytes, with a correct cross-reference table.
    """
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    box = b"/MediaBox [0 0 612 792]"
    bodies = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>"
            if scanned
            else b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
        ),
        b"<< /Type /Page /Parent 2 0 R "
        + box
        + b" /Resources << /Font << /F1 4 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Page /Parent 2 0 R " + box + b" >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    content = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(bodies, start=1):
        offsets.append(len(content))
        content += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(content)
    content += b"xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1)
    content += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    content += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(bodies) + 1)
    return content + b"startxref\n%d\n%%%%EOF\n" % table


class Recorder:
    """A fake OCR that records its calls and returns fixed text.

    Attributes:
        calls: The page numbers of each call.
        texts: What each call returns.
    """

    def __init__(self, texts: Sequence[str]) -> None:
        """Creates the fake.

        Args:
            texts: What each call returns.
        """
        self.calls: list[tuple[int, ...]] = []
        self.texts = list(texts)

    def recognize(self, content: bytes, pages: Sequence[int]) -> list[str]:
        """Records the call and returns the fixed texts.

        Args:
            content: The PDF's bytes.
            pages: The page numbers.

        Returns:
            The fixed texts.
        """
        assert content.startswith(b"%PDF")
        self.calls.append(tuple(pages))
        return self.texts


def test_read() -> None:
    """The text layer is read; the scanned page goes to OCR."""
    content = pdf(PRINTED)
    fetched: list[str] = []

    def fetch(uri: str) -> bytes:
        """Gives the PDF and records the URI.

        Args:
            uri: The document's URI.

        Returns:
            The PDF's bytes.
        """
        fetched.append(uri)
        return content

    fake = Recorder(["Tax expense 300"])
    text = reader.Reader(fetch, fake.recognize).read(DOCUMENT)
    assert fetched == [DOCUMENT.uri]
    assert PRINTED in text.pages[0]
    assert text.pages[1] == "Tax expense 300"
    assert text.scanned == (2,)
    assert fake.calls == [(2,)]


def test_layered() -> None:
    """A document with a text layer on every page never reaches OCR."""
    content = pdf(PRINTED, scanned=False)
    fake = Recorder([])
    text = reader.Reader(lambda uri: content, fake.recognize).read(DOCUMENT)
    assert len(text.pages) == 1 and PRINTED in text.pages[0]
    assert not text.scanned and not fake.calls


def test_refuses() -> None:
    """Bytes that are not a PDF, or a short OCR reply, are invalid."""
    garbage = reader.Reader(lambda uri: b"not a pdf", Recorder([]).recognize)
    with pytest.raises(errors.Invalid):
        garbage.read(DOCUMENT)
    content = pdf(PRINTED)
    short = reader.Reader(lambda uri: content, Recorder([]).recognize)
    with pytest.raises(errors.Invalid):
        short.read(DOCUMENT)


def anchor(start: int, end: int) -> types.SimpleNamespace:
    """Builds a fake Document AI layout over a text span.

    Args:
        start: The span's first character.
        end: The character after the span.

    Returns:
        The layout.
    """
    part = types.SimpleNamespace(start_index=start, end_index=end)
    return types.SimpleNamespace(
        text_anchor=types.SimpleNamespace(text_segments=[part])
    )


def library(
    monkeypatch: pytest.MonkeyPatch, shift: int = 0
) -> list[dict[str, Any]]:
    """Installs a fake Document AI library that reads "page N".

    Args:
        monkeypatch: Replaces the library module.
        shift: Added to each returned page number, as if the reply
            numbered pages within the batch.

    Returns:
        The requests the fake service receives, as they arrive.
    """
    requests: list[dict[str, Any]] = []

    def respond(request: dict[str, Any]) -> types.SimpleNamespace:
        """Returns one page of text per requested page.

        Args:
            request: The process request.

        Returns:
            The fake response.
        """
        requests.append(request)
        selector = request["process_options"]["individual_page_selector"]
        text, pages = "", []
        for number in selector["pages"]:
            words = f"page {number}"
            pages.append(
                types.SimpleNamespace(
                    page_number=number + shift,
                    layout=anchor(len(text), len(text) + len(words)),
                )
            )
            text += words
        return types.SimpleNamespace(
            document=types.SimpleNamespace(text=text, pages=pages)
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
        RawDocument=dict,
        DocumentProcessorServiceClient=lambda **settings: (
            types.SimpleNamespace(process_document=respond)
        ),
    )
    monkeypatch.setitem(sys.modules, "google.cloud.documentai", module)
    return requests


def test_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enterprise OCR reads pages in batches, in the order asked.

    Args:
        monkeypatch: Replaces the Document AI library with a fake.
    """
    requests = library(monkeypatch)
    ocr = reader.Ocr("projects/p/locations/eu/processors/ocr", "eu")
    pages = list(range(1, 20))
    texts = ocr.recognize(b"%PDF", [*reversed(pages)])
    assert texts == [f"page {number}" for number in reversed(pages)]
    assert [
        len(request["process_options"]["individual_page_selector"]["pages"])
        for request in requests
    ] == [15, 4]
    assert requests[0]["name"] == "projects/p/locations/eu/processors/ocr"
    assert requests[0]["raw_document"] == {
        "content": b"%PDF",
        "mime_type": "application/pdf",
    }


def test_numbering(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages numbered within the batch are matched in page order.

    Args:
        monkeypatch: Replaces the Document AI library with a fake.
    """
    library(monkeypatch, shift=100)
    ocr = reader.Ocr("ocr")
    assert ocr.recognize(b"%PDF", [2, 4]) == ["page 2", "page 4"]
