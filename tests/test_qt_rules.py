"""Synthetic tests for the Qt rule manager and exchange dialogs."""

import json
import os
import sqlite3
from contextlib import closing
from copy import deepcopy
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QGroupBox, QLabel, QMessageBox, QPushButton  # noqa: E402

from e_rechnung.invoice import InvoiceError  # noqa: E402
from e_rechnung.mappings import RuleStore, mapping_bundle, mapping_bytes, parse_mapping  # noqa: E402
from e_rechnung.qt_desktop import configure_appearance  # noqa: E402
from e_rechnung.qt_rules import (  # noqa: E402
    RuleManagerDialog, choose_mapping, export_mapping, export_rules, import_rules, show_rule_manager,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def mapping():
    return parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())


@pytest.fixture
def dialog_mapping():
    return parse_mapping(json.dumps({
        "version": 1,
        "selector": {
            "issuer": {"page": 1, "box": [0.05, 0.02, 0.45, 0.08], "text": "Test"},
            "anchors": [],
        },
        "fields": {
            "BT-1": {
                "page": 1, "box": [0.05, 0.08, 0.5, 0.11],
                "anchor": "Number", "parser": "text",
            },
        },
        "lines": [{
            "page_start": 1, "page_end": 1, "box": [0.05, 0.2, 0.95, 0.8],
            "header": "Items",
            "columns": {
                "BT-129": {"x": [0.05, 0.45], "parser": "number", "anchor": "Quantity"},
                "BT-153": {"x": [0.45, 0.95], "parser": "text", "anchor": "Name"},
            },
        }],
        "defaults": {"BT-3": "380"},
        "omitted": ["BT-9"],
    }).encode())


@pytest.fixture
def work(tmp_path):
    directory = tmp_path / "work"
    directory.mkdir()
    return directory


@pytest.fixture
def messages(monkeypatch):
    seen = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: seen.append(args[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: seen.append(args[2]))
    return seen


def test_json_and_zip_imports_remain_untrusted_and_deduplicate(
    app, mapping, tmp_path, monkeypatch, messages
):
    store = RuleStore(tmp_path / "store.sqlite")
    source = tmp_path / "rules.json"
    source.write_bytes(mapping_bytes(mapping))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(source), ""))
    assert import_rules(None, store) == 1
    assert import_rules(None, store) == 0
    source = tmp_path / "rules.zip"
    source.write_bytes(mapping_bundle(mapping, [mapping]))
    assert import_rules(None, store) == 0
    assert store.list() == []
    assert [item[1] for item in store.pending()] == [mapping]
    assert messages


def test_invalid_import_is_reported_without_changing_store(
    app, mapping, tmp_path, monkeypatch, messages
):
    store = RuleStore(tmp_path / "store.sqlite")
    store.stage([mapping])
    source = tmp_path / "bad.zip"
    source.write_bytes(b"not a zip")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(source), ""))
    assert import_rules(None, store) is None
    assert len(store.pending()) == 1
    assert messages


def test_choose_mapping_cancel_and_invalid_file_do_not_return_preview(
    app, tmp_path, monkeypatch, messages
):
    source = tmp_path / "broken.json"
    source.write_bytes(b"not json")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: ("", ""))
    assert choose_mapping(None) is None
    assert not messages
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(source), ""))
    assert choose_mapping(None) is None
    assert messages


def test_export_never_overwrites_existing_invoice_or_casefold_collision(
    app, mapping, tmp_path, work, monkeypatch, messages
):
    original = tmp_path / "invoice.json"
    original.write_bytes(b"synthetic original")
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        lambda *args, **kwargs: (str(tmp_path / "INVOICE.JSON"), ""),
    )
    assert export_mapping(None, mapping, work) is False
    assert original.read_bytes() == b"synthetic original"
    assert messages


@pytest.mark.parametrize("confirm", [True, False])
def test_export_existing_rule_requires_explicit_confirmation(
    app, mapping, tmp_path, work, monkeypatch, confirm
):
    output = tmp_path / "rule.json"
    original = mapping_bytes(mapping)
    output.write_bytes(original)
    changed = deepcopy(mapping)
    changed["selector"]["issuer"]["text"] = "Different Synthetic Seller"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(output), ""))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args: (
            QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No
        ),
    )
    assert export_mapping(None, changed, work) is confirm
    assert output.read_bytes() == (mapping_bytes(changed) if confirm else original)


def test_export_does_not_replace_rule_changed_during_confirmation(
    app, mapping, tmp_path, work, monkeypatch, messages
):
    output = tmp_path / "rule.json"
    output.write_bytes(mapping_bytes(mapping))
    changed = deepcopy(mapping)
    changed["selector"]["issuer"]["text"] = "Different Synthetic Seller"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))

    def confirm(*_args):
        output.write_bytes(mapping_bytes(changed))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    assert not export_mapping(None, mapping, work)
    assert output.read_bytes() == mapping_bytes(changed)
    assert messages


def test_bundle_export_contains_preview_confirmed_and_pending(
    app, mapping, tmp_path, work, monkeypatch
):
    from e_rechnung.mappings import import_bundle

    store = RuleStore(tmp_path / "store.sqlite")
    store.remember(mapping)
    other = deepcopy(mapping)
    other["selector"]["issuer"]["text"] = "Synthetic Other"
    store.stage([other])
    output = tmp_path / "exchange.zip"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(output), "")
    )
    assert export_rules(None, store, work, mapping) is True
    preview, rules = import_bundle(output)
    assert preview == mapping
    assert mapping in rules and other in rules


def test_cancelled_deletions_preserve_confirmed_history_and_pending(
    app, mapping, tmp_path, work, monkeypatch
):
    store = RuleStore(tmp_path / "store.sqlite")
    key = store.remember(mapping)
    store.stage([mapping])
    dialog = RuleManagerDialog(None, store, work)
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No)
    dialog.remove_rule(key)
    dialog.remove_import(store.pending()[0][0])
    assert store.list() and store.versions(key) and store.pending()
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    dialog.remove_import(store.pending()[0][0])
    dialog.remove_rule(key)
    assert store.pending() == [] and store.list() == []
    dialog.close()


@pytest.mark.parametrize("confirm", [False, True])
def test_delete_all_rules_requires_confirmation(app, mapping, tmp_path, work, monkeypatch, confirm):
    store = RuleStore(tmp_path / "store.sqlite")
    original = store.remember(mapping)
    revised = deepcopy(mapping)
    revised["selector"]["issuer"]["text"] = "Synthetic Revision"
    current = store.remember(revised, replace=original)
    other = deepcopy(mapping)
    other["selector"]["issuer"]["text"] = "Synthetic Other"
    other_id = store.remember(other)
    store.prefer("BT-1", current, {other_id})
    store.stage([mapping])
    store.set_retention(5)
    dialog = RuleManagerDialog(None, store, work)

    def question(_parent, _title, _message, _buttons, default):
        assert default == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", question)
    assert dialog.remove_all_button.isEnabled()
    dialog.remove_all_button.click()
    assert store.retention() == 5
    if confirm:
        assert store.list() == store.pending() == []
        assert store.preferences() == {}
        with closing(sqlite3.connect(store.path)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM mapping_versions").fetchone() == (0,)
        assert not dialog.remove_all_button.isEnabled()
    else:
        assert {key for key, _ in store.list()} == {current, other_id}
        assert len(store.versions(current)) == 2
        assert store.pending() == [(original, mapping)]
        assert store.preferences() == {"BT-1": {(current, other_id)}}
        assert dialog.remove_all_button.isEnabled()
    dialog.close()


def test_rule_manager_is_readable_with_dark_system_palette(app, dialog_mapping, tmp_path, work):
    def luminance(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                  for value in channels]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    def assert_contrast(foreground, background):
        light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
        assert (light + 0.05) / (dark + 0.05) >= 4.5

    previous_palette, previous_style = app.palette(), app.styleSheet()
    dialog = None
    try:
        dark_palette = QPalette(previous_palette)
        dark_palette.setColor(QPalette.ColorRole.Window, QColor("#1a1b24"))
        dark_palette.setColor(QPalette.ColorRole.Base, QColor("#1a1b24"))
        dark_palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
        dark_palette.setColor(QPalette.ColorRole.Text, QColor("#ffffff"))
        app.setPalette(dark_palette)
        configure_appearance(app)
        store = RuleStore(tmp_path / "store.sqlite")
        store.remember(dialog_mapping)
        store.stage([dialog_mapping])
        dialog = RuleManagerDialog(None, store, work)
        for _ in range(2):
            dialog.refresh()
            content = dialog.scroll.widget()
            content.ensurePolished()
            assert_contrast(
                content.palette().color(QPalette.ColorRole.WindowText),
                content.palette().color(QPalette.ColorRole.Window),
            )
            groups = content.findChildren(QGroupBox)
            assert len(groups) == 2
            for group in groups:
                group.ensurePolished()
                assert_contrast(
                    group.palette().color(QPalette.ColorRole.WindowText),
                    group.palette().color(QPalette.ColorRole.Window),
                )
                for label in group.findChildren(QLabel):
                    label.ensurePolished()
                    assert_contrast(
                        label.palette().color(QPalette.ColorRole.WindowText),
                        group.palette().color(QPalette.ColorRole.Window),
                    )
    finally:
        if dialog is not None:
            dialog.close()
        app.setStyleSheet(previous_style)
        app.setPalette(previous_palette)


def test_rule_names_explain_fields_for_saved_and_unchecked_imports(
    app, dialog_mapping, tmp_path, work
):
    store = RuleStore(tmp_path / "store.sqlite")
    store.remember(dialog_mapping)
    store.stage([dialog_mapping])
    dialog = RuleManagerDialog(None, store, work)
    try:
        pending, saved = dialog.scroll.widget().findChildren(QGroupBox)
        assert "Rechnungsnummer" in saved.title()
        for group in (pending, saved):
            labels = [label.text() for label in group.findChildren(QLabel)]
            assert any("Felder: Rechnungsnummer" in text for text in labels)
            assert any("Positionsfelder: Menge, Bezeichnung" in text for text in labels)
            assert any("Standardwerte: Belegtyp" in text for text in labels)
            assert any("Ausgelassene optionale Felder: Fälligkeitsdatum" in text for text in labels)
        assert any("Rechnungsnummer" in label.text() for label in pending.findChildren(QLabel))
    finally:
        dialog.close()


def test_compare_restore_and_retention_use_current_rule_key(app, mapping, tmp_path, work, monkeypatch):
    store = RuleStore(tmp_path / "store.sqlite")
    first = store.remember(mapping)
    other = deepcopy(mapping)
    other["selector"]["issuer"]["text"] = "Synthetic Changed"
    current = store.remember(other, replace=first)
    dialog = RuleManagerDialog(None, store, work)
    shown = []
    monkeypatch.setattr("e_rechnung.qt_rules.show_version_diff", lambda *args: shown.append(args))
    dialog.compare_versions(current, 1, 2)
    assert "Synthetic Changed" in shown[0][3]
    dialog.restore_version(current, 1)
    restored = store.list()[0][0]
    assert restored == first
    assert [v.revision for v in store.versions(restored)] == [1, 2, 3]
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    dialog.retention.setValue(3)
    dialog.save_retention()
    assert store.retention() == 3
    dialog.close()


def test_callbacks_and_store_failures_are_reported(
    app, mapping, tmp_path, work, monkeypatch, messages
):
    store = RuleStore(tmp_path / "store.sqlite")
    key = store.remember(mapping)
    store.stage([mapping])
    pending = store.pending()[0][0]
    seen = []
    dialog = RuleManagerDialog(
        None, store, work, preview_import=lambda candidate: seen.append(candidate),
        replace_rule=lambda rule_id: seen.append(rule_id),
    )
    dialog.preview_pending(pending)
    dialog.replace_current(key)
    assert seen == [mapping, key]
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    dialog.remove_rule("missing")
    assert messages
    assert store.list()
    dialog.close()


@pytest.mark.parametrize("kind", ["json", "zip"])
def test_export_writes_journal_before_publishing(app, mapping, tmp_path, work, monkeypatch, kind):
    from e_rechnung import pdf

    recorded = []
    journal_staging = pdf._journal_staging

    def observe(journal, temporary):
        entry = journal_staging(journal, temporary)
        recorded.append((journal, entry.read_text(encoding="utf-8"), temporary))
        return entry

    monkeypatch.setattr(pdf, "_journal_staging", observe)
    output = tmp_path / f"export.{kind}"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    store = RuleStore(tmp_path / "store.sqlite")
    store.remember(mapping)
    if kind == "json":
        assert export_mapping(None, mapping, work)
    else:
        assert export_rules(None, store, work)
    assert recorded and recorded[0][0] == work.resolve()
    assert Path(recorded[0][1]) == recorded[0][2]
    assert output.exists()
    assert list(work.iterdir()) == []


def test_manager_export_buttons_forward_work_directory(app, mapping, tmp_path, work, monkeypatch):
    store = RuleStore(tmp_path / "store.sqlite")
    store.remember(mapping)
    calls = []
    monkeypatch.setattr(
        "e_rechnung.qt_rules.publish",
        lambda payload, destination, source, check_cancel, journal: calls.append(journal),
    )
    targets = iter([tmp_path / "all.zip", tmp_path / "one.json"])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(next(targets)), ""))
    dialog = RuleManagerDialog(None, store, work)
    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
    buttons["Regeln als ZIP exportieren…"].click()
    buttons["JSON exportieren…"].click()
    assert calls == [work, work]
    dialog.close()


@pytest.mark.parametrize("error", [OSError("private path"), InvoiceError("private path")])
def test_expected_errors_do_not_expose_exception_details(
    app, mapping, work, monkeypatch, messages, error
):
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("out.json", ""))
    monkeypatch.setattr("e_rechnung.qt_rules.publish", lambda *args: (_ for _ in ()).throw(error))
    assert export_mapping(None, mapping, work) is False
    assert messages and "private path" not in messages[0]


def test_unexpected_error_is_not_converted_to_message(app, mapping, work, monkeypatch, messages):
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("out.json", ""))
    monkeypatch.setattr(
        "e_rechnung.qt_rules.publish", lambda *args: (_ for _ in ()).throw(RuntimeError("private"))
    )
    with pytest.raises(RuntimeError):
        export_mapping(None, mapping, work)
    assert messages == []


def test_show_manager_forwards_work_and_reports_expected_initialization_failure(
    app, tmp_path, work, monkeypatch, messages
):
    store = RuleStore(tmp_path / "store.sqlite")
    received = []

    def fail(parent, candidate_store, candidate_work, **kwargs):
        received.append((candidate_store, candidate_work))
        raise OSError("private path")

    monkeypatch.setattr("e_rechnung.qt_rules.RuleManagerDialog", fail)
    show_rule_manager(None, store, work)
    assert received == [(store, work)]
    assert messages and "private path" not in messages[0]


def test_missing_work_directory_prevents_export(app, mapping, tmp_path, monkeypatch, messages):
    output = tmp_path / "export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    assert not export_mapping(None, mapping, tmp_path / "missing-work")
    assert not output.exists()
    assert not list(tmp_path.glob(".e-rechnung-*.tmp"))
    assert messages


def test_import_and_manager_callback_failures_are_sanitized(
    app, mapping, tmp_path, work, monkeypatch, messages
):
    store = RuleStore(tmp_path / "store.sqlite")
    store.stage([mapping])
    key = store.pending()[0][0]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("input.json", ""))
    monkeypatch.setattr(
        "e_rechnung.qt_rules.import_mapping",
        lambda *args: (_ for _ in ()).throw(OSError("secret import path")),
    )
    assert choose_mapping(None) is None
    assert import_rules(None, store) is None
    dialog = RuleManagerDialog(
        None, store,
        work, preview_import=lambda mapping: (_ for _ in ()).throw(InvoiceError("secret callback")),
    )
    dialog.preview_pending(key)
    assert len(messages) == 3 and all("secret" not in message for message in messages)
    dialog.close()
