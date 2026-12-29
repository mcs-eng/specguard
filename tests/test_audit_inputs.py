"""Offline regressions for audit inputs and message preparation."""

import asyncio
import json
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from specguard import cli
from specguard.agent import AuditRuntime
from specguard.models import AgentMode, AuditClaimBatch
from specguard.tools import REJECTIONS_COLLECTION, AuditTools
from tests.fake_firestore import FakeFirestoreClient
from tests.fixtures_pdf import write_image_only_pdf, write_pdf
from tests.test_agent import FakeClaimGenerator, _runtime


def _message_runtime(tmp_path, mode, image_only=None):
    inputs = {
        "spec_path": write_pdf(tmp_path / "a.pdf", [[], ["Rated 20 A."], ["Panel A."]]),
        "cut_sheet_path": write_pdf(tmp_path / "b.pdf", [["Rated 30 A."], [], ["Panel B."]]),
        "run_id": "example",
    }
    if image_only:
        inputs[image_only] = write_image_only_pdf(tmp_path / "image.pdf")
    tools = AuditTools(firestore_client=FakeFirestoreClient(), output_directory=tmp_path, **inputs)
    generator = FakeClaimGenerator({"claims": []})
    runtime = AuditRuntime(claim_generator=generator, tools=tools, agent_mode=mode, **inputs)
    return runtime, tools, generator


@pytest.mark.parametrize("mode", list(AgentMode))
@pytest.mark.parametrize("role", ["spec_path", "cut_sheet_path"])
def test_no_text_stops_before_generation(tmp_path, mode, role):
    runtime, _, generator = _message_runtime(tmp_path, mode, image_only=role)
    with pytest.raises(RuntimeError, match="no extractable text"):
        asyncio.run(runtime.run())
    assert generator.messages == []


@pytest.mark.parametrize("mode", list(AgentMode))
def test_blank_cover_does_not_exclude_readable_document(tmp_path, mode):
    runtime, _, generator = _message_runtime(tmp_path, mode)
    assert asyncio.run(runtime.run()).rejected == 0
    assert len(generator.messages) == 1


@pytest.mark.parametrize("response", [{}, {"claimz": [{}]}])
def test_missing_claims_is_invalid(tmp_path, response):
    runtime, db, _, _ = _runtime(tmp_path, FakeClaimGenerator(response))
    summary = asyncio.run(runtime.run())
    assert summary.rejected == 1
    assert summary.findings_persisted == 0 and summary.rfi_path is None
    rejection = next(iter(db.data[REJECTIONS_COLLECTION].values()))
    assert rejection["reason"] == "model_output_invalid"
    assert AuditClaimBatch.model_validate_json('{"claims":[]}').claims == []


@pytest.mark.parametrize("field", ["spec_page", "cut_sheet_page"])
@pytest.mark.parametrize("value", [True, "1", 1.0])
def test_model_pages_must_be_integers(field, value):
    claim = {
        "claim_description": "Current limits conflict.",
        "spec_quote": "20 A",
        "cut_sheet_quote": "30 A",
        "spec_page": 1,
        "cut_sheet_page": 1,
    }
    assert AuditClaimBatch.model_validate({"claims": [claim]}).claims[0].spec_page == 1
    claim[field] = value
    with pytest.raises(ValidationError):
        AuditClaimBatch.model_validate_json(json.dumps({"claims": [claim]}))


@pytest.mark.parametrize("pages", ['"page":2,"page":1', '"page":1,"page":2'])
def test_duplicate_page_is_a_line_error_and_batch_continues(tmp_path, capsys, pages):
    write_pdf(tmp_path / "spec.pdf", [["Rated 20 A."], ["Panel A."]])
    batch = tmp_path / "checks.jsonl"
    batch.write_text(
        f'{{"pdf":"spec.pdf",{pages},"quote":"Rated"}}\n\n'
        '{"pdf":"spec.pdf","page":1,"quote":"Rated"}\n',
        encoding="utf-8",
    )
    code = cli.main(["quote-check", "--batch", str(batch), "--pdf-root", str(tmp_path)])
    output = json.loads(capsys.readouterr().out)
    assert code == 1
    assert output["summary"] == {"total": 2, "passed": 1, "failed": 0, "errors": 1}
    bad, good = output["results"]
    assert (bad["line"], bad["reason"]) == (1, "invalid_json")
    assert (good["line"], good["status"]) == (3, "pass")


def _track_opens(monkeypatch):
    opened = []
    original = pymupdf.open

    def tracked(path, *args, **kwargs):
        document = original(path, *args, **kwargs)
        opened.append((Path(path), document))
        return document

    monkeypatch.setattr(pymupdf, "open", tracked)
    return opened


@pytest.mark.parametrize("mode", list(AgentMode))
def test_message_reuses_pdfs_without_changing_text_or_page_budget(tmp_path, mode, monkeypatch):
    runtime, tools, _ = _message_runtime(tmp_path, mode)
    assert runtime._screen_documents() is None
    opened = _track_opens(monkeypatch)
    message = runtime._build_model_message()
    if mode is AgentMode.NAVIGATE:
        expected = (
            "Audit the submitted document below against the governing specification. "
            "The specification text is not in this message: read its pages with the "
            "page-reading tool. The labels and page markers are context, not source text.\n\n"
            "SPECIFICATION PAGE INDEX (3 pages). Each line is the start of "
            "one page, normalized. It is a navigation aid and never a source of quotes.\n"
            "page 1: \npage 2: rated 20 a.\npage 3: panel a."
        )
    else:
        expected = (
            "Audit the two extracted documents below. "
            "The labels and page markers are context, not source text.\n\n"
            "--- SPECIFICATION PAGE 1 ---\n\n"
            "--- SPECIFICATION PAGE 2 ---\nRated 20 A.\n\n"
            "--- SPECIFICATION PAGE 3 ---\nPanel A.\n"
        )
    assert message == expected + (
        "\n\n--- SUBMITTED DOCUMENT PAGE 1 ---\nRated 30 A.\n\n"
        "--- SUBMITTED DOCUMENT PAGE 2 ---\n\n"
        "--- SUBMITTED DOCUMENT PAGE 3 ---\nPanel B.\n"
    )
    assert tools.model_page_reads == 0
    assert all(document.is_closed for _, document in opened)
    for source in (tools.spec_path, tools.cut_sheet_path):
        # One extraction open and one fresh post-extraction metadata read.
        assert sum(path == source for path, _ in opened) == 2


@pytest.mark.parametrize("mode", list(AgentMode))
def test_page_error_closes_document(tmp_path, mode, monkeypatch):
    runtime, _, _ = _message_runtime(tmp_path, mode)
    original = pymupdf.Page.get_text

    def fail_second_page(page, *args, **kwargs):
        if page.number == 1:
            raise RuntimeError("fictional extraction failure")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", fail_second_page)
    opened = _track_opens(monkeypatch)
    with pytest.raises(RuntimeError, match="SPECIFICATION page 2 .*document_unreadable"):
        runtime._build_model_message()
    assert opened and all(document.is_closed for _, document in opened)


@pytest.mark.parametrize("mode", list(AgentMode))
def test_message_rechecks_screened_source(tmp_path, mode):
    runtime, tools, _ = _message_runtime(tmp_path, mode)
    assert runtime._screen_documents() is None
    write_pdf(tools.spec_path, [["Changed specification."]])
    with pytest.raises(RuntimeError, match="changed after the integrity screen"):
        runtime._build_model_message()
