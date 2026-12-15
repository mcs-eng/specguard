"""Deterministic verification gate for cited quotes.

VERIFICATION CONTRACT

1. Extraction. The gate extracts the text of the cited page with PyMuPDF
   (pinned version). It reads that page and no other page.
2. Normalization. The gate normalizes the quote and the page text with the same
   steps, in this order:
   a. Unicode NFKC normalization.
   b. Rejoin a word broken by a soft hyphen: where a soft hyphen (U+00AD) sits
      between two letters, remove it together with any whitespace that follows
      it. A soft hyphen next to a digit never joins, so ``1<U+00AD>2`` stays
      two tokens and does not become ``12``.
   c. Remove every remaining soft hyphen, leaving the surrounding whitespace
      alone.
   d. Casefold.
   e. Collapse every run of whitespace to a single space.
   f. Strip leading and trailing whitespace.
3. Match. The claim verifies only if the normalized quote is a contiguous
   substring of the normalized text of the cited page, and the substring sits
   on token boundaries: the match may not begin or end in the middle of a word
   or a number. A digit at the edge of the quote may not sit against a
   character that binds to a number either, so a claim quoting ``5 A`` cannot
   ride on the page text ``0.5 A``. Every dash (Unicode category Pd) and the
   minus sign bind to a number as the hyphen does, so ``5 C`` cannot ride on
   ``–5 C`` and ``5 in`` cannot ride on ``3–5 in``. An edge character that binds to a number,
   with a digit on the quote side and a digit on the page side, sits inside a
   number too, so a claim quoting ``pressure is 5.`` cannot ride on the page
   text ``pressure is 5.5 psi``. A quote that starts with a number (a digit,
   or one or two marks such as a sign, a dash, or a decimal point and then a
   digit, or a sign or dash and one space before those) may start only at the
   start of the page, right after ``(``, ``[``, or ``{``, or right after a
   space. Anything else before it on the page, such as a digit, a decimal or
   thousands separator, a sign, a dash, a letter, or a glyph the extractor
   could not map, is part of the same number or word, so ``.5 C`` cannot ride
   on ``–.5 C``, ``-5 C`` cannot ride on ``-10–-5 C``, and ``500 lb`` cannot
   ride on ``12'500 lb``. The space does not count when it only separates the
   number from its own sign or range dash: a spaced range is one range, so
   ``5 in`` cannot ride on ``3 – 5 in``, ``–5 in`` cannot ride on
   ``3 –5 in``, and ``5 C`` cannot ride on ``Temp - 5 C``; the quote must
   start at the range's first number or at the sign. The end of a quote that
   ends with a number is the mirror: the page may continue only with the end
   of the page, ``)``, ``]``, or ``}``, a space, or sentence punctuation
   (``.`` ``,`` ``;`` ``:`` ``!`` ``?``) that no digit follows, and the space
   does not count when a sign or range dash and a number follow it, so
   ``Range 3`` cannot ride on ``Range 3 –5 in``. A quote that ends on a digit
   still may not stop right before a decimal point or comma, as above. These
   rules only add refusals to the ones before them. There is no fuzzy
   matching, no edit distance, and no cross-page search.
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

#: Every character in Unicode category Pd (dash punctuation; 26 characters in
#: Unicode 15.0, the database of Python 3.12). NFKC folds U+2011 to U+2010,
#: U+FE31 and U+FE58 to U+2014, U+FE32 to U+2013, and U+FE63 and U+FF0D to
#: ``-``; each result is also in this list, so the rule holds before and after
#: normalization.
_DASHES = (
    "\u002d\u058a\u05be\u1400\u1806\u2010\u2011\u2012\u2013\u2014\u2015\u2e17\u2e1a"
    "\u2e3a\u2e3b\u2e40\u2e5d\u301c\u3030\u30a0\ufe31\ufe32\ufe58\ufe63\uff0d\U00010ead"
)

#: Characters that bind to a digit and so must not sit against a quote edge
#: that is itself a digit. Without these, the page text ``0.5 A`` would satisfy
#: a claim quoting ``5 A``, and ``-5 kPa`` would satisfy ``5 kPa``. Every dash
#: binds exactly as the ASCII hyphen does, so ``3–5 in`` (en dash) does not
#: satisfy ``5 in`` and ``–5 C`` does not satisfy ``5 C``. The minus sign
#: U+2212 binds too; NFKC turns a superscript or subscript minus into it.
_NUMBER_BINDING = frozenset(".,+/±⁄−" + _DASHES)

#: A sign or a dash: a character that can stand directly before a number as
#: its sign or as the dash of a range. It is used only to read the shape of a
#: quote's edge and of the page beside it; what may sit against a numeric edge
#: is the allowlist below, not this set.
_SIGNS = frozenset("+±∓−\u02d7\u2796" + _DASHES)
_SIGN_CLASS = "".join(re.escape(sign) for sign in sorted(_SIGNS))

#: A quote starts with a number when it opens with a digit; with one or two
#: punctuation or symbol characters and then a digit (``.5``, ``-5``, ``-.5``,
#: ``/5``, ``(5``); or with a sign or dash and one space before either of those
#: (``- 5``).
_NUMERIC_HEAD = re.compile(rf"(?:[{_SIGN_CLASS}] )?[^\w\s]{{0,2}}\d")

#: A quote ends with a number when it closes with a digit; with a digit and
#: then one or two punctuation or symbol characters (``5.``, ``5%``, ``3-``);
#: or with a digit, one space, and a sign or dash (``3 -``).
_NUMERIC_TAIL = re.compile(rf"\d(?:[^\w\s]{{0,2}}| [{_SIGN_CLASS}])\Z")

#: Besides a space and the start of the page, the only characters a numeric
#: quote start may follow.
_OPENING_BRACKETS = frozenset("([{")

#: Besides a space and the end of the page, the only characters a numeric
#: quote end may precede without condition.
_CLOSING_BRACKETS = frozenset(")]}")

#: Sentence punctuation a numeric quote end may precede when no digit follows
#: it. The token rule above still refuses a quote that ends on a digit right
#: before ``.`` or ``,``.
_SENTENCE_PUNCTUATION = frozenset(".,;:!?")

#: The page continues with a number: the shape of ``_NUMERIC_HEAD`` without its
#: leading sign, after an optional space.
_NUMBER_FOLLOWS = re.compile(r" ?[^\w\s]{0,2}\d")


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


def _cuts_a_token(edge: str, inner: str, neighbour: str) -> bool:
    """True if ``neighbour`` continues the token that ``edge`` belongs to.

    ``edge`` is the quote's first or last character, ``inner`` is the quote
    character next to it (empty for a one-character quote), and ``neighbour``
    is the page character just outside the match.

    An alphanumeric edge may not sit against another alphanumeric character.
    A digit edge additionally may not sit against a character that binds to a
    number, so a quote of ``5 A`` cannot ride on the page text ``0.5 A``.
    A number-binding edge with a digit on each side of it is inside a number,
    so a quote ending ``5.`` cannot ride on the page text ``5.5 psi``, and a
    quote starting ``.5`` cannot ride on ``15.5 psi``. A sentence-final
    ``5.`` followed by a space still matches.
    """
    if edge.isalnum():
        if neighbour.isalnum():
            return True
        return edge.isdigit() and neighbour in _NUMBER_BINDING
    return edge in _NUMBER_BINDING and inner.isdigit() and neighbour.isdigit()


def _sits_on_token_boundaries(haystack: str, needle: str, start: int) -> bool:
    """True if the match at ``start`` does not cut a word or a number in half."""
    end = start + len(needle)
    if start > 0 and _cuts_a_token(needle[0], needle[1:2], haystack[start - 1]):
        return False
    if end < len(haystack) and _cuts_a_token(needle[-1], needle[-2:-1], haystack[end]):
        return False
    if _NUMERIC_HEAD.match(needle) and not _numeric_start_is_allowed(haystack, needle, start):
        return False
    if _NUMERIC_TAIL.search(needle) and not _numeric_end_is_allowed(haystack, needle, end):
        return False
    return True


def _numeric_start_is_allowed(haystack: str, needle: str, start: int) -> bool:
    """True if a quote that starts with a number may start at ``start``.

    It may start at the start of the page, right after an opening bracket, or
    right after a space. Any other character before it is part of the same
    number or word: a digit, a decimal or thousands separator, a sign, a dash,
    a letter, or a glyph the extractor could not map. The space does not count
    when it only separates the number from its own sign or range dash: the
    page ``- 5`` or ``3 - 5`` before a quote of ``5``, and the page ``3 -5``
    before a quote of ``-5``. A spaced range is one range, so a quote must
    start at its first number.
    """
    if start == 0:
        return True
    before = haystack[start - 1]
    if before in _OPENING_BRACKETS:
        return True
    if not before.isspace():
        return False
    if start < 2:
        return True
    two_back = haystack[start - 2]
    if needle[0] in _SIGNS:
        return not (two_back.isdigit() or two_back in _SIGNS)
    return two_back not in _SIGNS


def _numeric_end_is_allowed(haystack: str, needle: str, end: int) -> bool:
    """True if a quote that ends with a number may end at ``end``.

    The mirror of :func:`_numeric_start_is_allowed`. The page may continue
    with its end, a closing bracket, a space, or sentence punctuation that no
    digit follows. Anything else continues the number or word. The space does
    not count when a sign or range dash and then a number follow it
    (``3`` before ``- 5`` or ``-5``), or when the quote ends on a sign or dash
    and a number follows the space (``3 -`` before ``5``).
    """
    if end == len(haystack):
        return True
    after = haystack[end]
    if after in _CLOSING_BRACKETS:
        return True
    if after in _SENTENCE_PUNCTUATION:
        return not haystack[end + 1 : end + 2].isdigit()
    if not after.isspace():
        return False
    rest = haystack[end + 1 :]
    if needle[-1] in _SIGNS:
        return _NUMBER_FOLLOWS.match(rest) is None
    return not (rest[:1] in _SIGNS and _NUMBER_FOLLOWS.match(rest[1:]) is not None)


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
