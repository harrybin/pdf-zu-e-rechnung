"""Synthetic regression coverage for Qt export orchestration."""

from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from e_rechnung.batch import Document, State
from e_rechnung.invoice import InvoiceError
from e_rechnung.pdf import OutputNameCanceled, PdfSource, VisualReviewResult
from e_rechnung.qt_export import export_documents


def test_export_tracks_gates_and_preserves_visual_review(sample, draft, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    document = Document(sample, source=source, draft=draft)
    notifications = []
    def review(_before, _after, _pages, _text_mismatch_pages):
        return VisualReviewResult(False)

    def fake_export(*args, **kwargs):
        assert args[0] is source
        assert kwargs["review"] is review
        assert not kwargs["xml_only"]
        kwargs["check_cancel"]()
        kwargs["progress"]("CII geprüft")
        kwargs["progress"]("PDF/A-3b: bestanden")
        kwargs["progress"]("Inhaltstreue: bestanden")
        return SimpleNamespace(
            path=Path("result.pdf"),
            xml=SimpleNamespace(profile_warnings=(), cen_warnings=()),
        )

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    summary = export_documents(
        [(0, document)], tmp_path, None, None, False, tmp_path, Event(),
        notifications.append, review,
    )
    assert (summary.succeeded, summary.failed, summary.canceled) == (1, 0, 0)
    assert document.state == State.EXPORTED
    assert (document.xml, document.pdfa, document.fidelity) == ("bestanden",) * 3
    assert notifications == [0, 0, 0, 0]


def test_export_reports_missing_source_and_cancellation(sample, draft, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    missing = Document(sample, draft=draft)
    canceled = Document(sample, source=source, draft=draft)
    cancel = Event()
    cancel.set()

    def fake_export(*_args, **kwargs):
        kwargs["check_cancel"]()

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    summary = export_documents(
        [(0, missing), (1, canceled)], tmp_path, None, None, False, tmp_path,
        cancel, lambda _index: None, lambda _before, _after, _pages, _mismatch: VisualReviewResult(False),
    )
    assert (summary.succeeded, summary.failed, summary.canceled) == (0, 1, 1)
    assert missing.state == State.FAILED
    assert canceled.state == State.CANCELED


def test_visual_review_rejection_does_not_report_success(sample, draft, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    document = Document(sample, source=source, draft=draft)

    def fake_export(*_args, **kwargs):
        if not kwargs["review"](sample, sample, 1, (1,)).approved:
            raise InvoiceError("Inhaltstreue nicht freigegeben.")

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    summary = export_documents(
        [(0, document)], tmp_path, None, None, False, tmp_path, Event(),
        lambda _index: None, lambda _before, _after, _pages, _mismatch: VisualReviewResult(False),
    )
    assert (summary.succeeded, summary.failed) == (0, 1)
    assert document.state == State.FAILED
    assert summary.failures == ((sample.name, "Inhaltstreue nicht freigegeben."),)


def test_batch_export_reports_non_blocking_warnings_and_continues_after_name_conflict(sample, draft, tmp_path):
    source, _ = PdfSource.open(sample)
    validator = SimpleNamespace(
        validate=lambda _data: SimpleNamespace(profile_warnings=("BR-CL-01",), cen_warnings=()),
    )
    existing = tmp_path / f"{source.path.stem}.cii.xml"
    existing.write_bytes(b"synthetic collision")
    next_pdf = tmp_path / "next.pdf"
    next_pdf.write_bytes(sample.read_bytes())
    later, _ = PdfSource.open(next_pdf)
    documents = [Document(item.path, source=item, draft=draft) for item in (source, later)]
    summary = export_documents(
        list(enumerate(documents)), tmp_path, validator, None, True, tmp_path, Event(),
        lambda _index: None, None,
    )
    assert (summary.succeeded, summary.failed) == (1, 1)
    assert documents[1].xml == "bestanden mit Warnungen"
    assert summary.warnings == ((next_pdf.name, ("BR-CL-01",)),)
    assert existing.read_bytes() == b"synthetic collision"
    assert (tmp_path / "next.cii.xml").is_file()


def test_canceling_alternative_name_only_cancels_current_batch_document(sample, draft, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    documents = [Document(sample, source=source, draft=draft) for _ in range(2)]
    calls = 0

    def fake_export(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OutputNameCanceled("Speichern abgebrochen.")
        return SimpleNamespace(
            path=Path("result.pdf"), xml=SimpleNamespace(profile_warnings=(), cen_warnings=()),
        )

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    summary = export_documents(
        list(enumerate(documents)), tmp_path, None, None, False, tmp_path, Event(),
        lambda _index: None, lambda *_: False, lambda _: None,
    )
    assert (summary.succeeded, summary.failed, summary.canceled) == (1, 0, 1)
    assert [doc.state for doc in documents] == [State.CANCELED, State.EXPORTED]


@pytest.mark.parametrize("collision", [False, True])
def test_unattended_export_overlaps_only_distinct_targets(sample, draft, tmp_path, monkeypatch, collision):
    source, _ = PdfSource.open(sample)
    other_path = tmp_path / "other" / (sample.name.upper() if collision else "different.pdf")
    other_path.parent.mkdir()
    other_path.write_bytes(sample.read_bytes())
    other, _ = PdfSource.open(other_path)
    documents = [Document(item.path, source=item, draft=draft) for item in (source, other)]
    barrier = Barrier(2, timeout=5)
    calls, updates = [], []

    def fake_export(current, *_args, **kwargs):
        calls.append(current.path)
        if not collision:
            barrier.wait()
        kwargs["progress"]("PDF/A wird vorbereitet…")
        if current == source:
            raise InvoiceError("Synthetischer Exportfehler")
        return SimpleNamespace(
            path=Path("result.pdf"), xml=SimpleNamespace(profile_warnings=(), cen_warnings=()),
        )

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    summary = export_documents(
        list(enumerate(documents)), tmp_path, None, None, False, tmp_path, Event(),
        lambda _index: None, None, parallel=True, on_progress=lambda *update: updates.append(update),
    )
    assert (summary.succeeded, summary.failed) == (1, 1)
    assert summary.failures[0][0] == sample.name
    assert set(calls) == {source.path, other.path}
    if collision:
        assert calls == [source.path, other.path]
    assert [value for value, position, _ in updates if position is None] == [1, 2]
    assert {position for _, position, step in updates if step == "PDF/A wird vorbereitet…"} == {1, 2}
