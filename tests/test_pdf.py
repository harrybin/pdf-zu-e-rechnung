"""Verify publication, input boundaries and real tools independently of the desktop."""

import os
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from e_rechnung.cii import XmlValidator, cii_bytes
from e_rechnung.invoice import InvoiceError, reconcile
from e_rechnung.extract import geometry
from e_rechnung.pdf import (
    PdfSource, PdfTools, _compare, _compatible_xmp, check_attachment, export, pdfa_valid, preview_page, publish,
    recover_work,
)

RUNTIME = Path(os.environ.get("ERECHNUNG_RESOURCES", ".runtime")).resolve()


def test_compatible_xmp_rejects_unexpected_structure_without_output(tmp_path):
    source = tmp_path / "synthetic.pdf"
    destination = tmp_path / "result.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.xmp_metadata = b"<unexpected/>"
    with source.open("wb") as stream:
        writer.write(stream)
    with pytest.raises(InvoiceError, match="unerwartete Struktur"):
        _compatible_xmp(source, destination)
    assert not destination.exists()


def test_fidelity_text_comparison_ignores_pdf_content_stream_order(tmp_path):
    rows = (
        (40, 740, "Left header"), (380, 740, "Right header"),
        (40, 700, "First row"), (380, 700, "Amount 100.00"),
        (40, 660, "Second row"), (380, 660, "Tax 19.00"),
    )

    def write_pdf(path, items):
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        pdf.setFont("Helvetica", 12)
        for x, y, text in items:
            pdf.drawString(x, y, text)
        pdf.save()

    original, reordered, changed = (tmp_path / name for name in (
        "original.pdf", "reordered.pdf", "changed.pdf",
    ))
    write_pdf(original, rows)
    write_pdf(reordered, reversed(rows))
    write_pdf(changed, (*rows[:-1], (380, 660, "Tax 20.00")))

    assert _compare(original, reordered, lambda: None) == (True, 1)
    with pytest.raises(InvoiceError, match="Text unterscheidet sich"):
        _compare(original, changed, lambda: None)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_preview_coordinates_match_extraction_for_cropped_rotated_pages(sample, tmp_path, rotation):
    writer = PdfWriter(clone_from=sample)
    page = writer.pages[0]
    page.cropbox.lower_left = (20, 200)
    page.cropbox.upper_right = (570, 780)
    page.rotate(rotation)
    cropped = tmp_path / "synthetic-cropped.pdf"
    writer.write(cropped)
    original = cropped.read_bytes()
    source, data = PdfSource.open(cropped)
    image, count = preview_page(source, 0)
    assert count == 1
    expected = (600, 800) if rotation % 180 == 0 else (800, 600)
    assert image.width / image.height == pytest.approx(expected[0] / expected[1])
    gray = image.convert("L")
    for row in geometry(data):
        x0, y0, x1, y1 = row.box
        region = gray.crop((int(x0 * image.width), int(y0 * image.height),
                            int(x1 * image.width) + 1, int(y1 * image.height) + 1))
        assert region.getextrema()[0] < 180
    assert cropped.read_bytes() == original
    with pytest.raises(InvoiceError, match="Seite nicht vorhanden"):
        preview_page(source, 1)
    cropped.write_bytes(b"%PDF-changed synthetic fixture")
    with pytest.raises(InvoiceError):
        preview_page(source, 0)


def test_exclusive_publication(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"untouched")
    target = tmp_path / "file.cii.xml"
    publish(b"complete", target, source, lambda: None)
    with pytest.raises(InvoiceError, match="bereits vorhanden"):
        publish(b"overwrite", tmp_path / target.name.upper(), source, lambda: None)
    with pytest.raises(InvoiceError, match="Original"):
        publish(b"overwrite", tmp_path / source.name.upper(), source, lambda: None)

    def cancel():
        raise InvoiceError("Abgebrochen")

    with pytest.raises(InvoiceError, match="Abgebrochen"):
        publish(b"cancel", tmp_path / "canceled.xml", source, cancel)
    assert {file.name for file in tmp_path.iterdir()} == {source.name, target.name}
    assert target.read_bytes() == b"complete"
    assert source.read_bytes() == b"untouched"


@pytest.mark.parametrize("kind", ["encrypted", "attachment", "signed", "inherited-signature", "file-annotation"])
def test_input_boundaries(sample, tmp_path, kind):
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

    writer = PdfWriter(clone_from=sample)
    if kind == "encrypted":
        writer.encrypt("synthetic")
    elif kind == "attachment":
        writer.add_attachment("factur-x.xml", b"<fake/>")
    elif kind == "signed":
        writer.root_object[NameObject("/Perms")] = DictionaryObject()
    else:
        page = writer.pages[0]
        annotation = DictionaryObject({NameObject("/Type"): NameObject("/Annot")})
        if kind == "file-annotation":
            annotation[NameObject("/Subtype")] = NameObject("/FileAttachment")
        else:
            parent = writer._add_object(DictionaryObject({
                NameObject("/FT"): NameObject("/Sig"), NameObject("/T"): TextStringObject("Sig")}))
            annotation[NameObject("/Subtype")] = NameObject("/Widget")
            annotation[NameObject("/Parent")] = parent
        page[NameObject("/Annots")] = ArrayObject([writer._add_object(annotation)])
    target = tmp_path / f"{kind}.pdf"
    writer.write(target)
    with pytest.raises(InvoiceError, match="Verschlüsselt|Anlagen|Signatur"):
        PdfSource.open(target)


def test_crash_staging_is_recovered(tmp_path, monkeypatch):
    monkeypatch.setattr("e_rechnung.pdf._is_running", lambda _pid: False)
    output, work = tmp_path / "out", tmp_path / "work"
    output.mkdir()
    work.mkdir()
    staged = output / ".e-rechnung-abc123.tmp"
    staged.write_bytes(b"complete invoice bytes")
    (work / "staging-4242-abc123.txt").write_text(str(staged), encoding="utf-8")
    (work / "job-4242-abcdefgh").mkdir()
    (work / "job-4242-abcdefgh" / "unknown.bin").write_bytes(b"x")
    assert recover_work(work) == 1
    assert not staged.exists() and not list(work.glob("staging-*"))


@pytest.mark.parametrize(("exit_code", "report"), [
    (0, b""),
    (0, b"<report><jobs/></report>"),
    (3, b'<report><jobs><job><validationReport profileName="PDF/A-3b validation profile" '
        b'isCompliant="true"/></job></jobs></report>'),
])
def test_verapdf_missing_or_inconsistent_evidence_is_not_a_pass(tmp_path, monkeypatch, exit_code, report):
    monkeypatch.setattr("e_rechnung.pdf._run", lambda *_: subprocess.CompletedProcess(
        [], exit_code, report, b""))
    tools = PdfTools(tmp_path / "fake-java", tmp_path / "fake-jar")
    with pytest.raises(InvoiceError, match="veraPDF"):
        pdfa_valid(tmp_path / "fake.pdf", tools)


@pytest.mark.norm
def test_verified_hybrid_and_cii(draft, sample, tmp_path):
    original_digest = sha256(sample.read_bytes()).digest()
    source, _ = PdfSource.open(sample)
    tools = PdfTools.discover(RUNTIME)
    events = []
    options = dict(tools=tools, work_directory=tmp_path, check_cancel=lambda: None,
                   progress=events.append)
    validator = XmlValidator(RUNTIME)
    assert not pdfa_valid(sample, tools)
    cii = export(source, draft, tmp_path, validator, xml_only=True, **options)
    assert cii.path.read_bytes() == cii_bytes(reconcile(draft)) and cii.pdfa is None

    def synthetic_visual_check(before, after, count):
        assert count == len(PdfReader(before).pages) == len(PdfReader(after).pages) == 1
        assert PdfReader(before).pages[0].extract_text().split() == PdfReader(after).pages[0].extract_text().split()
        return True

    hybrid = export(source, draft, tmp_path, validator, xml_only=False,
                    review=synthetic_visual_check, **options)
    assert hybrid.pdfa is True and pdfa_valid(hybrid.path, tools)
    metadata = PdfReader(hybrid.path).trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">' in metadata
    check_attachment(hybrid.path, cii.path.read_bytes())
    with pytest.raises(InvoiceError, match="weicht ab"):
        check_attachment(hybrid.path, b"wrong")
    assert sha256(sample.read_bytes()).digest() == original_digest
    assert not list(tmp_path.glob("job-*"))


@pytest.mark.norm
def test_failed_gates_publish_nothing(draft, sample, tmp_path):
    source, _ = PdfSource.open(sample)
    tools = PdfTools.discover(RUNTIME)
    options = dict(work_directory=tmp_path, check_cancel=lambda: None, progress=lambda _: None,
                   xml_only=False)
    validator = XmlValidator(RUNTIME)
    with pytest.raises(InvoiceError, match="Ghostscript"):
        export(source, draft, tmp_path, validator, tools=PdfTools(tools.java, tools.verapdf), **options)
    with pytest.raises(InvoiceError, match="Bild abweichend"):
        export(source, draft, tmp_path, validator, tools=tools, review=lambda *_: False, **options)
    assert not list(tmp_path.glob("*.zugferd.pdf")) and not list(tmp_path.glob(".e-rechnung-*"))
