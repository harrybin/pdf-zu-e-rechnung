"""Export orchestration shared by the Qt interface and its worker."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .batch import Canceled, Document, State, check_canceled
from .cii import XmlValidator
from .invoice import InvoiceError
from .pdf import ChooseOutputName, OutputNameCanceled, PdfTools, VisualReview, export

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExportSummary:
    succeeded: int
    failed: int
    canceled: int
    text_mismatch: bool
    failures: tuple[tuple[str, str], ...] = ()


def export_documents(
    ready: list[tuple[int, Document]],
    destination: Path,
    validator: XmlValidator,
    tools: PdfTools | None,
    xml_only: bool,
    work: Path,
    cancel: Event,
    notify: Callable[[int], None],
    review: VisualReview,
    choose_name: ChooseOutputName | None = None,
    protected: tuple[Path, ...] = (),
) -> ExportSummary:
    """Run the existing fail-closed export separately for each approved document."""
    succeeded = failed = canceled = 0
    failures: list[tuple[str, str]] = []
    for index, doc in ready:
        if doc.source is None:
            doc.state, doc.message = State.FAILED, "Original nicht mehr verfügbar; neu laden."
            failed += 1
            failures.append((doc.path.name, doc.message))
            notify(index)
            continue

        def progress(text: str, i: int = index, current: Document = doc) -> None:
            if text.startswith("CII geprüft"):
                current.xml = "bestanden"
            elif text.startswith("PDF/A-3b: "):
                current.pdfa = text.split(": ", 1)[1]
            elif text.startswith("Inhaltstreue: "):
                current.fidelity = text.split(": ", 1)[1]
            notify(i)

        try:
            doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
            result = export(
                doc.source, doc.draft, destination, validator, tools=tools,
                xml_only=xml_only, work_directory=work, progress=progress,
                check_cancel=lambda: check_canceled(cancel), review=review, choose_name=choose_name,
                protected=protected,
            )
            doc.state = State.EXPORTED
            succeeded += 1
            doc.message = ("CII geprüft, kein PDF: " if xml_only else "Hybrid geprüft: ") + result.path.name
            warnings = (*result.xml.profile_warnings, *result.xml.cen_warnings)
            if warnings:
                doc.xml = "bestanden mit Warnungen"
                doc.message += f" · Warnungen: {', '.join(warnings[:8])}"
        except (Canceled, OutputNameCanceled):
            doc.state, doc.message = State.CANCELED, "Abgebrochen; keine neue Datei."
            canceled += 1
        except InvoiceError as exc:
            doc.state, doc.message = State.FAILED, str(exc)
            failed += 1
            failures.append((doc.path.name, doc.message))
        except Exception as exc:
            logger.error("document_error stage=export type=%s", type(exc).__name__)
            doc.state, doc.message = State.FAILED, "Prüfung fehlgeschlagen; keine neue Datei."
            failed += 1
            failures.append((doc.path.name, doc.message))
        notify(index)
    text_mismatch = any(
        doc.state == State.FAILED
        and doc.message.startswith("Inhaltstreue fehlgeschlagen: Text unterscheidet sich")
        for _, doc in ready
    )
    return ExportSummary(succeeded, failed, canceled, text_mismatch, tuple(failures))
