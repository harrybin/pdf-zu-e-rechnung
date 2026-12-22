"""Local PDF input boundaries, PDF/A conversion and fail-closed publication."""

import ctypes
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock

import pypdfium2 as pdfium
import pdfplumber
from facturx import generate_from_file
from PIL import Image, ImageChops, ImageFilter
from pdfminer.pdfparser import PDFSyntaxError
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from .cii import XmlReport, XmlValidator, cii_bytes, manifest, xml_tree
from .invoice import Draft, InvoiceError, reconcile

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PAGES = 100
PDF_TOOL_TIMEOUT = 60
MAX_RENDER_PIXELS = 18_000_000
_PDFIUM = Lock()
Progress = Callable[[str], None]


@dataclass(frozen=True)
class PdfComparison:
    verdict: str
    pages: int
    text_mismatch_pages: tuple[int, ...] = ()


@dataclass(frozen=True)
class VisualReviewResult:
    approved: bool
    ignore_text_pages: tuple[int, ...] = ()


VisualReview = Callable[[Path, Path, int, tuple[int, ...]], VisualReviewResult]


class OutputExists(InvoiceError):
    """The output name collides with an existing file."""


class OutputNameCanceled(InvoiceError):
    """The user declined to choose an alternative output name."""


@dataclass(frozen=True)
class ExistingOutput:
    path: Path
    identity: tuple[int, int, int, int, int]


@dataclass(frozen=True)
class OutputOverwrite:
    approved: ExistingOutput


ChooseOutputName = Callable[[Path], str | OutputOverwrite | None]


def existing_output(destination: Path) -> ExistingOutput | None:
    """Identify a single ordinary, unlinked local output without following redirects."""
    directory = local_directory(destination.parent)
    matches = [path for path in directory.iterdir() if path.name.casefold() == destination.name.casefold()]
    if not matches:
        return None
    if len(matches) != 1:
        raise InvoiceError("Mehrere Dateien mit diesem Namen; bitte einen anderen Namen wählen.")
    path = matches[0]
    try:
        stat = path.lstat()
        if (path.is_symlink() or not path.is_file() or stat.st_nlink != 1
                or getattr(stat, "st_file_attributes", 0) & 0x400):
            raise InvoiceError("Verlinkte oder umgeleitete Dateien dürfen nicht ersetzt werden.")
        return ExistingOutput(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    except OSError as exc:
        raise InvoiceError("Bestehende Datei konnte nicht geprüft werden.") from exc


def _output_registry(work: Path) -> Path:
    path = local_directory(work) / "output-history.sqlite"
    if path.is_symlink() or path.exists() and (
        path.stat().st_nlink != 1 or getattr(path.lstat(), "st_file_attributes", 0) & 0x400
    ):
        raise InvoiceError("Das Ausgabeverzeichnis ist umgeleitet.")
    return path


def _output_key(path: Path) -> str:
    return sha256(str(path.absolute()).casefold().encode("utf-8")).hexdigest()


def _fidelity_settings(work: Path) -> Path:
    directory = local_directory(work)
    path = directory / "fidelity-settings.sqlite"
    if path.is_symlink() or path.exists() and (
        path.stat().st_nlink != 1 or getattr(path.lstat(), "st_file_attributes", 0) & 0x400
    ):
        raise InvoiceError("Die Einstellungen für den Seitenvergleich sind umgeleitet.")
    return path


def _fidelity_source_key(path: Path, digest: str) -> str:
    identity = f"{path.absolute()}\\0{digest}".casefold().encode("utf-8")
    return sha256(identity).hexdigest()


def ignored_text_pages(path: Path, digest: str, work: Path) -> tuple[int, ...]:
    """Return user-confirmed text-comparison exclusions for this exact PDF source."""
    try:
        database = _fidelity_settings(work)
        if not database.exists():
            return ()
        with closing(sqlite3.connect(database, timeout=3)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ignored_text_pages "
                "(source_key TEXT NOT NULL, page INTEGER NOT NULL CHECK (page BETWEEN 1 AND 100), "
                "PRIMARY KEY (source_key, page))"
            )
            rows = connection.execute(
                "SELECT page FROM ignored_text_pages WHERE source_key=? ORDER BY page",
                (_fidelity_source_key(path, digest),),
            ).fetchall()
        pages = tuple(row[0] for row in rows)
        if any(type(page) is not int or not 1 <= page <= MAX_PAGES for page in pages):
            raise InvoiceError("Einstellungen für den Seitenvergleich enthalten ungültige Seiten.")
        return pages
    except InvoiceError:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise InvoiceError("Einstellungen für den Seitenvergleich konnten nicht gelesen werden.") from exc


def save_ignored_text_pages(path: Path, digest: str, pages: tuple[int, ...], work: Path) -> None:
    """Persist only page exclusions explicitly selected during a successful visual review."""
    if any(type(page) is not int or not 1 <= page <= MAX_PAGES for page in pages):
        raise InvoiceError("Einstellungen für den Seitenvergleich enthalten ungültige Seiten.")
    try:
        with closing(sqlite3.connect(_fidelity_settings(work), timeout=3)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ignored_text_pages "
                "(source_key TEXT NOT NULL, page INTEGER NOT NULL CHECK (page BETWEEN 1 AND 100), "
                "PRIMARY KEY (source_key, page))"
            )
            connection.executemany(
                "INSERT OR IGNORE INTO ignored_text_pages VALUES (?, ?)",
                [(_fidelity_source_key(path, digest), page) for page in pages],
            )
    except (OSError, sqlite3.Error) as exc:
        raise InvoiceError("Einstellungen für den Seitenvergleich konnten nicht gespeichert werden.") from exc


def clear_ignored_text_pages(path: Path, digest: str, work: Path) -> None:
    """Restore all-page text comparison for one unchanged source PDF."""
    try:
        database = _fidelity_settings(work)
        if not database.exists():
            return
        with closing(sqlite3.connect(database, timeout=3)) as connection, connection:
            connection.execute(
                "DELETE FROM ignored_text_pages WHERE source_key=?",
                (_fidelity_source_key(path, digest),),
            )
    except (OSError, sqlite3.Error) as exc:
        raise InvoiceError("Einstellungen für den Seitenvergleich konnten nicht gelöscht werden.") from exc


def registered_output(target: Path, work: Path, protected: tuple[Path, ...] = ()) -> ExistingOutput | None:
    """Return a previously published unchanged PDF only if it is not an input."""
    existing = existing_output(target)
    if existing is None or existing.path.suffix.casefold() != ".pdf":
        return None
    for source in protected:
        if (existing.path == source or str(existing.path).casefold() == str(source.absolute()).casefold()
                or source.exists() and existing.path.samefile(source)):
            return None
    database = _output_registry(work)
    if not database.exists():
        return None
    try:
        with closing(sqlite3.connect(database)) as connection:
            row = connection.execute(
                "SELECT digest FROM outputs WHERE path_key=?", (_output_key(existing.path),)
            ).fetchone()
        if row is None:
            return None
        with existing.path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        return existing if row[0] == digest and existing_output(target) == existing else None
    except (OSError, sqlite3.Error) as exc:
        raise InvoiceError("Registrierte Ausgabe konnte nicht geprüft werden.") from exc


def _register_output(target: Path, payload: bytes, work: Path) -> None:
    try:
        with closing(sqlite3.connect(_output_registry(work))) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS outputs (path_key TEXT PRIMARY KEY, digest TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT OR REPLACE INTO outputs VALUES (?, ?)",
                (_output_key(target), sha256(payload).hexdigest()),
            )
    except (InvoiceError, OSError, sqlite3.Error) as exc:
        raise InvoiceError("PDF erstellt, aber nicht für späteres Überschreiben registriert.") from exc


# Vendor diagnostics can contain paths, invoice fields and PDF content.
for _logger in ("factur-x", "facturx", "pypdf", "pdfminer"):
    logging.getLogger(_logger).disabled = True
    logging.getLogger(_logger).propagate = False
    # Child loggers inherit this effective level, so their records are dropped too.
    logging.getLogger(_logger).setLevel(logging.CRITICAL + 1)


def local_directory(path: Path) -> Path:
    """Resolve a local directory, excluding known network and synchronization roots."""
    try:
        directory = path.resolve(strict=True)
    except OSError as exc:
        raise InvoiceError("Lokalen Arbeits- oder Ausgabeordner auswählen.") from exc
    parts = {piece.casefold() for piece in directory.parts}
    if (not directory.is_dir()
            or any(part.startswith(("onedrive", "dropbox", "icloud")) for part in parts)
            or parts & {"cloudstorage", "mobile documents", "google drive", "nextcloud"}):
        raise InvoiceError("Ordner muss lokal und nicht synchronisiert sein.")
    if sys.platform == "win32":
        if str(directory).startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(directory.anchor) != 3:
            raise InvoiceError("Nur feste lokale Laufwerke sind zulässig.")
    if sys.platform == "darwin" and {"volumes", "network"} & parts:
        raise InvoiceError("Für den Pilot einen lokalen Ordner außerhalb von /Volumes wählen.")
    return directory


def app_directory() -> Path:
    """Use a local user data directory rather than the folder holding input PDFs."""
    parent = (Path(os.environ["LOCALAPPDATA"]) if sys.platform == "win32"
              else Path.home() / "Library" / "Application Support")
    root = local_directory(parent) / "PDF-zu-E-Rechnung"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & 0x400:
        raise InvoiceError("Der Appdatenordner darf nicht umgeleitet sein.")
    return local_directory(root)


STAGING = re.compile(r"\.e-rechnung-[A-Za-z0-9_]{1,40}\.tmp")


def _journal_staging(journal: Path, temporary: Path) -> Path:
    entry = journal / f"staging-{os.getpid()}-{temporary.name[12:-4]}.txt"
    entry.write_text(str(temporary), encoding="utf-8")
    return entry


def _recover_staging(directory: Path) -> None:
    """Remove publication staging files left in output folders by crashed processes."""
    for entry in directory.glob("staging-*.txt"):
        match = re.fullmatch(r"staging-([1-9][0-9]{0,9})-[A-Za-z0-9_]{1,40}\.txt", entry.name)
        if not match or entry.is_symlink() or _is_running(int(match[1])):
            continue
        try:
            staged = Path(entry.read_text(encoding="utf-8").strip())
            if (staged.is_absolute() and STAGING.fullmatch(staged.name)
                    and not staged.is_symlink() and staged.is_file()):
                staged.unlink()
            entry.unlink()
        except (OSError, UnicodeError):
            continue


def recover_work(directory: Path) -> int:
    """Recover only this app's known scratch files; return folders left for manual review."""
    directory = local_directory(directory)
    _recover_staging(directory)
    skipped = 0
    for scratch in directory.iterdir():
        match = re.fullmatch(r"job-([1-9][0-9]{0,9})-[a-z0-9_]{8}", scratch.name)
        if not match or scratch.is_symlink() or not scratch.is_dir() or scratch.resolve() != scratch:
            continue
        if getattr(scratch.lstat(), "st_file_attributes", 0) & 0x400:
            continue
        if _is_running(int(match[1])):
            continue
        try:
            files = list(scratch.iterdir())
            known = {
                "original.pdf", "basis.pdf", "unadjusted.pdf", "hybrid.pdf", "profile.icc", "pdfa.ps",
            }
            if any(path.name not in known or path.is_symlink() or not path.is_file() for path in files):
                skipped += 1
                continue
            for path in files:
                path.unlink()
            scratch.rmdir()
        except OSError:
            skipped += 1
    return skipped


def _is_running(pid: int) -> bool:
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if handle:
            kernel.CloseHandle(handle)
            return True
        return ctypes.get_last_error() != 87
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        return True
    return True


def _signature(node: object) -> bool:
    """Detect signature fields or values, including /FT inherited from parents."""
    seen: set[int] = set()
    current = node
    while current is not None and id(current) not in seen and len(seen) < 64:
        seen.add(id(current))
        current = current.get_object() if hasattr(current, "get_object") else current
        if not hasattr(current, "get"):
            return False
        value = current.get("/V")
        value = value.get_object() if hasattr(value, "get_object") else value
        if current.get("/FT") == "/Sig" or (hasattr(value, "get") and value.get("/Type") == "/Sig"):
            return True
        if current.get("/FT") is not None:
            return False
        current = current.get("/Parent")
    return False


def _fields(nodes: object, depth: int = 0) -> Iterator[object]:
    if depth > 32 or nodes is None:
        return
    for node in nodes.get_object() if hasattr(nodes, "get_object") else nodes:
        item = node.get_object()
        yield item
        yield from _fields(item.get("/Kids"), depth + 1)


def _validate_input(reader: PdfReader) -> None:
    if reader.is_encrypted:
        raise InvoiceError("Verschlüsseltes PDF wird nicht unterstützt.")
    root = reader.root_object
    form = root.get("/AcroForm")
    form = form.get_object() if form is not None else None
    annotations = [
        annotation.get_object()
        for page in reader.pages
        for annotation in (page.get("/Annots") or ())
    ]
    if "/Perms" in root or (form is not None and int(form.get("/SigFlags", 0)) & 1) or any(
        _signature(field) for field in _fields(form.get("/Fields") if form is not None else None)
    ) or any(_signature(annotation) for annotation in annotations
             if annotation.get("/Subtype") == "/Widget"):
        raise InvoiceError("Signiertes PDF oder Signaturfeld: Original nicht umwandeln.")
    if "/AF" in root or "/Collection" in root or (
        "/Names" in root and "/EmbeddedFiles" in root["/Names"]
    ) or any(annotation.get("/Subtype") == "/FileAttachment" for annotation in annotations):
        raise InvoiceError("PDF mit Anlagen oder strukturiertem Beleg wird nicht umgewandelt.")
    if not 1 <= len(reader.pages) <= MAX_PAGES:
        raise InvoiceError(f"PDF muss 1 bis {MAX_PAGES} Seiten haben.")


@dataclass(frozen=True)
class PdfSource:
    """Keep the original's identity and ensure reviewed bytes are used at export."""

    path: Path
    digest: str

    @classmethod
    def open(cls, path: Path) -> tuple["PdfSource", bytes]:
        """Validate input type and bounds, returning a read-only snapshot."""
        try:
            path = local_directory(path.parent) / path.name
            path = path.resolve(strict=True)
            local_directory(path.parent)
            if path.suffix.casefold() != ".pdf" or not path.is_file():
                raise InvoiceError("Eine normale PDF-Datei auswählen.")
            if path.stat().st_size > MAX_PDF_BYTES:
                raise InvoiceError("PDF überschreitet 50 MiB.")
            with path.open("rb") as stream:
                data = stream.read(MAX_PDF_BYTES + 1)
            if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
                raise InvoiceError("Ungültiges PDF oder PDF größer als 50 MiB.")
            with BytesIO(data) as stream:
                _validate_input(PdfReader(stream, strict=False))
        except (OSError, PdfReadError, ValueError, RecursionError, KeyError,
                TypeError, AttributeError) as exc:
            if isinstance(exc, InvoiceError):
                raise
            raise InvoiceError("PDF beschädigt oder nicht lesbar.") from exc
        return cls(path, sha256(data).hexdigest()), data

    def unchanged(self) -> bytes:
        """Refuse to export if the original changed after extraction."""
        current, data = self.open(self.path)
        if current.digest != self.digest or current.path != self.path:
            raise InvoiceError("Original wurde seit der Prüfung geändert; neu laden.")
        return data


@dataclass(frozen=True)
class PdfTools:
    """Absolute paths to local tools; a converter is optional for existing PDF/A-3b."""

    java: Path
    verapdf: Path
    ghostscript: Path | None = None
    icc: Path | None = None

    @classmethod
    def discover(cls, runtime: Path) -> "PdfTools":
        """Discover the pinned Windows pilot layout or user-configured external tools."""
        java = os.environ.get("ERECHNUNG_JAVA") or shutil.which("java")
        if not java:
            raise InvoiceError("Hybrid nicht verfügbar: Lokale Java-Laufzeit fehlt.")

        def find(variable: str, fallback: Path) -> Path | None:
            candidate = Path(os.environ.get(variable, fallback)).resolve()
            if not candidate.is_file():
                return None
            local_directory(candidate.parent)
            return candidate

        java_path = Path(java).resolve()
        if not java_path.is_file():
            raise InvoiceError("Hybrid nicht verfügbar: Lokale Java-Laufzeit fehlt.")
        local_directory(java_path.parent)
        releases = manifest()["tools"]
        specification = releases["veraPDF"]
        vera = find("ERECHNUNG_VERAPDF_JAR", runtime / specification["local_path"])
        if vera is None:
            raise InvoiceError(
                "Hybrid nicht verfügbar: Lokale veraPDF-CLI-JAR fehlt. "
                "App erneut installieren oder Validierungsressourcen laut Handbuch einrichten; "
                "konfigurierte Ressourcenpfade prüfen."
            )
        try:
            with vera.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != specification["sha256"]:
                    raise InvoiceError("Hybrid nicht verfügbar: SHA-256 der veraPDF-CLI-JAR stimmt nicht.")
        except OSError as exc:
            raise InvoiceError("Hybrid nicht verfügbar: veraPDF-CLI-JAR nicht lesbar.") from exc
        ghost_spec = releases["Ghostscript Windows AMD64"]
        icc_spec = releases["Ghostscript sRGB ICC"]
        ghost = find("ERECHNUNG_GHOSTSCRIPT", runtime / ghost_spec["local_path"])
        icc = find("ERECHNUNG_ICC", runtime / icc_spec["local_path"])
        if sys.platform != "win32" and ghost is not None and ghost.suffix.casefold() == ".exe":
            ghost = None
        # Pinned layout files must match the manifest; explicit overrides are user-owned tools.
        pinned = [(ghost, ghost_spec["sha256"], "ERECHNUNG_GHOSTSCRIPT"),
                  (icc, icc_spec["sha256"], "ERECHNUNG_ICC")]
        if ghost is not None and "ERECHNUNG_GHOSTSCRIPT" not in os.environ:
            pinned.append((ghost.with_name("gsdll64.dll"), ghost_spec["dll_sha256"], "ERECHNUNG_GHOSTSCRIPT"))
        for path, expected, variable in pinned:
            if path is None or variable in os.environ:
                continue
            try:
                with path.open("rb") as stream:
                    if file_digest(stream, "sha256").hexdigest() != expected:
                        raise InvoiceError(f"Hybrid nicht verfügbar: SHA-256 von {path.name} stimmt nicht.")
            except OSError as exc:
                raise InvoiceError(f"Hybrid nicht verfügbar: {path.name} nicht lesbar.") from exc
        return cls(java_path, vera, ghost, icc)


def _run(arguments: list[str], cwd: Path, label: str) -> subprocess.CompletedProcess:
    env = {
        key: value for key, value in os.environ.items()
        if key.upper() not in {
            "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH",
            "GS_OPTIONS", "GS_LIB", "GS_FONTPATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES",
        }
    }
    env.update(TMP=str(cwd), TEMP=str(cwd), TMPDIR=str(cwd))
    try:
        return subprocess.run(arguments, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=PDF_TOOL_TIMEOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    except subprocess.TimeoutExpired as exc:
        raise InvoiceError(f"{label}: Zeitlimit von {PDF_TOOL_TIMEOUT} Sekunden überschritten.") from exc
    except OSError as exc:
        raise InvoiceError(f"{label}: Lokales Werkzeug konnte nicht gestartet werden.") from exc


def pdfa_valid(path: Path, tools: PdfTools) -> bool:
    """Return a real PDF/A-3b verdict; missing or inconsistent reports are errors."""
    result = _run([
        str(tools.java), f"-Djava.io.tmpdir={path.parent}", "-Djavax.xml.accessExternalDTD=",
        "-Djavax.xml.accessExternalSchema=", "-Djavax.xml.accessExternalStylesheet=",
        "-jar", str(tools.verapdf),
        "--format", "xml", "--flavour", "3b", str(path),
    ], path.parent, "veraPDF")
    if not result.stdout or len(result.stdout) > 10 * 1024 * 1024:
        raise InvoiceError("veraPDF: Kein lesbarer PDF/A-3b-Bericht.")
    root = xml_tree(result.stdout)
    reports = root.findall("./jobs/job/validationReport")
    if root.tag != "report" or len(reports) != 1:
        raise InvoiceError("veraPDF: Unvollständiger PDF/A-3b-Bericht.")
    report = reports[0]
    compliant = report.get("isCompliant")
    if (report.get("profileName") != "PDF/A-3b validation profile"
            or compliant not in {"true", "false"}):
        raise InvoiceError("veraPDF: Falsches Profil oder fehlendes Ergebnis.")
    if compliant == "true" and result.returncode == 0:
        return True
    if compliant == "false" and result.returncode in {0, 1}:
        return False
    raise InvoiceError("veraPDF: Prozessstatus und Prüfbericht widersprechen sich.")


_PDFA_PREFIX = b"""%!
[/_objdef {localICC} /type /stream /OBJ pdfmark
[{localICC} << /N 3 >> /PUT pdfmark
[{localICC} (./profile.icc) (r) file /PUT pdfmark
[/_objdef {localOutputIntent} /type /dict /OBJ pdfmark
[{localOutputIntent} << /Type /OutputIntent /S /GTS_PDFA1
  /OutputConditionIdentifier (sRGB) /DestOutputProfile {localICC} >> /PUT pdfmark
[{Catalog} << /OutputIntents [{localOutputIntent}] >> /PUT pdfmark
"""


def _convert(source: Path, tools: PdfTools) -> Path:
    if tools.ghostscript is None or tools.icc is None:
        raise InvoiceError("Hybrid nicht verfügbar: Ghostscript und lokales sRGB-ICC konfigurieren.")
    base = source.with_name("basis.pdf")
    try:
        profile = tools.icc.read_bytes()
        if not 128 < len(profile) <= 1024 * 1024 or profile[16:20] != b"RGB " or profile[36:40] != b"acsp":
            raise InvoiceError("Konverter benötigt ein gültiges lokales RGB-ICC-Profil.")
        source.with_name("profile.icc").write_bytes(profile)
        source.with_name("pdfa.ps").write_bytes(_PDFA_PREFIX)
    except OSError as exc:
        raise InvoiceError("Lokales ICC oder Konverter-Arbeitsdatei nicht lesbar.") from exc
    result = _run([
        str(tools.ghostscript), "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dPDFSTOPONERROR",
        "-sDEVICE=pdfwrite", "-dPDFA=3", "-dPDFACompatibilityPolicy=1",
        "-sColorConversionStrategy=RGB", "-dEmbedAllFonts=true", "-dAutoRotatePages=/None",
        "--permit-file-read=./profile.icc", "-sOutputFile=basis.pdf",
        "-f", "pdfa.ps", source.name,
    ], source.parent, "Ghostscript")
    if result.returncode or not base.is_file() or not 0 < base.stat().st_size <= 100 * 1024 * 1024:
        raise InvoiceError("Ghostscript konnte kein begrenztes PDF/A-3b erzeugen.")
    return base


def check_attachment(path: Path, expected: bytes) -> None:
    """Independently verify AF, MIME, XMP and the exactly preserved CII attachment."""
    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream, strict=True)
            root = reader.root_object
            af = root["/AF"]
            names = root["/Names"]["/EmbeddedFiles"]["/Names"]
            if len(af) != 1 or len(names) != 2 or names[0] != "factur-x.xml" or af[0] != names[1]:
                raise InvoiceError("Hybrid: Genau eine assoziierte factur-x.xml erforderlich.")
            attachment = af[0].get_object()
            embedded = attachment["/EF"]["/F"]
            if (attachment["/F"] != "factur-x.xml" or attachment["/UF"] != "factur-x.xml"
                    or attachment["/AFRelationship"] != "/Alternative"
                    or embedded["/Subtype"] != "/text/xml"
                    or embedded.get_object().get_data() != expected):
                raise InvoiceError("Hybrid: Anlage, Beziehung, MIME-Typ oder XML weicht ab.")
            xmp = xml_tree(root["/Metadata"].get_data())
            fx = "{urn:factur-x:pdfa:CrossIndustryDocument:invoice:1p0#}"
            attributes = {
                "DocumentFileName": "factur-x.xml", "DocumentType": "INVOICE",
                "Version": "1.0", "ConformanceLevel": "EN 16931",
            }
            if any([node.text for node in xmp.iter(f"{fx}{key}")] != [value]
                   for key, value in attributes.items()):
                raise InvoiceError("Hybrid: Factur-X-XMP stimmt nicht mit EN 16931 überein.")
    except (OSError, PdfReadError, KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
        if isinstance(exc, InvoiceError):
            raise
        raise InvoiceError("Hybrid: PDF-Anlage oder Metadaten fehlen oder sind ungültig.") from exc


def _pages(path: Path) -> Iterator[tuple[str, Image.Image]]:
    with pdfplumber.open(path, strict_metadata=False) as text_document, pdfium.PdfDocument(path) as document:
        if not 1 <= len(document) <= MAX_PAGES or len(text_document.pages) != len(document):
            raise InvoiceError("Hybrid: Unerwartete Seitenzahl.")
        for index in range(len(document)):
            normalized = " ".join((text_document.pages[index].extract_text() or "").split())
            with closing(document[index]) as page:
                width, height = page.get_size()
                if width <= 0 or height <= 0 or width * height * 4 > MAX_RENDER_PIXELS:
                    raise InvoiceError("Hybrid: Seite zu groß für den 144-DPI-Vergleich.")
                with closing(page.render(scale=2, rev_byteorder=True)) as bitmap:
                    with bitmap.to_pil().convert("RGB") as image:
                        yield normalized, image


def _within_image_tolerance(difference: Image.Image, peak: int) -> bool:
    if peak > 96:
        return False
    histogram = difference.histogram()
    channels = difference.width * difference.height * 3
    changed = sum(sum(histogram[offset + 2:offset + 256]) for offset in (0, 256, 512))
    magnitude = sum(
        (value - 1) * histogram[offset + value]
        for offset in (0, 256, 512) for value in range(2, 256)
    )
    return changed * 200 <= channels and magnitude * 2000 <= channels * 255


def _edge_residual(image: Image.Image, reference: Image.Image) -> Image.Image:
    return ImageChops.lighter(
        ImageChops.subtract(reference.filter(ImageFilter.MinFilter(5)), image),
        ImageChops.subtract(image, reference.filter(ImageFilter.MaxFilter(5))),
    )


def _compare_images(first: Image.Image, second: Image.Image) -> str:
    if first.size != second.size or first.mode != "RGB" or second.mode != "RGB":
        return "abweichend"
    with closing(ImageChops.difference(first, second)) as difference:
        peak = max(high for _, high in difference.getextrema())
        if peak == 0:
            return "gleich"
        if _within_image_tolerance(difference, peak):
            return "Bildtoleranz"
    # A two-pixel neighborhood handles rasterized edges, not larger changes in local coverage.
    with closing(ImageChops.difference(first.filter(ImageFilter.BoxBlur(2)),
                                       second.filter(ImageFilter.BoxBlur(2)))) as averaged_difference:
        if any(high > 96 for _, high in averaged_difference.getextrema()):
            return "abweichend"
    with closing(ImageChops.lighter(_edge_residual(first, second), _edge_residual(second, first))) as difference:
        peak = max(high for _, high in difference.getextrema())
        return "Bildtoleranz" if _within_image_tolerance(difference, peak) else "abweichend"


def _compare(
    source: Path, final: Path, check_cancel: Callable[[], None],
    ignored_text_pages: tuple[int, ...] = (),
) -> PdfComparison:
    first, second = _pages(source), _pages(final)
    verdict, count = "gleich", 0
    text_mismatch_pages = []
    ignored_pages = frozenset(ignored_text_pages)
    try:
        with _PDFIUM:
            for old, new in zip(first, second, strict=True):
                check_cancel()
                count += 1
                if old[0] != new[0] and count not in ignored_pages:
                    text_mismatch_pages.append(count)
                comparison = _compare_images(old[1], new[1])
                if comparison == "abweichend" or (comparison == "Bildtoleranz" and verdict == "gleich"):
                    verdict = comparison
    except (PDFSyntaxError, ValueError, pdfium.PdfiumError) as exc:
        if isinstance(exc, InvoiceError):
            raise
        raise InvoiceError("Inhaltstreue ungeprüft: Seitenzahl oder Darstellung weicht ab.") from exc
    finally:
        with _PDFIUM:
            first.close()
            second.close()
    return PdfComparison(
        "Textabweichung" if text_mismatch_pages else verdict,
        count,
        tuple(text_mismatch_pages),
    )


def preview_page(
    source: PdfSource, index: int, *, max_dimension: int | None = None,
) -> tuple[Image.Image, int]:
    """Render a bounded read-only snapshot, using the same geometry as extraction."""
    if max_dimension is not None and not 1 <= max_dimension <= 3600:
        raise InvoiceError("PDF-Vorschau: Ungültige Rendergröße.")
    data = source.unchanged()
    try:
        with _PDFIUM, pdfium.PdfDocument(data) as document:
            count = len(document)
            if not 0 <= index < count:
                raise InvoiceError("PDF-Vorschau: Seite nicht vorhanden.")
            with closing(document[index]) as page:
                # pdfplumber coordinates cover MediaBox, not a smaller CropBox.
                page.set_cropbox(*page.get_mediabox())
                width, height = page.get_size()
                if width <= 0 or height <= 0:
                    raise InvoiceError("PDF-Vorschau: Ungültige Seitengröße.")
                scale = min(
                    1.5 if max_dimension is None else 4.0,
                    (max_dimension or 1600) / max(width, height),
                )
                with closing(page.render(scale=scale, rev_byteorder=True)) as bitmap:
                    return bitmap.to_pil().copy(), count
    except pdfium.PdfiumError as exc:
        raise InvoiceError("PDF-Vorschau konnte nicht lokal gerendert werden.") from exc


def preview_pair(before: Path, after: Path, index: int) -> list[Image.Image]:
    """Render one side-by-side review pair under the PDFium global lock."""
    images = []
    with _PDFIUM:
        for path in (before, after):
            with pdfium.PdfDocument(path) as document, closing(document[index]) as page:
                with closing(page.render(scale=1.35, rev_byteorder=True)) as bitmap:
                    images.append(bitmap.to_pil().copy())
    return images


def publish(
    payload: bytes, destination: Path, source: Path | None, check_cancel: Callable[[], None],
    journal: Path | None = None, *, replace: ExistingOutput | None = None,
) -> None:
    """Publish a complete file exclusively, or replace a specifically approved output."""
    directory = local_directory(destination.parent)
    target = directory / destination.name
    try:
        same = source is not None and target.parent == source.parent and (
            target.name.casefold() == source.name.casefold()
            or (target.exists() and target.samefile(source)))
    except OSError:
        same = True
    if same:
        raise InvoiceError("Ausgabe darf das Original nicht ersetzen.")
    temporary: Path | None = None
    entry: Path | None = None
    try:
        with NamedTemporaryFile(dir=directory, prefix=".e-rechnung-", suffix=".tmp",
                                delete=False) as stream:
            temporary = Path(stream.name)
            if journal is not None:
                entry = _journal_staging(local_directory(journal), temporary)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        check_cancel()
        current = existing_output(target)
        if replace is None:
            if current is not None:
                raise OutputExists("Dateiname bereits vorhanden (auch bei anderer Schreibweise).")
            check_cancel()
            os.link(temporary, target)
        else:
            if current != replace:
                raise InvoiceError("Die bestehende Datei hat sich geändert; nichts überschrieben.")
            if source is not None and (current.path == source or current.path.samefile(source)):
                raise InvoiceError("Ausgabe darf das Original nicht ersetzen.")
            check_cancel()
            os.replace(temporary, current.path)
    except FileExistsError as exc:
        raise OutputExists("Dateiname bereits vorhanden; nichts überschrieben.") from exc
    except OSError as exc:
        raise InvoiceError("Ausgabe nicht veröffentlicht: Lokale Hardlinks und Schreibrechte nötig.") from exc
    finally:
        # Cleanup must never mask the publication result; a journal entry lets the next start retry.
        try:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if entry is not None:
                entry.unlink(missing_ok=True)
        except OSError:
            pass


def alternate_output_target(target: Path, name: str) -> Path:
    """Restrict an alternative to a filename of the same output type and directory."""
    suffix = ".cii.xml" if target.name.casefold().endswith(".cii.xml") else ".pdf"
    if (not name or name != name.strip() or name.endswith(".")
            or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
            or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", name)
            or not name.casefold().endswith(suffix)
            or len(name) <= len(suffix) or len(name) > 255):
        raise InvoiceError(f"Bitte einen gültigen Dateinamen mit {suffix} angeben, ohne Ordnerpfad.")
    return target.with_name(name)


def _publish_output(
    payload: bytes, target: Path, source: PdfSource, check_cancel: Callable[[], None],
    journal: Path, choose_name: ChooseOutputName | None, *,
    track_pdf: bool = False, protected: tuple[Path, ...] = (),
) -> Path:
    while True:
        check_cancel()
        source.unchanged()
        try:
            publish(payload, target, source.path, check_cancel, journal)
            if track_pdf:
                _register_output(target, payload, journal)
            return target
        except OutputExists:
            if choose_name is None:
                raise
            name = choose_name(target)
            check_cancel()
            if name is None:
                raise OutputNameCanceled("Speichern für diesen Beleg abgebrochen.")
            if isinstance(name, OutputOverwrite):
                approved = registered_output(target, journal, (*protected, source.path))
                if approved is None or approved != name.approved:
                    raise InvoiceError("Diese PDF ist keine unveränderte registrierte Ausgabe; nichts überschrieben.")
                source.unchanged()
                publish(payload, approved.path, source.path, check_cancel, journal, replace=approved)
                _register_output(approved.path, payload, journal)
                return approved.path
            target = alternate_output_target(target, name)


@dataclass(frozen=True)
class ExportResult:
    """Published path and separately verified validation results."""

    path: Path
    xml: XmlReport
    pdfa: bool | None
    fidelity: str


def _compatible_xmp(source: Path, destination: Path) -> None:
    """Declare the inherited RDF namespace locally for older PDF/A validators."""
    try:
        with closing(PdfWriter(clone_from=str(source))) as writer:
            metadata = writer.root_object["/Metadata"].get_object().get_data()
            rdf = b"<rdf:RDF>"
            if metadata.count(rdf) != 1:
                raise InvoiceError("Hybrid: XMP-Metadaten haben eine unerwartete Struktur.")
            writer.xmp_metadata = metadata.replace(
                rdf, b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">', 1,
            )
            with destination.open("wb") as stream:
                writer.write(stream)
    except InvoiceError:
        raise
    except (OSError, KeyError, AttributeError, PdfReadError, TypeError, ValueError) as exc:
        raise InvoiceError("Hybrid: XMP-Metadaten konnten nicht verarbeitet werden.") from exc


def export(
    source: PdfSource, draft: Draft, destination: Path, validator: XmlValidator, *,
    tools: PdfTools | None, xml_only: bool, work_directory: Path,
    check_cancel: Callable[[], None], progress: Progress, review: VisualReview | None = None,
    choose_name: ChooseOutputName | None = None, protected: tuple[Path, ...] = (),
) -> ExportResult:
    """Export CII explicitly, or publish a complete locally verified hybrid document."""
    check_cancel()
    progress("Rechnungsdaten und XML werden geprüft…")
    original = source.unchanged()
    payload = cii_bytes(reconcile(draft))
    report = validator.validate(payload)
    progress("CII geprüft: Profil-XSD, Profil-Schematron und CEN")
    if xml_only:
        target = destination / f"{source.path.stem}.cii.xml"
        progress("Geprüfte XML-Datei wird gespeichert…")
        target = _publish_output(payload, target, source, check_cancel, work_directory, choose_name)
        return ExportResult(target, report, None, "ungeprüft")
    if tools is None:
        raise InvoiceError("Hybrid nicht verfügbar: Lokale Prüfwerkzeuge fehlen.")
    with TemporaryDirectory(prefix=f"job-{os.getpid()}-", dir=local_directory(work_directory)) as temporary:
        original_path = Path(temporary) / "original.pdf"
        original_path.write_bytes(original)
        progress("PDF/A wird vorbereitet…")
        base = original_path if pdfa_valid(original_path, tools) else _convert(original_path, tools)
        check_cancel()
        generated = original_path.with_name("unadjusted.pdf")
        final = original_path.with_name("hybrid.pdf")
        progress("XML wird in das PDF eingebettet…")
        try:
            generate_from_file(str(base), payload, flavor="factur-x", level="en16931",
                               check_xsd=False, check_schematron=False, afrelationship="alternative",
                               output_pdf_file=str(generated), pdf_metadata={"title": "E-Rechnung"})
        except (OSError, ValueError, PdfReadError, TypeError) as exc:
            raise InvoiceError("Hybrid: CII konnte nicht eingebettet werden.") from exc
        _compatible_xmp(generated, final)
        verified = final.read_bytes()
        progress("PDF/A und XML-Anhang werden geprüft…")
        check_attachment(final, payload)
        if not pdfa_valid(final, tools):
            progress("PDF/A-3b: fehlgeschlagen")
            raise InvoiceError("PDF/A-3b: Finale Datei hat die veraPDF-Prüfung nicht bestanden.")
        progress("PDF/A-3b: bestanden")
        progress("Inhalt und Erscheinungsbild werden verglichen…")
        comparison = _compare(
            original_path, final, check_cancel,
            ignored_text_pages(source.path, source.digest, work_directory),
        )
        text_mismatch_pages = comparison.text_mismatch_pages
        needs_review = bool(text_mismatch_pages) or comparison.verdict not in {"gleich", "Bildtoleranz"}
        if needs_review:
            if text_mismatch_pages:
                pages = ", ".join(map(str, text_mismatch_pages))
                progress(f"Inhaltstreue: Textabweichung auf Seite(n) {pages} – visueller Abgleich erforderlich")
            else:
                progress("Inhaltstreue: Bildabweichung – visueller Abgleich erforderlich")
        if needs_review:
            decision = (
                review(original_path, final, comparison.pages, text_mismatch_pages)
                if review is not None else VisualReviewResult(False)
            )
            if not isinstance(decision, VisualReviewResult):
                raise InvoiceError("Visueller Abgleich lieferte keine gültige Freigabe.")
            if not decision.approved:
                if text_mismatch_pages:
                    raise InvoiceError(
                        "Inhaltstreue fehlgeschlagen: Text unterscheidet sich; "
                        "manueller Vergleich nicht freigegeben."
                    )
                raise InvoiceError("Bild abweichend: Ohne visuellen Abgleich kein Hybridexport.")
            if decision.ignore_text_pages:
                if not set(decision.ignore_text_pages) <= set(text_mismatch_pages):
                    raise InvoiceError("Visueller Abgleich enthielt nicht gefundene Textabweichungsseiten.")
                save_ignored_text_pages(
                    source.path, source.digest, decision.ignore_text_pages, work_directory,
                )
        if text_mismatch_pages:
            fidelity = "Textabweichung visuell bestätigt"
        elif comparison.verdict == "abweichend":
            fidelity = "visuell bestätigt"
        else:
            fidelity = comparison.verdict
        progress(f"Inhaltstreue: {fidelity}")
        if final.read_bytes() != verified:
            raise InvoiceError("Hybrid wurde nach der Prüfung verändert; nichts veröffentlicht.")
        target = destination / f"{source.path.stem}.zugferd.pdf"
        progress("Geprüfte E-Rechnung wird gespeichert…")
        target = _publish_output(
            verified, target, source, check_cancel, work_directory, choose_name,
            track_pdf=True, protected=protected,
        )
        return ExportResult(target, report, True, fidelity)
