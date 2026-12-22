"""Qt dialogs for local rule management and exchange."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .ai import mapping_diff
from .invoice import HEADER, LINE, InvoiceError
from .mappings import (
    Mapping,
    RuleStore,
    import_bundle,
    import_mapping,
    mapping_bundle,
    mapping_bytes,
)
from .pdf import existing_output, publish


def _error(parent: QWidget | None) -> None:
    QMessageBox.critical(
        parent, "Regelverwaltung",
        "Vorgang fehlgeschlagen. Bitte Eingaben und lokale Ordner prüfen.",
    )


def choose_mapping(parent: QWidget | None) -> Mapping | None:
    """Choose one mapping without changing the current document."""
    try:
        path, _ = QFileDialog.getOpenFileName(parent, "Zuordnung importieren", "", "JSON (*.json)")
        return import_mapping(Path(path)) if path else None
    except (InvoiceError, OSError):
        _error(parent)
        return None


def import_rules(parent: QWidget | None, store: RuleStore) -> int | None:
    """Stage selected JSON or ZIP mappings as untrusted imports."""
    try:
        path, _ = QFileDialog.getOpenFileName(
            parent, "Regeln importieren", "", "Zuordnungen und Regeln (*.json *.zip)"
        )
        if not path:
            return None
        source = Path(path)
        if source.suffix.lower() == ".json":
            mappings = [import_mapping(source)]
        elif source.suffix.lower() == ".zip":
            preview, rules = import_bundle(source)
            mappings = ([preview] if preview is not None else []) + rules
        else:
            raise InvoiceError("Bitte eine JSON- oder ZIP-Datei auswählen.")
        count = store.stage(mappings)
        QMessageBox.information(
            parent, "Import gespeichert",
            f"{count} neue Zuordnungen lokal gespeichert. Passende PDFs erhalten sie "
            "als ungeprüfte Vorschau; Werte bleiben bis zur Bestätigung offen.",
        )
        return count
    except (InvoiceError, OSError):
        _error(parent)
        return None


def _export_payload(parent: QWidget | None, payload: bytes, suffix: str, work: Path) -> bool:
    path, _ = QFileDialog.getSaveFileName(
        parent, "Zuordnung exportieren", "", f"{suffix[1:].upper()} (*{suffix})", "",
        QFileDialog.Option.DontConfirmOverwrite,
    )
    if not path:
        return False
    destination = Path(path)
    if not destination.suffix:
        destination = destination.with_suffix(suffix)
    if destination.suffix.lower() != suffix:
        raise InvoiceError(f"Bitte eine {suffix}-Datei wählen.")
    existing = existing_output(destination)
    if existing is not None:
        if suffix == ".json":
            import_mapping(existing.path)
        else:
            import_bundle(existing.path)
        if QMessageBox.question(
            parent, "Datei ersetzen", "Die vorhandene Regeldatei überschreiben?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return False
    if existing is None:
        publish(payload, destination, None, lambda: None, work)
    else:
        publish(payload, destination, None, lambda: None, work, replace=existing)
    return True


def export_mapping(parent: QWidget | None, mapping: Mapping, work: Path) -> bool:
    """Export one mapping as JSON, replacing a rule file only after consent."""
    try:
        return _export_payload(parent, mapping_bytes(mapping), ".json", work)
    except (InvoiceError, OSError):
        _error(parent)
        return False


def export_rules(
    parent: QWidget | None, store: RuleStore, work: Path, preview: Mapping | None = None
) -> bool:
    """Export the optional preview and all confirmed and pending rules as ZIP."""
    try:
        rules = [mapping for _, mapping in (*store.list(), *store.pending())]
        return _export_payload(parent, mapping_bundle(preview, rules), ".zip", work)
    except (InvoiceError, OSError):
        _error(parent)
        return False


def show_version_diff(parent: QWidget | None, before: int, after: int, diff: str) -> None:
    """Show a read-only comparison of two stored revisions."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"Regelvergleich: Version {before} → {after}")
    dialog.resize(850, 600)
    layout = QVBoxLayout(dialog)
    text = QTextEdit(dialog)
    text.setReadOnly(True)
    text.setPlainText(diff or "Keine Unterschiede zwischen den Versionen.")
    layout.addWidget(text)
    dialog.exec()


def _mapping_description(mapping: Mapping) -> tuple[str, str]:
    headers = [field.label for key, field in HEADER.items() if key in mapping["fields"]]
    columns = {key for table in mapping["lines"] for key in table["columns"]}
    positions = [field.label for key, field in LINE.items() if key in columns]
    defaults = [field.label for key, field in (*HEADER.items(), *LINE.items())
                if key in mapping.get("defaults", {})]
    omitted = [field.label for key, field in HEADER.items() if key in mapping.get("omitted", [])]
    categories = (
        ("Felder", headers),
        ("Positionsfelder", positions),
        ("Standardwerte", defaults),
        ("Ausgelassene optionale Felder", omitted),
    )
    names = list(dict.fromkeys(name for _, values in categories for name in values))
    short = ", ".join(names[:2])
    if len(names) > 2:
        short += f" (+{len(names) - 2})"
    details = "\n".join(f"{label}: {', '.join(values)}" for label, values in categories if values)
    return short, details


def _description_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class RuleManagerDialog(QDialog):
    """Manage pending imports and retained revisions without touching invoices."""

    def __init__(
        self,
        parent: QWidget | None,
        store: RuleStore,
        work: Path,
        *,
        preview_import: Callable[[Mapping], None] | None = None,
        replace_rule: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.work = work
        self._preview_import = preview_import
        self._replace_rule = replace_rule
        self.setWindowTitle("Layoutregeln und Versionen")
        self.resize(1100, 700)
        layout = QVBoxLayout(self)
        layout.addWidget(_description_label(
            "Layoutregeln ordnen Rechnungsfelder ihren Stellen im PDF zu. "
            "Hier können Sie Regeln importieren, exportieren, vergleichen, "
            "wiederherstellen und entfernen. Importe bleiben zunächst ungeprüft."
        ))
        actions = QHBoxLayout()
        import_button = QPushButton("Regeln oder ZIP importieren…")
        import_button.clicked.connect(self._import)
        actions.addWidget(import_button)
        export_button = QPushButton("Regeln als ZIP exportieren…")
        export_button.clicked.connect(lambda: export_rules(self, self.store, self.work))
        actions.addWidget(export_button)
        actions.addStretch()
        self.remove_all_button = QPushButton("Alle Regeln löschen")
        self.remove_all_button.clicked.connect(self.remove_all_rules)
        actions.addWidget(self.remove_all_button)
        layout.addLayout(actions)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll)
        close_button = QPushButton("Schließen")
        close_button.clicked.connect(self.accept)
        footer = QHBoxLayout()
        footer.addStretch()
        footer.addWidget(close_button)
        layout.addLayout(footer)
        self.refresh()

    def _run(self, action: Callable[[], None]) -> None:
        try:
            action()
        except (InvoiceError, OSError):
            _error(self)

    def _import(self) -> None:
        if import_rules(self, self.store) is not None:
            self._run(self.refresh)

    def refresh(self) -> None:
        rules = self.store.list()
        imports = self.store.pending()
        retention = self.store.retention()
        self.remove_all_button.setEnabled(bool(rules or imports))
        content = QWidget()
        layout = QVBoxLayout(content)
        setting = QHBoxLayout()
        setting.addWidget(QLabel("Versionen je Regel aufbewahren (3–20):"))
        self.retention = QSpinBox()
        self.retention.setRange(3, 20)
        self.retention.setValue(retention)
        setting.addWidget(self.retention)
        save = QPushButton("Aufbewahrung speichern")
        save.clicked.connect(self.save_retention)
        setting.addWidget(save)
        setting.addStretch()
        layout.addLayout(setting)
        if imports:
            pending = QGroupBox("Importe – ungeprüft")
            pending_layout = QVBoxLayout(pending)
            for key, mapping in imports:
                row = QHBoxLayout()
                short, details = _mapping_description(mapping)
                labels = QVBoxLayout()
                labels.addWidget(_description_label(
                    f"{mapping['selector']['issuer']['text']} · {short}"
                ))
                labels.addWidget(_description_label(details))
                row.addLayout(labels, 1)
                preview = QPushButton("Im PDF prüfen…")
                preview.setEnabled(self._preview_import is not None)
                preview.clicked.connect(lambda _checked=False, k=key: self.preview_pending(k))
                row.addWidget(preview)
                remove = QPushButton("Import entfernen…")
                remove.clicked.connect(lambda _checked=False, k=key: self.remove_import(k))
                row.addWidget(remove)
                pending_layout.addLayout(row)
            layout.addWidget(pending)
        for key, mapping in rules:
            versions = self.store.versions(key)
            short, details = _mapping_description(mapping)
            group = QGroupBox(
                f"{mapping['selector']['issuer']['text']} · {short} "
                f"· {len(versions)} Version(en)"
            )
            group_layout = QVBoxLayout(group)
            group_layout.addWidget(_description_label(details))
            row = QHBoxLayout()
            row.addWidget(QLabel("Vergleichen:"))
            first = QComboBox()
            second = QComboBox()
            restore = QComboBox()
            for version in versions:
                for combo in (first, second, restore):
                    combo.addItem(str(version.revision), version.revision)
            first.setCurrentIndex(max(0, len(versions) - 2))
            second.setCurrentIndex(len(versions) - 1)
            restore.setCurrentIndex(len(versions) - 1)
            row.addWidget(first)
            row.addWidget(QLabel("mit"))
            row.addWidget(second)
            compare = QPushButton("Vergleichen")
            compare.clicked.connect(
                lambda _checked=False, k=key, a=first, b=second:
                    self.compare_versions(k, a.currentData(), b.currentData())
            )
            row.addWidget(compare)
            row.addStretch()
            group_layout.addLayout(row)
            row = QHBoxLayout()
            row.addWidget(QLabel("Wiederherstellen:"))
            row.addWidget(restore)
            restore_button = QPushButton("Als neue Version wiederherstellen…")
            restore_button.clicked.connect(
                lambda _checked=False, k=key, r=restore: self.restore_version(k, r.currentData())
            )
            row.addWidget(restore_button)
            row.addStretch()
            group_layout.addLayout(row)
            row = QHBoxLayout()
            export = QPushButton("JSON exportieren…")
            export.clicked.connect(
                lambda _checked=False, m=mapping: export_mapping(self, m, self.work)
            )
            row.addWidget(export)
            remove = QPushButton("Alle Versionen entfernen…")
            remove.clicked.connect(lambda _checked=False, k=key: self.remove_rule(k))
            row.addWidget(remove)
            replace = QPushButton("Durch aktuelles Layout ersetzen…")
            replace.setEnabled(self._replace_rule is not None)
            replace.clicked.connect(lambda _checked=False, k=key: self.replace_current(k))
            row.addWidget(replace)
            row.addStretch()
            group_layout.addLayout(row)
            layout.addWidget(group)
        if not rules:
            layout.addWidget(QLabel("Keine bestätigten Layoutregeln gespeichert."))
        layout.addStretch()
        self.scroll.setWidget(content)

    def save_retention(self) -> None:
        def save() -> None:
            count = self.retention.value()
            if count < self.store.retention() and not self._confirm(
                "Regelversionen", "Ältere Versionen können sofort gelöscht werden. Fortfahren?"
            ):
                return
            self.store.set_retention(count)
            self.refresh()
        self._run(save)

    def _confirm(self, title: str, message: str) -> bool:
        return QMessageBox.question(
            self, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def remove_import(self, key: str) -> None:
        def remove() -> None:
            if self._confirm("Import entfernen", "Ungeprüften Import entfernen?"):
                self.store.remove_pending(key)
                self.refresh()
        self._run(remove)

    def remove_rule(self, key: str) -> None:
        def remove() -> None:
            if self._confirm("Regel entfernen", f"Regel {key[:12]} und alle Versionen löschen?"):
                self.store.remove(key)
                self.refresh()
        self._run(remove)

    def remove_all_rules(self) -> None:
        def remove() -> None:
            if self._confirm(
                "Alle Regeln löschen",
                "Alle gespeicherten Regeln, ihre Versionen und Prioritäten sowie alle ungeprüften "
                "Importe endgültig löschen? Dies betrifft alle Aussteller. PDFs bleiben unverändert.",
            ):
                self.store.remove_all()
                self.refresh()
        self._run(remove)

    def preview_pending(self, key: str) -> None:
        def preview() -> None:
            mapping = next((item for item_key, item in self.store.pending() if item_key == key), None)
            if mapping is None:
                raise InvoiceError("Import existiert nicht mehr.")
            if self._preview_import is not None:
                self._preview_import(mapping)
        self._run(preview)

    def replace_current(self, key: str) -> None:
        def replace() -> None:
            if self._replace_rule is not None:
                self._replace_rule(key)
                self.refresh()
        self._run(replace)

    def compare_versions(self, key: str, before: int, after: int) -> None:
        def compare() -> None:
            versions = {version.revision: version for version in self.store.versions(key)}
            if before not in versions or after not in versions:
                raise InvoiceError("Zwei vorhandene Versionen auswählen.")
            show_version_diff(
                self, before, after, mapping_diff(versions[before].mapping, versions[after].mapping)
            )
        self._run(compare)

    def restore_version(self, key: str, revision: int) -> None:
        def restore() -> None:
            self.store.restore(key, revision)
            self.refresh()
        self._run(restore)


def show_rule_manager(
    parent: QWidget | None,
    store: RuleStore,
    work: Path,
    *,
    preview_import: Callable[[Mapping], None] | None = None,
    replace_rule: Callable[[str], None] | None = None,
) -> None:
    """Open the manager; callbacks must confirm replacing document input or a rule."""
    try:
        RuleManagerDialog(
            parent, store, work, preview_import=preview_import, replace_rule=replace_rule
        ).exec()
    except (InvoiceError, OSError):
        _error(parent)
