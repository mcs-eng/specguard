"""Known-good and known-bad cases for the verification gate.

The gate drives nothing until every case here passes. Each known-good case
names the one normalization step it exercises. Each known-bad case names the
rejection reason it demands.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from specguard.gate import (
    build_document_record,
    extract_page_text,
    find_on_boundaries,
    normalize,
    verify_quote,
)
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


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Rated 0.5 A", "A"),
        ("Rated 0.5 A", "0.5 A"),
        ("Rated 5. Then stop", "."),
        ("Rated 5, 10 A", ","),
        ("Rated '500 A' max", "500 A"),
        ("Height 3' 6 in", "3"),
        ("Load 1’500 A", "1’500 A"),
        ("Temp .5 C", ".5 C"),
        ("Temp −.5 C", "−.5 C"),
        ("Temp –5 C", "–5 C"),
        ("Range 3–5 in", "3–5 in"),
        ("Options — 5 C", "5 C"),
        ("İP65 housing", "İP65"),
        ("İP65 housing", "housing"),
    ],
)
def test_complete_tokens_and_ordinary_punctuation_still_match(page: str, quote: str) -> None:
    assert find_on_boundaries(normalize(page), normalize(quote)) >= 0


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("1,500 A", ","),
        ("1/2 in", "/"),
        ("1'500 A", "'"),
        ("Load 1'500 A", "500 A"),
        ("Load 1’500 A", "Load 1"),
        ("Load 1’500 A", "Load 1’"),
        ("Load 1'500 A", "'500 A"),
        ("١٬٥٠٠ A", "٥٠٠ A"),
        ("١٫٥ A", "١"),
        ("İP65 housing", "P65 housing"),
        ("İP65 housing", "i"),
        ("İP65 housing", "\u0307"),
        ("Temp –5 C", "5 C"),
        ("Range 3–5 in", "Range 3"),
        ("Range 3‒5 in", "5 in"),
        ("Temp —5 C", "5 C"),
        ("Temp -.5 C", ".5 C"),
        ("Temp −.5 C", ".5 C"),
        ("Temp –,5 C", ",5 C"),
        ("Temp −.5 C", "Temp −"),
    ],
)
def test_partial_numeric_and_marked_tokens_are_refused(page: str, quote: str) -> None:
    assert find_on_boundaries(normalize(page), normalize(quote)) == -1


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        # A dash used as punctuation, with no space on either side.
        ("SECTION 07 21 00—THERMAL INSULATION", "SECTION 07 21 00"),
        ("PART 1—GENERAL", "PART 1"),
        ("Comply with ASTM C150—Type I or II.", "Comply with ASTM C150"),
        ("strength—4000 psi at 28 days", "4000 psi at 28 days"),
        ("strength—4000 psi", "strength—"),
        ("strength—.5 in cover", ".5 in cover"),
        ("strength-.5 in cover", ".5 in cover"),
        ("insulation—2 inches thick—at walls", "2 inches thick"),
        ("Contract Sum—$500,000—is payable", "$500,000"),
        ("Contract Sum-$500,000 is payable", "$500,000"),
        ("by May 1, 2026—time is of the essence", "by May 1, 2026"),
        ("by May 1, 2026—$500 is due", "$500 is due"),
        ("fee of 500€—2 payments", "2 payments"),
        ("Retain 5%—2 payments", "2 payments"),
        ("Section 2.1–General", "Section 2.1"),
        ("Work runs April 1–June 30", "Work runs April 1"),
        ("Slump: 4 in.—6 in. maximum", "6 in. maximum"),
        ("Load —5 kPa", "Load —"),
        # A sentence stop or a comma directly followed by a note or clause number.
        ("Pay within ten days.2 The Owner", "Pay within ten days."),
        ("Pay within ten days.2 The Owner", "Pay within ten days"),
        ("The Contractor,3 at its cost", "The Contractor,"),
        ("The Owner shall pay.10.2 Final payment", "The Owner shall pay."),
        ("Rated 5 A.2 Next note", "Rated 5 A"),
        # Part of a compound measurement, or a number without its currency or percent sign.
        ("3'6\" clear", "3'"),
        ("3'6\" clear", '6" clear'),
        ("3’6” clear", "3’"),
        ("3'-6\" clear", "3'"),
        ("sum of $25,000 is due", "25,000 is due"),
        ("Allow 10% waste", "Allow 10"),
    ],
)
def test_punctuation_next_to_a_whole_number_does_not_bind(page: str, quote: str) -> None:
    """Each quote is complete and the page prints it, so the gate must accept it."""
    assert find_on_boundaries(normalize(page), normalize(quote)) >= 0


@pytest.mark.parametrize(
    ("page", "quote"),
    [
        ("Range 3–5 in", "5 in"),
        ("Range 3–5 in", "Range 3–"),
        ("Range 3—5 in", "Range 3"),
        ("Range 1–.5 in", "Range 1"),
        ("Temp (–5 C)", "5 C)"),
        ("Temp -5 C", "Temp -"),
        ("Temp .5 C", "Temp ."),
        ("Load 1’500’250 A", "Load 1’500"),
        ("credit of -$1,250.00", "$1,250.00"),
        ("credit of –$1,250.00", "1,250.00"),
        ("fee of $3–$5 each", "fee of $3"),
        ("fee of $3–$5 each", "$5 each"),
        ("fee of 3€–5€ each", "5€ each"),
        ("fee of 3€–5€ each", "fee of 3"),
        ("waste of 5%–10% total", "waste of 5"),
        ("waste of 5%-10% total", "waste of 5"),
        ("waste of 5%–10% total", "waste of 5%"),
        ("waste of 5%–10% total", "10% total"),
        ("Load 12, 500 lb", "Load 12"),
    ],
)
def test_signs_ranges_and_leading_points_stay_with_the_number(page: str, quote: str) -> None:
    assert find_on_boundaries(normalize(page), normalize(quote)) == -1


def test_decimal_point_alone_cannot_verify_either_rating(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "ratings.pdf", [["Rated 0.5 A"], ["Rated 0.3 A"]])
    for page in (1, 2):
        assert not verify_quote(".", page, pdf).verified
    page_text = normalize("Rated 0.5 A. Finally")
    assert find_on_boundaries(page_text, ".") == page_text.rindex(".")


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


def test_whole_numbers_still_verify(tmp_path: Path) -> None:
    """The numeric boundary rule must not reject an honest whole-number quote."""
    pdf = write_pdf(tmp_path / "numbers.pdf", [["breaker rated 0.5 A minimum"]])
    assert verify_quote("0.5 A minimum", 1, pdf).verified is True


def test_only_the_whitespace_after_a_soft_hyphen_separates_digits() -> None:
    assert normalize("1" + SOFT_HYPHEN + "2") == "12"
    assert normalize("1" + SOFT_HYPHEN + "\n2") == "1 2"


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
