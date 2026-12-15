"""Known-good and known-bad cases for the verification gate.

The gate drives nothing until every case here passes. Each known-good case
names the one normalization step it exercises. Each known-bad case names the
rejection reason it demands.
"""

from __future__ import annotations

import hashlib
import sys
import unicodedata
from pathlib import Path

import pytest

from specguard.gate import build_document_record, extract_page_text, normalize, verify_quote
from specguard.models import RejectionReason
from tests.fixtures_pdf import (
    FI_LIGATURE,
    NO_BREAK_SPACE,
    SOFT_HYPHEN,
    write_image_only_pdf,
    write_pdf,
    write_pdf_with_hidden_text,
)

# --- known-good: these MUST verify ------------------------------------------

EXACT_QUOTE = "Receptacles shall be specification grade, rated 20 amperes at 125 volts."


def test_exact_quote_verifies(spec_pdf: Path) -> None:
    result = verify_quote(EXACT_QUOTE, 1, spec_pdf)
    assert result.verified is True
    assert result.rejection_reason is None


def test_case_only_difference_verifies(spec_pdf: Path) -> None:
    result = verify_quote(EXACT_QUOTE.upper(), 1, spec_pdf)
    assert result.verified is True


def test_case_only_difference_lowercase_verifies(spec_pdf: Path) -> None:
    result = verify_quote(EXACT_QUOTE.lower(), 1, spec_pdf)
    assert result.verified is True


def test_whitespace_difference_verifies(spec_pdf: Path) -> None:
    """Runs of spaces and tabs in the quote collapse to one space."""
    quote = "Receptacles   shall\tbe  specification grade"
    assert verify_quote(quote, 1, spec_pdf).verified is True


def test_line_break_difference_verifies(spec_pdf: Path) -> None:
    """The quote spans a line break on the cited page."""
    quote = "smooth thermoplastic in a color selected by the Architect."
    assert verify_quote(quote, 1, spec_pdf).verified is True


def test_line_break_inside_the_quote_verifies(spec_pdf: Path) -> None:
    """The quote itself carries a line break the page does not."""
    quote = "specification grade,\nrated 20 amperes"
    assert verify_quote(quote, 1, spec_pdf).verified is True


def test_soft_hyphen_line_break_verifies(spec_pdf: Path) -> None:
    """The page splits the word transformer across a soft-hyphen line break."""
    quote = "Northgate Civic Annex transformer room ambient of 40 degrees Celsius."
    result = verify_quote(quote, 2, spec_pdf)
    assert result.verified is True, result.rejection_reason


def test_nfkc_ligature_verifies(spec_pdf: Path) -> None:
    """The page carries an fi ligature; the quote carries the two plain letters."""
    assert verify_quote("The fixture schedule lists", 2, spec_pdf).verified is True


def test_nfkc_no_break_space_verifies(spec_pdf: Path) -> None:
    """The page carries a no-break space; the quote carries a plain space."""
    assert verify_quote("a 30 ampere branch circuit", 2, spec_pdf).verified is True


def test_nfkc_characters_in_the_quote_verify(spec_pdf: Path) -> None:
    """The quote carries the ligature and the no-break space; the match holds."""
    quote = "The " + FI_LIGATURE + "xture schedule lists a 30" + NO_BREAK_SPACE + "ampere"
    assert verify_quote(quote, 2, spec_pdf).verified is True


def test_quote_spanning_a_line_break_on_page_two_verifies(spec_pdf: Path) -> None:
    assert verify_quote("a 30 ampere branch circuit for the unit heater.", 2, spec_pdf).verified


@pytest.mark.parametrize(
    ("cited_page", "quote"),
    [
        (1, "SECTION 26 27 26 - WIRING DEVICES"),
        (2, "Panelboard MDP-2 shall be rated 208 volts"),
        (3, "Grounding conductors shall be sized in accordance with"),
        (4, "The Contractor shall submit certified test reports"),
    ],
)
def test_every_page_has_a_verifying_quote(spec_pdf: Path, cited_page: int, quote: str) -> None:
    """Each page must carry at least one positive case.

    Codex found that without a positive on pages 3 and 4, the mutation
    ``document[min(page_number - 1, 1)]`` — read page 2 for every later
    citation — passed the entire suite.
    """
    assert verify_quote(quote, cited_page, spec_pdf).verified is True


# --- known-bad: these MUST reject -------------------------------------------


def test_absent_quote_rejects(spec_pdf: Path) -> None:
    result = verify_quote("Conduit shall be galvanized rigid steel throughout.", 1, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_quote_on_a_different_page_rejects(spec_pdf: Path) -> None:
    """The quote is real, but it lives on page 1 and the claim cites page 2."""
    quote = "Device plates shall be smooth thermoplastic"
    assert verify_quote(quote, 1, spec_pdf).verified is True
    result = verify_quote(quote, 2, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_quote_spanning_two_pages_rejects(spec_pdf: Path) -> None:
    """Half the quote is the tail of page 3 and half is the head of page 4."""
    quote = "sized in accordance with Table 4 of this Section"
    for cited_page in (3, 4):
        result = verify_quote(quote, cited_page, spec_pdf)
        assert result.verified is False, cited_page
        assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_one_digit_changed_rejects(spec_pdf: Path) -> None:
    """The page says 208 volts; the claim quotes 209 volts."""
    assert verify_quote("rated 208 volts, three phase", 2, spec_pdf).verified is True
    result = verify_quote("rated 209 volts, three phase", 2, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_unit_changed_rejects(spec_pdf: Path) -> None:
    """The page says 15 kV; the claim quotes 15 V."""
    assert verify_quote("rated 15 kV with shielded conductors", 2, spec_pdf).verified is True
    result = verify_quote("rated 15 V with shielded conductors", 2, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


@pytest.mark.parametrize("cited_page", [5, 9, 1000])
def test_page_number_past_the_end_rejects(spec_pdf: Path, cited_page: int) -> None:
    result = verify_quote(EXACT_QUOTE, cited_page, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.PAGE_OUT_OF_RANGE
    assert result.page_count == 4


@pytest.mark.parametrize("cited_page", [0, -1])
def test_page_number_below_one_rejects(spec_pdf: Path, cited_page: int) -> None:
    result = verify_quote(EXACT_QUOTE, cited_page, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.PAGE_OUT_OF_RANGE


@pytest.mark.parametrize("quote", ["", "   ", "\n\t"])
def test_empty_quote_rejects(spec_pdf: Path, quote: str) -> None:
    """An empty quote is not evidence, even though it is a substring of anything."""
    result = verify_quote(quote, 1, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_visible_hyphen_is_not_a_soft_hyphen(spec_pdf: Path) -> None:
    """The contract strips U+00AD only. A printed hyphen stays in the text."""
    result = verify_quote("Panelboard MDP2", 2, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE
    assert verify_quote("Panelboard MDP-2", 2, spec_pdf).verified is True


def test_match_may_not_start_inside_a_number(spec_pdf: Path) -> None:
    """The page says 15 kV. A claim quoting 5 kV must not ride on that 5."""
    assert verify_quote("15 kV with shielded conductors", 2, spec_pdf).verified is True
    result = verify_quote("5 kV with shielded conductors", 2, spec_pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_match_may_not_start_inside_a_word(spec_pdf: Path) -> None:
    """The page says Panelboard. A claim quoting board must not ride on it."""
    assert verify_quote("board MDP-2 shall be rated", 2, spec_pdf).verified is False


def test_match_may_not_end_inside_a_word(spec_pdf: Path) -> None:
    """The page says Receptacles. A claim quoting Receptacle must not match."""
    assert verify_quote("Receptacle", 1, spec_pdf).verified is False
    assert verify_quote("Receptacles", 1, spec_pdf).verified is True


def test_boundary_rule_allows_punctuation_edges(spec_pdf: Path) -> None:
    """A quote whose edge is punctuation needs no alphanumeric boundary."""
    assert verify_quote(", rated 20 amperes", 1, spec_pdf).verified is True


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("breaker rated 0.5 A minimum", "5 A minimum"),
        ("pressure of -5 kPa at inlet", "5 kPa at inlet"),
        ("tolerance of ±5% allowed", "5% allowed"),
        ("feeder 12,500 kcmil", "500 kcmil"),
        ("model AHU-1 unit", "1 unit"),
    ],
)
def test_match_may_not_start_against_a_number_binding_character(
    page: str, quote: str, tmp_path: Path
) -> None:
    """A digit edge may not sit against a decimal point, a sign, or a separator.

    Codex found this: the earlier rule required only an alphanumeric boundary,
    so ``0.5 A`` satisfied a claim quoting ``5 A`` because ``.`` is not
    alphanumeric.
    """
    pdf = write_pdf(tmp_path / "numbers.pdf", [[page]])
    result = verify_quote(quote, 1, pdf)
    assert result.verified is False, quote
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Rated working pressure is 5.5 psi", "Rated working pressure is 5."),
        ("Max load 15,000 lb", "Max load 15,"),
        ("see section 3.2.1", "see section 3."),
        ("rated 15.5 psi", ".5 psi"),
        ("rated 12,500 kcmil", ",500 kcmil"),
    ],
)
def test_a_number_binding_edge_may_not_cut_a_number(page: str, quote: str, tmp_path: Path) -> None:
    """A quote may not end or start on a decimal point or separator inside a number.

    The quote ``Rated working pressure is 5.`` stops in the middle of ``5.5``.
    The same quote without its trailing ``.`` was already refused; the edge
    punctuation used to skip the boundary check.
    """
    pdf = write_pdf(tmp_path / "numbers.pdf", [[page]])
    result = verify_quote(quote, 1, pdf)
    assert result.verified is False, quote
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("The pressure is 5. Then stop.", "The pressure is 5."),
        ("Rated 5, 10, or 15 amperes.", "Rated 5,"),
        ("Set to 1.5 bar. 2 units.", ". 2 units"),
        ("Rated working pressure is 5.5 psi", "Rated working pressure is 5.5"),
    ],
)
def test_a_number_binding_edge_outside_a_number_still_verifies(
    page: str, quote: str, tmp_path: Path
) -> None:
    """A sentence-final ``5.`` or a list ``5,`` is not inside a longer number."""
    pdf = write_pdf(tmp_path / "numbers.pdf", [[page]])
    assert verify_quote(quote, 1, pdf).verified is True, quote


def test_match_may_not_start_against_a_unicode_minus() -> None:
    """A Unicode minus must bind to the following numeric token too."""
    from specguard.gate import contains_on_boundaries

    assert (
        contains_on_boundaries(
            normalize("pressure of −5 kPa at inlet"),
            normalize("5 kPa at inlet"),
        )
        is False
    )


#: Every character in Unicode category Pd (dash punctuation), read from the
#: running interpreter's Unicode database, plus the minus sign. The rule under
#: test: each of them binds a number to its neighbour exactly as ``-`` does.
UNICODE_DASHES = sorted(
    {chr(code) for code in range(sys.maxunicode + 1) if unicodedata.category(chr(code)) == "Pd"}
    | {"\u2212"}
)

#: The number-binding set before every dash was added, for the replay test.
ASCII_ERA_NUMBER_BINDING = frozenset(".,-+/\u00b1\u2044\u2212")


def test_every_unicode_dash_binds_to_a_number_before_and_after_normalization() -> None:
    """The set holds each Pd character and whatever NFKC turns that character into.

    NFKC runs before the boundary test, so a dash it folds (U+2011 to U+2010,
    U+FE58 to U+2014, U+FF0D to ``-``) must land on a member as well.
    """
    from specguard.gate import _NUMBER_BINDING

    assert len(UNICODE_DASHES) >= 27
    for dash in UNICODE_DASHES:
        assert dash in _NUMBER_BINDING, f"U+{ord(dash):04X}"
        assert normalize(dash) in _NUMBER_BINDING, f"U+{ord(dash):04X}"
    assert ASCII_ERA_NUMBER_BINDING <= _NUMBER_BINDING


@pytest.mark.parametrize("dash", UNICODE_DASHES, ids=lambda dash: f"U+{ord(dash):04X}")
def test_a_unicode_dash_binds_as_a_sign_and_as_a_range(dash: str) -> None:
    """``5 C`` may not ride on ``-5 C`` or ``3-5 C`` written with any dash."""
    from specguard.gate import contains_on_boundaries

    sign_page = normalize(f"Supply air temp {dash}5 C minimum")
    range_page = normalize(f"Slab depth 3{dash}5 in at the pit")
    assert contains_on_boundaries(sign_page, normalize("5 C minimum")) is False
    assert contains_on_boundaries(range_page, normalize("5 in at the pit")) is False
    assert contains_on_boundaries(range_page, normalize("Slab depth 3")) is False
    assert contains_on_boundaries(range_page, normalize(f"{dash}5 in at the pit")) is False
    assert contains_on_boundaries(range_page, normalize(f"Slab depth 3{dash}")) is False
    # A quote that carries the dash and the whole number still verifies.
    assert contains_on_boundaries(sign_page, normalize(f"temp {dash}5 C minimum")) is True
    assert contains_on_boundaries(sign_page, normalize(f"{dash}5 C")) is True
    assert contains_on_boundaries(range_page, normalize(f"3{dash}5 in")) is True


@pytest.mark.parametrize("dash", UNICODE_DASHES, ids=lambda dash: f"U+{ord(dash):04X}")
def test_a_unicode_dash_leaves_a_hyphenated_word_as_it_was(dash: str) -> None:
    """Only a digit edge binds: ``rated`` still verifies against ``fire-rated``."""
    from specguard.gate import contains_on_boundaries

    page = normalize(f"Doors shall be fire{dash}rated for 90 minutes")
    assert contains_on_boundaries(page, normalize("rated for 90 minutes")) is True
    assert contains_on_boundaries(page, normalize("Doors shall be fire")) is True
    assert contains_on_boundaries(page, normalize(f"fire{dash}rated")) is True


@pytest.mark.parametrize("dash", UNICODE_DASHES, ids=lambda dash: f"U+{ord(dash):04X}")
def test_a_unicode_dash_gives_the_ascii_hyphen_verdict_for_every_quote(dash: str) -> None:
    """Every substring of these pages gets the same verdict with ``-`` and with ``dash``."""
    from specguard.gate import contains_on_boundaries

    pages = [
        "Temp -5 C; range 3-5 in; AHU-1 unit; NEMA Type 1-general; fire-rated 2-hour",
        "-10 to -2 kPa, 12-24 VDC, Model X-200-B, 4-wire",
    ]
    for page in pages:
        dashed_page = normalize(page.replace("-", dash))
        ascii_page = normalize(page)
        for start in range(len(page)):
            for end in range(start + 1, min(len(page), start + 14) + 1):
                quote = page[start:end]
                if not quote.strip():
                    continue
                expected = contains_on_boundaries(ascii_page, normalize(quote))
                got = contains_on_boundaries(dashed_page, normalize(quote.replace("-", dash)))
                assert got is expected, (page, quote)


def _token_rule_accepts(page: str, quote: str) -> bool:
    """The match rule as it stood before the numeric edge rule: the token rule alone."""
    from specguard import gate

    if not quote:
        return False
    start = page.find(quote)
    while start != -1:
        end = start + len(quote)
        if not (start > 0 and gate._cuts_a_token(quote[0], quote[1:2], page[start - 1])) and not (
            end < len(page) and gate._cuts_a_token(quote[-1], quote[-2:-1], page[end])
        ):
            return True
        start = page.find(quote, start + 1)
    return False


def test_adding_the_dashes_never_accepts_a_quote_the_old_set_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay random numeric text through the old set and the new one.

    Membership in the set is the only thing the token rule asks of it, and
    the new set contains the old one, so a verdict may only go from accepted to
    refused. This checks that on seeded random pages, and that the sample does
    reach a quote the old set accepted and the new one refuses. It asks the
    token rule alone, because the numeric edge rule that runs after it now
    refuses most of these quotes on its own.
    """
    import random

    from specguard import gate

    new_binding = gate._NUMBER_BINDING
    alphabet = list("0123456789 .,+/") + ["a", "C", "in"] + UNICODE_DASHES
    rng = random.Random(20261215)
    tightened = 0
    for _ in range(300):
        page = normalize("".join(rng.choice(alphabet) for _ in range(rng.randint(4, 24))))
        for _ in range(20):
            start = rng.randrange(len(page) + 1)
            end = rng.randrange(start, len(page) + 1)
            quote = page[start:end]
            monkeypatch.setattr(gate, "_NUMBER_BINDING", ASCII_ERA_NUMBER_BINDING)
            old = _token_rule_accepts(page, quote)
            monkeypatch.setattr(gate, "_NUMBER_BINDING", new_binding)
            new = _token_rule_accepts(page, quote)
            assert old or not new, (page, quote)
            tightened += old and not new
    assert tightened > 0


def test_whole_numbers_still_verify(tmp_path: Path) -> None:
    """The numeric boundary rule must not reject an honest whole-number quote."""
    pdf = write_pdf(tmp_path / "numbers.pdf", [["breaker rated 0.5 A minimum"]])
    assert verify_quote("0.5 A minimum", 1, pdf).verified is True


def test_soft_hyphen_never_joins_digits(tmp_path: Path) -> None:
    """Codex case: NEMA 1 broken by a soft hyphen must not become NEMA 12.

    Type 1 and Type 12 enclosures are materially different equipment.
    """
    pdf = write_pdf(tmp_path / "shy.pdf", [["enclosure NEMA 1" + SOFT_HYPHEN, "2 required here"]])
    assert verify_quote("NEMA 12 required", 1, pdf).verified is False
    assert verify_quote("NEMA 1 2 required here", 1, pdf).verified is True


def test_soft_hyphen_never_erases_a_space_next_to_a_digit(tmp_path: Path) -> None:
    """A quote may not use an invisible character to delete its own space."""
    pdf = write_pdf(tmp_path / "shy.pdf", [["unit AHU1 serves the lab"]])
    assert verify_quote("AHU" + SOFT_HYPHEN + " 1 serves", 1, pdf).verified is False


def test_boundary_rule_checks_every_occurrence() -> None:
    """A bad first occurrence must not hide a good later one."""
    from specguard.gate import contains_on_boundaries

    assert contains_on_boundaries("x208 and 208 volts", "208") is True
    assert contains_on_boundaries("x208 and y208", "208") is False


#: Page text, then a quote that starts or ends inside the page's number: it
#: drops a sign, a decimal point, the start or end of a range, or a separator.
NUMBER_EDGE_CUTS = [
    ("Temp \u2013.5 C", ".5 C"),
    ("Range -10\u2013-5 C", "-5 C"),
    ("Range .3\u2013.5 in", ".5 in"),
    ("Range 3 \u20135 in", "\u20135 in"),
    ("Load 12'500 lb", "500 lb"),
    ("Load 12\u066c500 lb", "500 lb"),
    ("Load 12\u2019500 lb", "500 lb"),
    ("Value 0\u066b5 A", "5 A"),
    ("Value 0\u00b75 A", "5 A"),
    ("Range 3 \u2013 5 in", "5 in"),
    ("Range 3\u2013 5 in", "5 in"),
    ("Range 3 \u2013 5 in", "\u2013 5 in"),
    ("Range -10 \u2013 -5 C", "-5 C"),
    ("Temp - 5 C", "5 C"),
    ("Range 3 \u20135 in", "Range 3"),
    ("Range 3 \u2013 5 in", "Range 3"),
    ("Range 3 \u2013 5 in", "Range 3 \u2013"),
    ("Range 3//5 in", "/5 in"),
    ("Range 3--5 in", "-5 in"),
    ("Unit AHU-1 serves", "-1 serves"),
    ("Ratio 1:5 max", "5 max"),
    ("Ratio 1:5 max", "Ratio 1"),
    ("Tolerance 5%-10% max", "Tolerance 5%"),
    ("Rated \u22645 A", "5 A"),
    ("Temp \u22135 C", "5 C"),
    ("Temp \u27965 C", "5 C"),
    ("Temp \u02d75 C", "5 C"),
    ("Temp \ufffd5 C", "5 C"),
    ("Temp \x005 C", "5 C"),
]


@pytest.mark.parametrize(("page", "quote"), NUMBER_EDGE_CUTS)
def test_a_quote_may_not_start_or_end_inside_a_number(page: str, quote: str) -> None:
    """A numeric quote edge may sit only against a space, a bracket, or the page edge.

    The earlier rule refused a punctuation edge only when the page character
    beside it was a digit, so ``.5 C`` rode on ``Temp -.5 C`` and ``-5 C`` on
    the range ``-10--5 C``. The rule is now an allowlist: anything on the page
    that is not a space, a bracket, sentence punctuation after the number, or
    the page edge is part of the same number or word.
    """
    from specguard.gate import contains_on_boundaries

    assert contains_on_boundaries(normalize(page), normalize(quote)) is False


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Temp \u2013.5 C", "\u2013.5 C"),
        ("Range -10\u2013-5 C", "-10\u2013-5 C"),
        ("Range .3\u2013.5 in", ".3\u2013.5 in"),
        ("Range 3 \u20135 in", "3 \u20135 in"),
        ("Range 3 \u2013 5 in", "Range 3 \u2013 5 in"),
        ("Load 12'500 lb", "12'500 lb"),
        ("Temp - 5 C", "- 5 C"),
        ("Breakers - 20 A minimum", "- 20 A minimum"),
        ("Section 3 - General", "Section 3"),
        ("Section 3 - General", "3 - General"),
        ("Values 3, -5, 7", "-5, 7"),
        ("Supply (5 A) only", "5 A"),
        ("Supply (5 A) only", "(5 A)"),
        ("Pages 1-3: portfolio", "1-3"),
        ("Set to 5; then stop", "Set to 5"),
        ("Rated 5 A", "5 A"),
        ("5 A rated", "5 A"),
    ],
)
def test_a_quote_that_keeps_the_whole_number_still_verifies(page: str, quote: str) -> None:
    """The allowlist leaves a quote that carries its whole number, sign, and range."""
    from specguard.gate import contains_on_boundaries

    assert contains_on_boundaries(normalize(page), normalize(quote)) is True


def test_the_numeric_edge_rule_only_adds_refusals() -> None:
    """A quote the token rule alone refuses stays refused.

    The numeric edge rule runs after the token rule and can only say no, so on
    seeded random pages every accepted quote is also accepted by the token rule
    alone, and the sample reaches quotes only the numeric rule refuses.
    """
    import random

    from specguard import gate

    alphabet = list("0123456789 .,'/:;%()a") + ["C", "in", "\u066c", "\u00b7", "\ufffd"]
    alphabet += UNICODE_DASHES + ["+", "\u00b1", "\u2213"]
    rng = random.Random(20261215)
    tightened = 0
    for _ in range(400):
        page = normalize("".join(rng.choice(alphabet) for _ in range(rng.randint(4, 24))))
        for _ in range(20):
            start = rng.randrange(len(page) + 1)
            end = rng.randrange(start, len(page) + 1)
            quote = page[start:end]
            if not quote:
                continue
            new = gate.contains_on_boundaries(page, quote)
            old = _token_rule_accepts(page, quote)
            assert old or not new, (page, quote)
            tightened += old and not new
    assert tightened > 0


def test_extract_page_text_reads_the_cited_page(spec_pdf: Path) -> None:
    assert "Receptacles" in extract_page_text(spec_pdf, 1)
    assert "Receptacles" not in extract_page_text(spec_pdf, 2)


@pytest.mark.parametrize("cited_page", [0, 5, -1])
def test_extract_page_text_raises_for_a_bad_page(spec_pdf: Path, cited_page: int) -> None:
    with pytest.raises(IndexError):
        extract_page_text(spec_pdf, cited_page)


def test_fixture_font_round_trips_the_special_characters(spec_pdf: Path) -> None:
    """Guard the fixture premise, not only the final match.

    If PyMuPDF ever stops carrying U+00AD or U+FB01 through extraction, the
    soft-hyphen and ligature cases would silently stop testing anything. This
    asserts the raw extracted characters.
    """
    raw = extract_page_text(spec_pdf, 2)
    assert SOFT_HYPHEN in raw
    assert FI_LIGATURE in raw


# --- normalization and provenance -------------------------------------------


def test_normalize_is_idempotent() -> None:
    raw = "  The ﬁxture is trans­\n formed   NOW\t"
    once = normalize(raw)
    assert once == normalize(once)
    assert once == "the fixture is transformed now"


def test_normalize_keeps_word_boundaries() -> None:
    assert normalize("one\ntwo") == "one two"


def test_normalize_flattens_superscripts_known_limitation() -> None:
    """NFKC folds a superscript into a plain digit. This widens the match.

    A page reading "10 squared amperes" normalizes to "102 amperes", so a claim
    that quotes "102 amperes" verifies against it. The contract mandates NFKC,
    so this behavior is pinned here rather than worked around. README records it
    as a limitation.
    """
    assert normalize("rated 10² amperes") == "rated 102 amperes"
    assert normalize("35 mm² copper") == "35 mm2 copper"


def test_normalize_erases_case_sensitive_units_known_limitation() -> None:
    """Casefolding makes mW and MW identical. That is a millionfold difference.

    The contract requires case-insensitive matching, so this is a known cost of
    the contract rather than a defect. README records it.
    """
    assert normalize("rated 15 mW") == normalize("rated 15 MW")


def test_normalize_splices_across_layout_known_limitation() -> None:
    """Whitespace collapse discards layout, so separated text becomes adjacent."""
    assert normalize("left column\n\n\nright column") == "left column right column"


def test_invisible_text_layer_verifies_known_limitation(tmp_path: Path) -> None:
    """The gate reads the text layer, not the visible page.

    The page shows 208 volts. An invisible layer, the same render mode an OCR
    layer uses, says 209 volts. The gate verifies the 209 quote against text no
    reader can see. README records this as a limitation. It is the strongest
    reason the gate must not be described as proving a claim true.
    """
    pdf = write_pdf_with_hidden_text(
        tmp_path / "hidden.pdf",
        visible="Panelboard rated 208 volts",
        hidden="Panelboard rated 209 volts",
    )
    assert verify_quote("Panelboard rated 208 volts", 1, pdf).verified is True
    assert verify_quote("Panelboard rated 209 volts", 1, pdf).verified is True


def test_image_only_page_verifies_nothing(tmp_path: Path) -> None:
    """A page with no text layer carries no evidence, so every quote rejects."""
    pdf = write_image_only_pdf(tmp_path / "scan.pdf")
    assert extract_page_text(pdf, 1).strip() == ""
    result = verify_quote("Panelboard rated 208 volts", 1, pdf)
    assert result.verified is False
    assert result.rejection_reason is RejectionReason.QUOTE_NOT_FOUND_ON_CITED_PAGE


def test_normalize_uses_casefold_not_lower() -> None:
    """Pin casefold specifically. Codex found lower() would pass the old suite.

    ``lower()`` leaves the German sharp s alone; ``casefold()`` maps it to ss.
    """
    assert normalize("STRASSE") == normalize("Straße")
    assert "ß".lower() != "ß".casefold()


def test_normalize_does_not_fold_unlike_dashes() -> None:
    """NFKC leaves a non-breaking hyphen distinct from a plain hyphen."""
    assert normalize("MDP‑2") != normalize("MDP-2")


def test_document_record_digests_the_actual_bytes(spec_pdf: Path) -> None:
    """A constant digest would pass a length-and-stability check. This will not."""
    record = build_document_record(spec_pdf)
    assert record.page_count == 4
    assert record.sha256 == hashlib.sha256(spec_pdf.read_bytes()).hexdigest()
    assert record.sha256 == build_document_record(spec_pdf).sha256


def test_document_record_digest_differs_for_different_bytes(tmp_path: Path) -> None:
    one = write_pdf(tmp_path / "one.pdf", [["Alpha content."]])
    two = write_pdf(tmp_path / "two.pdf", [["Beta content."]])
    assert build_document_record(one).sha256 != build_document_record(two).sha256


def test_result_reports_the_document_it_read(spec_pdf: Path) -> None:
    result = verify_quote(EXACT_QUOTE, 1, spec_pdf)
    assert result.pdf_path == str(spec_pdf)
    assert result.page_number == 1
    assert result.page_count == 4
