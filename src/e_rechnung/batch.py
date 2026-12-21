"""Batch state and local approval lifecycle, independent of Tk."""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from threading import Event

from .extract import FieldReview, Review, Row, geometry, matches, proposals
from .invoice import (
    HEADER, Draft, FieldRef, FieldValidationError, InvoiceError, Origin, Status, Value, reconcile,
)
from .mappings import Mapping
from .pdf import PdfSource

MAX_BATCH = 50
logger = logging.getLogger(__name__)


class Canceled(InvoiceError):
    """A cooperative cancellation requested by the user."""


def check_canceled(cancel: Event) -> None:
    """Abort at the next safe boundary without treating cancellation as failure."""
    if cancel.is_set():
        raise Canceled("Abgebrochen.")


class State(StrEnum):
    """Internal state displayed independently for each document."""

    PENDING = "wartet"
    REVIEW = "prüfbedürftig"
    APPROVABLE = "freigabefähig"
    EXPORTED = "exportiert"
    FAILED = "fehlgeschlagen"
    CANCELED = "abgebrochen"


@dataclass
class Document:
    """One local PDF and its in-memory review state."""

    path: Path
    state: State = State.PENDING
    source: PdfSource | None = None
    rows: tuple[Row, ...] = ()
    review: Review | None = None
    draft: Draft = field(default_factory=lambda: Draft({}, ()))
    imported: Mapping | None = None
    manual_mappings: dict[str, Mapping] = field(default_factory=dict)
    message: str = ""
    pdfa: str = "ungeprüft"
    fidelity: str = "ungeprüft"
    xml: str = "ungeprüft"
    ignored: set[str] = field(default_factory=set)
    learned_ignored: set[str] = field(default_factory=set)
    empty_ignored: set[str] = field(default_factory=set)
    invalid_fields: tuple[FieldRef, ...] = ()

    def apply_review(self, review: Review) -> None:
        """Seed a clean draft only from unambiguous already learned values."""
        self.review = review
        self.draft = Draft(_confirmed(review.header), tuple(_confirmed(line) for line in review.lines))
        self.ignored.clear()
        self.learned_ignored.clear()
        self.empty_ignored.clear()
        self.manual_mappings.clear()
        self.refresh_readiness()

    def apply_omission_rules(self, learned: Iterable[Mapping]) -> None:
        """Apply trusted omissions only when no value has been detected."""
        if self.review is None:
            return
        for mapping in learned:
            if not matches(self.rows, mapping):
                continue
            for key in mapping.get("omitted", []):
                if (key in HEADER and not HEADER[key].required and key not in self.draft.header
                        and not self.review.header.get(key, FieldReview(Status.MISSING)).candidates):
                    self.ignored.add(key)
                    self.learned_ignored.add(key)
                    self.empty_ignored.add(key)
        self.refresh_readiness()

    def update_review(self, review: Review) -> None:
        """Reopen absence-based omissions when a later review finds a value."""
        found = {key for key in self.empty_ignored
                 if review.header.get(key, FieldReview(Status.MISSING)).candidates}
        self.ignored.difference_update(found)
        self.learned_ignored.difference_update(found)
        self.empty_ignored.difference_update(found)
        self.review = review

    def refresh_readiness(self) -> None:
        """Flag remaining candidate decisions even for otherwise optional header fields."""
        self.invalid_fields = ()
        try:
            reconcile(self.draft)
            if self.review is not None:
                unresolved = [
                    key for key, field in self.review.header.items()
                    if field.candidates and key not in self.draft.header and key not in self.ignored
                ]
                if unresolved:
                    key = unresolved[0]
                    raise FieldValidationError(
                        f"Vorschlag für {key} bestätigen oder ausdrücklich auslassen.", (-1, key),
                    )
        except InvoiceError as exc:
            self.state, self.message = State.REVIEW, str(exc)
            if isinstance(exc, FieldValidationError):
                self.invalid_fields = exc.fields
        else:
            self.state, self.message = State.APPROVABLE, "Fachdaten vollständig; Normprüfung folgt beim Export."


def _confirmed(fields: dict[str, FieldReview]) -> dict[str, Value]:
    return {
        key: Value(field.candidates[0].text, field.candidates[0].source, Status.CONFIRMED)
        for key, field in fields.items() if field.state == Status.CONFIRMED
    }


def queue_documents(paths: Iterable[Path]) -> list[Document]:
    """Enforce the complete batch limit before any file access."""
    selected = list(paths)
    if not 1 <= len(selected) <= MAX_BATCH:
        raise InvoiceError(f"1 bis {MAX_BATCH} PDFs wählen; keine Datei wurde übernommen.")
    if len({str(path).casefold() for path in selected}) != len(selected):
        raise InvoiceError("Auswahl enthält doppelte Dateinamen; keine Datei übernommen.")
    return [Document(path) for path in selected]


def _matching_import(rows: tuple[Row, ...], imports: Iterable[Mapping]) -> Mapping | None:
    """Pick the most specific stored import whose issuer and layout anchors fit."""
    return max(
        (mapping for mapping in imports if matches(rows, mapping)),
        key=lambda mapping: len(mapping["fields"])
        + sum(len(table["columns"]) for table in mapping["lines"]),
        default=None,
    )


def inspect_batch(
    documents: list[Document], learned: list[Mapping], cancel: Event,
    notify: Callable[[int, Document], None], imports: Iterable[Mapping] = (),
    preferences: dict[str, set[tuple[str, str]]] | None = None,
) -> None:
    """Read each document independently and report progress, even after a bad PDF.

    Stored imports only become an unconfirmed preview; they never confirm values.
    """
    learned = tuple(learned)
    imports = tuple(imports)
    for index, document in enumerate(documents):
        if cancel.is_set():
            document.state = State.CANCELED
        else:
            try:
                document.source, raw = PdfSource.open(document.path)
                document.rows = geometry(raw)
                document.imported = _matching_import(document.rows, imports)
                document.apply_review(proposals(document.rows, learned, document.imported, preferences))
                document.apply_omission_rules(learned)
            except InvoiceError as exc:
                document.state, document.message = State.FAILED, str(exc)
            except Exception as exc:
                logger.error("document_error stage=inspection type=%s", type(exc).__name__)
                document.state, document.message = State.FAILED, "Dokument konnte nicht gelesen werden."
        notify(index, document)


def chosen(text: str, review: FieldReview) -> Value:
    """Attach a precise PDF source only when the chosen value has one evidence location."""
    origins = {candidate.source for candidate in review.candidates if candidate.text == text}
    return Value(text, origins.pop() if len(origins) == 1 else Origin("manual"), Status.CONFIRMED)
