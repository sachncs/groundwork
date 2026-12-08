# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The reader: a document's bytes turned into the text of each page.

The pipeline locates statement pages from their text layer, so every
document is first read here. The reader fetches the PDF's bytes and
takes each page's text layer with pypdf. A scanned page has no text
layer, so the pages without one are sent together to an OCR callable,
and the reader records which pages it had to recognize that way.

The OCR the pipeline uses in production is Document AI's Enterprise
Document OCR processor, reached through the documentai extractor's
connect, which imports the Document AI library only when called.

Example:
    >>> Text(pages=("Profit before tax 10", "Tax 2"), scanned=(2,))
    Text(pages=('Profit before tax 10', 'Tax 2'), scanned=(2,))
"""

import dataclasses
import io
from collections.abc import Callable, Sequence

import pypdf
from pypdf import errors as pdf

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents.extractors import documentai

LIMIT = 15
MIME = "application/pdf"


@dataclasses.dataclass(frozen=True, slots=True)
class Text:
    """The text of each page of one document.

    Attributes:
        pages: The text of each page, in page order.
        scanned: The numbers of the pages, starting at one, whose
            text came from OCR because they had no text layer.
    """

    pages: tuple[str, ...]
    scanned: tuple[int, ...] = ()


@dataclasses.dataclass(frozen=True)
class Reader:
    """Reads the text of every page of a PDF document.

    Attributes:
        fetch: Gives the bytes of the document at a URI.
        ocr: Recognizes the text of chosen pages of a PDF: given the
            bytes and page numbers, it returns one text per page, in
            the same order.
    """

    fetch: Callable[[str], bytes]
    ocr: Callable[[bytes, Sequence[int]], Sequence[str]]

    def read(self, document: values.Document) -> Text:
        """Reads each page's text, recognizing scanned pages.

        Side effects: fetches the document once, and calls the OCR
        once when any page has no text layer.

        Args:
            document: The document; its uri is passed to fetch.

        Returns:
            The text of each page, with the pages OCR read.

        Raises:
            groundwork.core.errors.Invalid: The bytes are not a PDF,
                or the OCR returned a different number of texts.
        """
        content = self.fetch(document.uri)
        try:
            layer = [
                page.extract_text() or ""
                for page in pypdf.PdfReader(io.BytesIO(content)).pages
            ]
        except pdf.PyPdfError as error:
            raise errors.Invalid(
                f"{document.uri} is not a readable PDF: {error}"
            ) from error
        scanned = tuple(
            number
            for number, text in enumerate(layer, start=1)
            if not text.strip()
        )
        if scanned:
            texts = tuple(self.ocr(content, scanned))
            if len(texts) != len(scanned):
                raise errors.Invalid(
                    f"OCR returned {len(texts)} texts for"
                    f" {len(scanned)} pages of {document.uri}"
                )
            for number, text in zip(scanned, texts):
                layer[number - 1] = text
        return Text(pages=tuple(layer), scanned=scanned)


@dataclasses.dataclass(frozen=True)
class Ocr:
    """Recognizes page text with Document AI's Enterprise OCR.

    Attributes:
        processor: The Enterprise Document OCR processor's full
            resource name.
        location: The processor's region, such as "us" or "eu".
        connect: Builds the Document AI client from the processor and
            location; by default the documentai extractor's connect,
            which imports the library only when called.
    """

    processor: str
    location: str = "us"
    connect: Callable[[str, str], documentai.Remote] = documentai.connect

    def recognize(self, content: bytes, pages: Sequence[int]) -> list[str]:
        """Recognizes the text of chosen pages of a PDF.

        Pages are sent in batches no larger than the processor's
        online page limit.

        Side effects: sends the bytes to Document AI, once per batch.

        Args:
            content: The PDF's bytes.
            pages: The page numbers to read, starting at one.

        Returns:
            One text per requested page, in the order requested; empty
            for a page the processor returned no text for.
        """
        remote = self.connect(self.processor, self.location)
        found: dict[int, str] = {}
        for first in range(0, len(pages), LIMIT):
            batch = list(pages[first : first + LIMIT])
            found.update(self.batch(remote, content, batch))
        return [found.get(number, "") for number in pages]

    def batch(
        self, remote: documentai.Remote, content: bytes, pages: list[int]
    ) -> dict[int, str]:
        """Recognizes one batch of pages in one request.

        Args:
            remote: The Document AI client.
            content: The PDF's bytes.
            pages: The page numbers to read, at most LIMIT of them.

        Returns:
            The text of each page the processor returned, by number.
            Pages come back numbered as in the PDF; when they do not,
            they are matched to the requested pages in page order.
        """
        module = remote.module
        request = module.ProcessRequest(
            name=remote.processor,
            raw_document=module.RawDocument(content=content, mime_type=MIME),
            process_options=module.ProcessOptions(
                individual_page_selector=(
                    module.ProcessOptions.IndividualPageSelector(pages=pages)
                )
            ),
        )
        parsed = remote.service.process_document(request=request).document
        texts = {
            int(page.page_number): documentai.segment(parsed.text, page.layout)
            for page in parsed.pages
        }
        if set(pages) <= set(texts):
            return {number: texts[number] for number in pages}
        ordered = (texts[number] for number in sorted(texts))
        return dict(zip(sorted(pages), ordered))
