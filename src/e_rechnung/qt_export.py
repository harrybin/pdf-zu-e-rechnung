"""Export orchestration shared by the Qt interface and its worker."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock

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
    warnings: tuple[tuple[str, tuple[str, ...]], ...] = ()


def export_documents(
    ready: list[tuple[int, Document]],
    destination: Path,
    validator: XmlValidator,
    tools: PdfTools | None,
    xml_only: bool,
    work: Path,
    cancel: Event,
    notify: Callable[[int], None],
    review: VisualReview | None,
    choose_name: ChooseOutputName | None = None,
    protected: tuple[Path, ...] = (),
    *,
    parallel: bool = False,
    on_progress: Callable[[int, int | None, str | None], None] | None = None,
) -> ExportSummary:
    """Run the existing fail-closed export separately for each approved document."""
    completed = 0
    progress_lock = Lock()

    def report(position: int | None, step: str | None) -> None:
        nonlocal completed
        with progress_lock:
            if position is None:
                completed += 1
            if on_progress is not None:
                on_progress(completed, position, step)

    def export_one(item: tuple[int, tuple[int, Document]]) -> tuple[str, ...]:
        position, (index, doc) = item
        report(position, "Export wird vorbereitet…")
        if doc.source is None:
            doc.state, doc.message = State.FAILED, "Original nicht mehr verfügbar; neu laden."
            notify(index)
            report(None, None)
            return ()

        def progress(text: str) -> None:
            if text.startswith("CII geprüft"):
                doc.xml = "bestanden"
            elif text.startswith("PDF/A-3b: "):
                doc.pdfa = text.split(": ", 1)[1]
            elif text.startswith("Inhaltstreue: "):
                doc.fidelity = text.split(": ", 1)[1]
            else:
                report(position, text)
                return
            notify(index)

        rules = ()
        try:
            check_canceled(cancel)
            doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
            result = export(
                doc.source, doc.draft, destination, validator, tools=tools,
                xml_only=xml_only, work_directory=work, progress=progress,
                check_cancel=lambda: check_canceled(cancel), review=review, choose_name=choose_name,
                protected=protected,
            )
            doc.state = State.EXPORTED
            doc.message = ("CII geprüft, kein PDF: " if xml_only else "Hybrid geprüft: ") + result.path.name
            rules = (*result.xml.profile_warnings, *result.xml.cen_warnings)
            if rules:
                doc.xml = "bestanden mit Warnungen"
                doc.message += f" · Warnungen: {', '.join(rules[:8])}"
        except (Canceled, OutputNameCanceled):
            doc.state, doc.message = State.CANCELED, "Abgebrochen; keine neue Datei."
        except InvoiceError as exc:
            doc.state, doc.message = State.FAILED, str(exc)
        except Exception as exc:
            logger.error("document_error stage=export type=%s", type(exc).__name__)
            doc.state, doc.message = State.FAILED, "Prüfung fehlgeschlagen; keine neue Datei."
        notify(index)
        report(None, None)
        return rules

    items = list(enumerate(ready, 1))
    stems = {(doc.source.path if doc.source else doc.path).stem.casefold() for _, doc in ready}
    if parallel and review is None and choose_name is None and len(ready) > 1 and len(stems) == len(ready):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(export_one, items))
    else:
        results = [export_one(item) for item in items]
    succeeded = sum(doc.state == State.EXPORTED for _, doc in ready)
    canceled = sum(doc.state == State.CANCELED for _, doc in ready)
    failures = [(doc.path.name, doc.message) for _, doc in ready if doc.state == State.FAILED]
    warnings = [(doc.path.name, rules) for (_, doc), rules in zip(ready, results, strict=True) if rules]
    text_mismatch = any(
        doc.state == State.FAILED
        and doc.message.startswith("Inhaltstreue fehlgeschlagen: Text unterscheidet sich")
        for _, doc in ready
    )
    return ExportSummary(succeeded, len(failures), canceled, text_mismatch, tuple(failures), tuple(warnings))
