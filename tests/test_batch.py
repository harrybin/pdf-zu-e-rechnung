"""Verify batch limits and failure isolation without a desktop."""

import shutil
from threading import Event

import pytest
from reportlab.pdfgen import canvas

from e_rechnung.batch import State, inspect_batch, queue_documents
from e_rechnung.extract import geometry, map_region
from e_rechnung.invoice import Draft, InvoiceError, Origin, Status, Value
from e_rechnung.mappings import RuleStore


def test_batch_50_and_51_are_handled_without_partial_intake(sample, tmp_path):
    inputs = []
    for index in range(50):
        target = tmp_path / f"source-{index}.pdf"
        if index == 15:
            target.write_bytes(b"invalid")
        else:
            shutil.copyfile(sample, target)
        inputs.append(target)
    with pytest.raises(InvoiceError, match="1 bis 50"):
        queue_documents(inputs + [tmp_path / "must-not-open.pdf"])
    docs = queue_documents(inputs)
    updates = []
    inspect_batch(docs, [], Event(), lambda index, record: updates.append((index, record.state)))
    assert len(updates) == 50 and updates[15] == (15, State.FAILED)
    assert updates[-1] == (49, State.REVIEW) and docs[-1].review.header["BT-1"].candidates


def test_stored_import_is_reloaded_as_unconfirmed_preview(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    row = next(row for row in rows if "Invoice Number:" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", row.page, row.box)
    RuleStore(tmp_path / "rules.sqlite").stage([mapping])
    restarted = RuleStore(tmp_path / "rules.sqlite")
    [document] = queue_documents([sample])
    inspect_batch([document], [], Event(), lambda *_: None,
                  [stored for _, stored in restarted.pending()])
    assert document.imported == mapping
    assert document.review.header["BT-1"].state != Status.CONFIRMED
    assert any(c.source.kind == "imported" for c in document.review.header["BT-1"].candidates)
    assert "BT-1" not in document.draft.header and restarted.list() == []


def test_blank_page_is_not_an_invoice(tmp_path):
    path = tmp_path / "blank.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.showPage()
    pdf.save()
    [document] = queue_documents([path])
    inspect_batch([document], [], Event(), lambda *_: None)
    assert document.state == State.FAILED and "Textlayer" in document.message
