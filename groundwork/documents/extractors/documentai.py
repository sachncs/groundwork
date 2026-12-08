# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Documentai: the Form Parser's table cells read as figures.

Document AI has no income-statement processor, so the Form Parser
returns tables and this module maps them deterministically: the header
row names each column's period, the first cell of a body row is the
label, and every other non-empty cell is one printed figure. The unit
header is the first line of the page text that contains one of the
pack's unit cues.

The real client is created only by connect, so the Document AI
library is needed only where it is used.

Example:
    >>> table = Table(page=2, header=("Particulars", "Year ended"),
    ...               rows=(("Profit before tax", "1,200"),),
    ...               text="(Rs. in lakhs)")
    >>> [(figure.label, figure.text, figure.unit)
    ...  for figure in figures(table, ("in lakhs",))]
    [('Profit before tax', '1,200', '(Rs. in lakhs)')]
"""

import dataclasses
import importlib
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from groundwork.core import values
from groundwork.documents import locator

# Protocol stubs state the contract in their docstrings, so the Returns
# sections describe behaviour the stub body cannot show.
# pylint: disable=redundant-returns-doc


@dataclasses.dataclass(frozen=True, slots=True)
class Table:
    """One table the parser found on a page.

    Attributes:
        page: The page number, starting at one.
        header: The heading of each column, header rows joined.
        rows: The body rows, each a tuple of cell texts.
        text: The page's full text, where the unit header is printed.
    """

    page: int
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    text: str = ""


class Client(Protocol):
    """Reads the tables on chosen pages of a document.

    Implementations: Remote, over Document AI, and test fakes.
    """

    def tables(
        self, document: values.Document, pages: Sequence[int]
    ) -> Sequence[Table]:
        """Parses the chosen pages and returns their tables.

        Args:
            document: The source document.
            pages: The pages to parse, starting at one.

        Returns:
            The tables found, in page order.
        """
        ...


def unit(text: str, cues: Sequence[str]) -> str:
    """Finds the unit header printed on a page.

    Args:
        text: The page text.
        cues: The pack's unit cues, such as "in lakhs".

    Returns:
        The first line holding a cue, stripped; empty when none does.
    """
    flat = [locator.flatten(cue) for cue in cues]
    for line in text.splitlines():
        if any(cue in locator.flatten(line) for cue in flat):
            return line.strip()
    return ""


def figures(table: Table, cues: Sequence[str]) -> list[values.Figure]:
    """Reads one table's body cells as figures.

    Args:
        table: The table.
        cues: The pack's unit cues.

    Returns:
        One figure per non-empty value cell, in row order.
    """
    header = unit(table.text, cues)
    found: list[values.Figure] = []
    for row in table.rows:
        label = row[0].strip() if row else ""
        if not label:
            continue
        for column, cell in enumerate(row[1:], start=1):
            if cell.strip():
                found.append(
                    values.Figure(
                        label=label,
                        text=cell.strip(),
                        page=table.page,
                        heading=(
                            table.header[column]
                            if column < len(table.header)
                            else ""
                        ),
                        unit=header,
                    )
                )
    return found


class Documentai:
    """Extracts figures from the tables Document AI finds.

    Attributes:
        name: The extractor's name, recorded with each document.
        client: Reads the tables on the chosen pages.
        cues: The pack's unit cues, from locate.yaml "units".
    """

    def __init__(
        self,
        client: Client,
        cues: Sequence[str] = (),
        name: str = "documentai",
    ) -> None:
        """Creates the extractor.

        Args:
            client: Reads the tables on the chosen pages.
            cues: The pack's unit cues.
            name: The extractor's name.
        """
        self.client = client
        self.cues = tuple(cues)
        self.name = name

    def extract(
        self,
        document: values.Document,
        pages: Sequence[int],
        schema: Mapping[str, object],
    ) -> tuple[values.Figure, ...]:
        """Extracts every value cell of the tables on the pages.

        The schema is not sent anywhere: the mapping from cells to
        figures is fixed.

        Args:
            document: The source document.
            pages: The located pages to read, starting at one.
            schema: The pack's extraction schema.

        Returns:
            The figures on the requested pages, in page order.
        """
        del schema  # The mapping from cells to figures is fixed.
        found = [
            figure
            for table in self.client.tables(document, pages)
            if table.page in pages
            for figure in figures(table, self.cues)
        ]
        return tuple(sorted(found, key=lambda figure: figure.page))


def segment(text: str, layout: Any) -> str:
    """Reads the text a Document AI layout anchors.

    Args:
        text: The whole document's text.
        layout: A Document AI layout with a text anchor.

    Returns:
        The anchored text, stripped.
    """
    return "".join(
        text[int(part.start_index) : int(part.end_index)]
        for part in layout.text_anchor.text_segments
    ).strip()


class Remote:
    """The Client over Document AI's Form Parser.

    Attributes:
        service: The Document AI processor service client.
        module: The google.cloud.documentai module.
        processor: The processor's full resource name.
    """

    def __init__(self, service: Any, module: Any, processor: str) -> None:
        """Creates the client.

        Args:
            service: The Document AI processor service client.
            module: The google.cloud.documentai module.
            processor: The processor's full resource name.
        """
        self.service = service
        self.module = module
        self.processor = processor

    def tables(
        self, document: values.Document, pages: Sequence[int]
    ) -> list[Table]:
        """Parses the chosen pages of a document in storage.

        Args:
            document: The document; its uri is a gs:// path.
            pages: The pages to parse, starting at one.

        Returns:
            The tables found, in page order.
        """
        options = self.module.ProcessOptions(
            individual_page_selector=(
                self.module.ProcessOptions.IndividualPageSelector(
                    pages=list(pages)
                )
            )
        )
        request = self.module.ProcessRequest(
            name=self.processor,
            gcs_document=self.module.GcsDocument(
                gcs_uri=document.uri, mime_type="application/pdf"
            ),
            process_options=options,
        )
        parsed = self.service.process_document(request=request).document
        found: list[Table] = []
        for page in parsed.pages:
            text = segment(parsed.text, page.layout)
            for table in page.tables:
                heads = [
                    [segment(parsed.text, cell.layout) for cell in row.cells]
                    for row in table.header_rows
                ]
                found.append(
                    Table(
                        page=int(page.page_number),
                        header=tuple(
                            " ".join(part for part in column if part)
                            for column in zip(*heads)
                        ),
                        rows=tuple(
                            tuple(
                                segment(parsed.text, cell.layout)
                                for cell in row.cells
                            )
                            for row in table.body_rows
                        ),
                        text=text,
                    )
                )
        return found


def connect(processor: str, location: str = "us") -> Remote:
    """Creates the real client for a Form Parser processor.

    Args:
        processor: The processor's full resource name.
        location: The processor's region, such as "us" or "eu".

    Returns:
        The client.
    """
    # The library is optional, so it is imported only here.
    documentai = importlib.import_module("google.cloud.documentai")
    service = documentai.DocumentProcessorServiceClient(
        client_options={
            "api_endpoint": f"{location}-documentai.googleapis.com"
        }
    )
    return Remote(service, documentai, processor)
