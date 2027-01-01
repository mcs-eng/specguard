"""Deterministic verification gate for cited quotes.

VERIFICATION CONTRACT

1. Extraction. The gate extracts the text of the cited page with PyMuPDF
   (pinned version). It reads that page and no other page.
2. Normalization. The gate normalizes the quote and the page text with the same
   steps, in this order:
   a. Unicode NFKC normalization.
   b. Rejoin a word broken by a soft hyphen: where a soft hyphen (U+00AD) sits
      between two letters, remove it together with any whitespace that follows
      it. Next to a digit, this step leaves the soft hyphen for step c.
   c. Remove every remaining soft hyphen, leaving the surrounding whitespace
      alone. Thus ``1<U+00AD>2`` becomes ``12``, while a line break after
      that soft hyphen leaves the digits separated as ``1 2`` after step e.
   d. Casefold.
   e. Collapse every run of whitespace to a single space.
   f. Strip leading and trailing whitespace.
3. Match. The claim verifies only if the normalized quote is a contiguous
   substring of the normalized text of the cited page, and the substring sits
   on token boundaries: the match may not begin or end in the middle of a word
   or a number. In particular:
   a. A digit at the edge of the quote may not touch ``.``, ``,``, ``/``,
      ``+``, ``±``, a hyphen or a minus sign, so a claim quoting ``5 A``
      cannot ride on the page text ``0.5 A``.
   b. Any other dash belongs to the number only as a range (``3–5``,
      ``$3–$5``, ``5%–10%``) or as a sign with a space, an opening bracket or
      nothing before it (``–5 C``). In ``PART 1—GENERAL`` and
      ``strength—4000 psi`` it is punctuation.
   c. When the edge of the quote is not a digit, a point, comma or slash is a
      separator only between two digits. ``pressure is 5.`` cannot ride on
      ``pressure is 5.5 psi``, and ``ten days.`` does match ``ten days.2``.
      The point of ``.5`` and the sign of ``−.5`` stay with the number.
   d. An apostrophe or underscore is a separator only before a group of
      exactly three digits (``1'500``), so ``3'`` can be quoted from ``3'6"``.
   e. A quote may leave off a currency or percent sign, but not a minus sign
      in front of the amount. Combining marks belong to the word.
   There is no fuzzy matching, no edit distance,
   and no cross-page search.
4. A miss is a rejection, always. Every rejection carries a machine-readable
   reason: ``page_out_of_range`` or ``quote_not_found_on_cited_page``.

Uncited claims are blocked from the ledger.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from specguard.models import DocumentRecord, RejectionReason

SOFT_HYPHEN = "\u00ad"

#: A soft hyphen joins a word across a line break only between two letters.
#: ``[^\W\d_]`` is "letter": word character, but not a digit and not underscore.
_SOFT_HYPHEN_WORD_JOIN = re.compile(r"(?<=[^\W\d_])" + SOFT_HYPHEN + r"\s*(?=[^\W\d_])")
_WHITESPACE_RUN = re.compile(r"\s+")

#: A digit at the edge of a quote may not touch one of these, whatever lies beyond it.
_NUMBER_BINDING = frozenset(".,-+/±⁄−")
_DECIMAL_SEPARATORS = frozenset(".,٫")
#: These join two digits into one number.
_DIGIT_JOINERS = _DECIMAL_SEPARATORS | frozenset("/⁄٬")
#: These join digits only as a thousands mark (1'500). An apostrophe also denotes feet (3'6").
_GROUP_MARKS = frozenset("'’_")
_PERCENT_SIGNS = frozenset("%‰‱٪")
#: Always a sign when it leads a number. Any other dash can also be punctuation.
_PLAIN_SIGNS = frozenset("+±-−")
_EM_DASHES = frozenset("—―")
_OPENERS = frozenset("([{<>=≤≥≈~/")
_QUOTE_MARKS = frozenset("\"'“‘")
_THOUSANDS_GROUP = re.compile(r"\d{3}(?!\d)")
_NUMBER = re.compile(r"[.,٫]?\d(?:[\d.,٫٬]*\d)?")
_PRICE_BEFORE = re.compile(r"([^\w\s])\d(?:[\d.,٫٬]*\d)?$")


class VerificationResult(BaseModel):
    """Outcome of one call to :func:`verify_quote`."""

    model_config = ConfigDict(frozen=True)

    verified: bool = Field(description="True only if the gate found the quote on the cited page.")
    pdf_path: str = Field(description="Path of the document the gate read.")
    page_number: int = Field(description="One-based page number the gate was asked to read.")
    page_count: int = Field(ge=0, description="Number of pages in the document.")
    rejection_reason: RejectionReason | None = Field(
        default=None, description="Machine-readable reason for a rejection; None when verified."
    )
    normalized_quote: str = Field(
        default="", description="The quote after normalization, for agent retry feedback."
    )


def normalize(text: str) -> str:
    """Normalize text by the contract steps in :mod:`specguard.gate`.

    The same function normalizes both the quote and the page text. Any change
    here changes the contract.
    """
    text = unicodedata.normalize("NFKC", text)
    text = _SOFT_HYPHEN_WORD_JOIN.sub("", text)
    text = text.replace(SOFT_HYPHEN, "")
    text = text.casefold()
    text = _WHITESPACE_RUN.sub(" ", text)
    return text.strip()


def _word_character(char: str) -> bool:
    # Casefold can introduce a combining mark, e.g. the dot in İ.
    return char.isalnum() or unicodedata.category(char).startswith("M")


def _is_sign(char: str) -> bool:
    # Python 3.12's Unicode tables predate the Garay hyphen (U+10D6E).
    return char in "+±−\U00010d6e" or unicodedata.category(char) == "Pd"


def _is_currency(char: str) -> bool:
    return unicodedata.category(char) == "Sc"


def _leads(page: str, at: int) -> bool:
    """True if nothing before ``at`` makes the sign or point there punctuation or a range."""
    before, earlier = page[at - 1 : at], page[max(0, at - 2) : max(0, at - 1)]
    if not before or before.isspace() or before in _OPENERS:
        return True
    if _is_currency(before):
        return not earlier.isdigit()
    return before in _QUOTE_MARKS and (not earlier or earlier.isspace() or earlier in _OPENERS)


def _is_range(page: str, at: int) -> bool:
    """True if the sign or dash at ``at`` joins two numbers, as in 3–5, $3–$5 and 5%–10%."""
    before, after = page[at - 1], page[at + 1]
    if before.isdigit() and _NUMBER.match(page, at + 1):
        return True
    if page[at] in "+±" or page[at] in _EM_DASHES:
        return False
    if before in _PERCENT_SIGNS or _is_currency(before):
        far = _NUMBER.match(page, at + 1)
        if far is None or not page[max(0, at - 2)].isdigit():
            return False
        return page[far.end() : far.end() + 1] == before
    if before.isdigit() and _is_currency(after) and _NUMBER.match(page, at + 2):
        near = _PRICE_BEFORE.search(page, max(0, at - 32), at)
        return near is not None and near[1] == after
    return False


def _joins_a_number(page: str, at: int) -> bool:
    """True if the character at ``at`` has a part of one number, or of one range, on each side."""
    if at <= 0 or at >= len(page) - 1:
        return False
    char, before, after = page[at], page[at - 1], page[at + 1]
    if char in _DIGIT_JOINERS:
        return before.isdigit() and after.isdigit()
    if char in _GROUP_MARKS:
        return before.isdigit() and _THOUSANDS_GROUP.match(page, at + 1) is not None
    return _is_sign(char) and _is_range(page, at)


def _cuts_a_token(page: str, cut: int, *, at_start: bool) -> bool:
    """True if a quote edge at ``cut`` splits a word or a number on the page."""
    if cut == 0 or cut == len(page):
        return False
    left, right = page[cut - 1], page[cut]
    if _word_character(left) and _word_character(right):
        return True
    edge, neighbour = (right, left) if at_start else (left, right)
    if edge.isdigit() and neighbour in _NUMBER_BINDING:
        return True
    if _joins_a_number(page, cut) or _joins_a_number(page, cut - 1):
        return True
    # Dropping the unit sign of 5%–10% does not turn the range into a 5.
    unit_follows = right in _PERCENT_SIGNS or _is_currency(right)
    if left.isdigit() and unit_follows and _joins_a_number(page, cut + 1):
        return True
    after_point = left in _DECIMAL_SEPARATORS and right.isdigit()
    if after_point and (_leads(page, cut - 1) or _is_sign(page[cut - 2])):
        return True  # the quote splits .5 after its point

    # A quote may drop a currency symbol, but not the sign or range dash in front of it.
    sign = cut - 1
    if _is_currency(left) and cut > 1:
        sign = cut - 2
        if _joins_a_number(page, sign):
            return True
    if _is_sign(page[sign]) and _leads(page, sign):
        number = cut + 1 if _is_currency(right) else cut
        # A quote that ends on a dash still shows it, and the dash may be punctuation.
        return (at_start or page[sign] in _PLAIN_SIGNS) and _NUMBER.match(page, number) is not None
    return False


def _sits_on_token_boundaries(haystack: str, needle: str, start: int) -> bool:
    """True if the match at ``start`` does not cut a word or a number in half."""
    return not _cuts_a_token(haystack, start, at_start=True) and not _cuts_a_token(
        haystack, start + len(needle), at_start=False
    )


def find_on_boundaries(haystack: str, needle: str) -> int:
    """Return the offset of the first occurrence of ``needle`` on token boundaries.

    Both arguments must already be normalized. Every occurrence is checked, not
    only the first: an occurrence that cuts a number in half does not hide a
    later occurrence that does not. Returns ``-1`` when no occurrence qualifies
    and for an empty ``needle``.
    """
    if not needle:
        return -1
    start = haystack.find(needle)
    while start != -1:
        if _sits_on_token_boundaries(haystack, needle, start):
            return start
        start = haystack.find(needle, start + 1)
    return -1


def contains_on_boundaries(haystack: str, needle: str) -> bool:
    """True if ``needle`` occurs in ``haystack`` on token boundaries."""
    return find_on_boundaries(haystack, needle) != -1


def extract_page_text(pdf_path: str | Path, page_number: int) -> str:
    """Return the raw text of a one-based page number.

    Raises ``IndexError`` if the page number is outside the document.
    """
    with pymupdf.open(str(pdf_path)) as document:
        return extract_open_page_text(document, page_number)


def extract_open_page_text(document: pymupdf.Document, page_number: int) -> str:
    """Read a one-based page number and leave the document open for its caller."""
    if page_number < 1 or page_number > document.page_count:
        raise IndexError(f"page {page_number} is outside a {document.page_count}-page document")
    return document[page_number - 1].get_text()


def verify_quote(quote: str, page_number: int, pdf_path: str | Path) -> VerificationResult:
    """Verify that ``quote`` appears on page ``page_number`` of ``pdf_path``.

    The gate follows the verification contract in the module docstring. It
    reads the cited page only. A miss is a rejection, always.
    """
    path_text = str(pdf_path)
    with pymupdf.open(path_text) as document:
        page_count = document.page_count
        if page_number < 1 or page_number > page_count:
            return VerificationResult(
                verified=False,
                pdf_path=path_text,
                page_number=page_number,
                page_count=page_count,
                rejection_reason=RejectionReason.PAGE_OUT_OF_RANGE,
                normalized_quote=normalize(quote),
            )
        page_text = document[page_number - 1].get_text()

    normalized_quote = normalize(quote)
    normalized_page = normalize(page_text)

    found = contains_on_boundaries(normalized_page, normalized_quote)
    return VerificationResult(
        verified=found,
        pdf_path=path_text,
        page_number=page_number,
        page_count=page_count,
        rejection_reason=None if found else RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE,
        normalized_quote=normalized_quote,
    )


def build_document_record(pdf_path: str | Path) -> DocumentRecord:
    """Record chain-of-custody metadata for a document.

    The SHA-256 records which byte stream was read. It is provenance metadata
    only and no part of the verification gate reads it.
    """
    path = Path(pdf_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pymupdf.open(str(path)) as document:
        page_count = document.page_count
    return DocumentRecord(path=str(path), sha256=digest, page_count=page_count)
