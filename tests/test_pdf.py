"""Verify publication, input boundaries and real tools independently of the desktop."""

import os
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from e_rechnung.cii import XmlValidator, cii_bytes
from e_rechnung.invoice import InvoiceError, reconcile
from e_rechnung.extract import geometry
from e_rechnung.pdf import (
    OutputNameCanceled, OutputOverwrite, PdfSource, PdfTools, _compare, _compare_images, _compatible_xmp,
    _publish_output,
    alternate_output_target, check_attachment, existing_output, export, pdfa_valid, preview_page, publish,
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

    assert _compare(original, reordered, lambda: None) == ("gleich", 1)
    with pytest.raises(InvoiceError, match="Text unterscheidet sich"):
        _compare(original, changed, lambda: None)


def test_fidelity_image_tolerance_is_bounded():
    original = Image.new("RGB", (100, 100), "white")
    adjusted = original.copy()
    adjusted.putpixel((1, 1), (159, 159, 159))
    assert _compare_images(original, adjusted) == "Bildtoleranz"

    adjusted.putpixel((1, 1), (158, 159, 159))
    assert _compare_images(original, adjusted) == "abweichend"
    assert _compare_images(original, Image.new("RGB", (99, 100), "white")) == "abweichend"

    adjusted = original.copy()
    for x in range(15):
        adjusted.putpixel((x, 0), (159, 159, 159))
    assert _compare_images(original, adjusted) == "abweichend"

    adjusted = Image.new("RGB", (100, 100), (254, 254, 254))
    assert _compare_images(original, adjusted) == "Bildtoleranz"
    assert _compare_images(original, Image.new("RGB", (100, 100), (253, 253, 253))) == "abweichend"


def test_fidelity_tolerance_limits_include_the_boundary():
    original = Image.new("RGB", (100, 100), "white")
    adjusted = original.copy()
    for x in range(50):
        adjusted.putpixel((x, 0), (253, 253, 253))
    assert _compare_images(original, adjusted) == "Bildtoleranz"
    adjusted.putpixel((50, 0), (253, 253, 253))
    assert _compare_images(original, adjusted) == "abweichend"

    adjusted = original.copy()
    for x in range(25):
        adjusted.putpixel((x, 0), (204, 204, 204))
    assert _compare_images(original, adjusted) == "Bildtoleranz"
    adjusted.putpixel((25, 0), (204, 204, 204))
    assert _compare_images(original, adjusted) == "abweichend"


def test_fidelity_tolerates_one_level_background_rounding_when_text_matches(tmp_path):
    original, adjusted = (tmp_path / name for name in ("original.pdf", "adjusted.pdf"))
    for path, background in ((original, 1), (adjusted, 254 / 255)):
        pdf = canvas.Canvas(str(path), pagesize=(200, 300))
        pdf.setFillColorRGB(background, background, background)
        pdf.rect(0, 0, 200, 300, stroke=0, fill=1)
        pdf.setFillColorRGB(0, 0, 0)
        pdf.drawString(20, 200, "Synthetic invoice")
        pdf.save()
    assert _compare(original, adjusted, lambda: None) == ("Bildtoleranz", 1)


def test_fidelity_detects_graphical_changes_even_when_text_matches(tmp_path):
    original, changed = (tmp_path / name for name in ("original.pdf", "changed.pdf"))
    for path, rectangle in ((original, True), (changed, False)):
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        pdf.drawString(40, 740, "Invoice SYN-001")
        if rectangle:
            pdf.rect(40, 650, 50, 20, fill=1)
        pdf.save()
    assert _compare(original, changed, lambda: None) == ("abweichend", 1)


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


def test_approved_replacement_rejects_changes_and_original(tmp_path):
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(b"original")
    target = tmp_path / "synthetic.json"
    target.write_bytes(b"old")
    approved = existing_output(target)
    target.write_bytes(b"changed")
    with pytest.raises(InvoiceError, match="geändert"):
        publish(b"new", target, source, lambda: None, replace=approved)
    assert target.read_bytes() == b"changed"
    with pytest.raises(InvoiceError, match="Original"):
        publish(b"new", source, source, lambda: None, replace=existing_output(source))
    assert source.read_bytes() == b"original"


def test_only_registered_unchanged_exports_can_be_replaced(sample, tmp_path):
    source, original = PdfSource.open(sample)
    target = tmp_path / "synthetic-output.pdf"
    def choice(_):
        return OutputOverwrite(existing_output(target))
    target.write_bytes(b"unknown")
    with pytest.raises(InvoiceError, match="registrierte Ausgabe"):
        _publish_output(b"new", target, source, lambda: None, tmp_path, choice, track_pdf=True)
    assert target.read_bytes() == b"unknown"
    target.unlink()
    _publish_output(b"first", target, source, lambda: None, tmp_path, None, track_pdf=True)
    with pytest.raises(InvoiceError, match="registrierte Ausgabe"):
        _publish_output(b"second", target, source, lambda: None, tmp_path, choice,
                        track_pdf=True, protected=(target,))
    assert target.read_bytes() == b"first"
    _publish_output(b"second", target, source, lambda: None, tmp_path, choice, track_pdf=True)
    assert target.read_bytes() == b"second"
    def change_after_approval(_):
        approval = OutputOverwrite(existing_output(target))
        target.write_bytes(b"changed while awaiting confirmation")
        return approval

    with pytest.raises(InvoiceError, match="registrierte Ausgabe"):
        _publish_output(b"third", target, source, lambda: None, tmp_path, change_after_approval,
                        track_pdf=True)
    assert target.read_bytes() == b"changed while awaiting confirmation"
    target.write_bytes(b"changed")
    with pytest.raises(InvoiceError, match="registrierte Ausgabe"):
        _publish_output(b"third", target, source, lambda: None, tmp_path, choice, track_pdf=True)
    assert target.read_bytes() == b"changed"
    assert sample.read_bytes() == original


@pytest.mark.parametrize(("filename", "valid"), [
    ("andere.pdf", True), ("../andere.pdf", False), ("C:\\andere.pdf", False),
    ("CON.pdf", False), ("andere.txt", False), (".pdf", False), ("andere.pdf ", False),
])
def test_alternate_output_name_stays_in_directory_and_keeps_type(tmp_path, filename, valid):
    target = tmp_path / "output.pdf"
    if valid:
        assert alternate_output_target(target, filename) == tmp_path / filename
    else:
        with pytest.raises(InvoiceError, match="gültigen Dateinamen"):
            alternate_output_target(target, filename)
    with pytest.raises(InvoiceError, match="cii.xml"):
        alternate_output_target(tmp_path / "output.cii.xml", "andere.xml")


@pytest.mark.parametrize("suffix", [".zugferd.pdf", ".cii.xml"])
def test_collision_offers_another_name_without_overwriting(sample, tmp_path, suffix):
    source, original = PdfSource.open(sample)
    target = tmp_path / ("export" + suffix)
    first = tmp_path / ("export (1)" + suffix)
    target.write_bytes(b"existing")
    first.write_bytes(b"another existing")
    names = iter((first.name, "export (2)" + suffix))
    offered = []

    def choose(path):
        offered.append(path.name)
        return next(names)

    result = _publish_output(b"new output", target, source, lambda: None, tmp_path, choose)
    assert result.name == "export (2)" + suffix and result.read_bytes() == b"new output"
    assert offered == [target.name, first.name]
    assert target.read_bytes() == b"existing" and first.read_bytes() == b"another existing"
    assert sample.read_bytes() == original


def test_collision_cancel_or_changed_original_never_publishes(sample, tmp_path):
    source, _ = PdfSource.open(sample)
    target = tmp_path / "output.pdf"
    target.write_bytes(b"existing")
    with pytest.raises(OutputNameCanceled):
        _publish_output(b"new", target, source, lambda: None, tmp_path, lambda _: None)

    def change_source(_target):
        sample.write_bytes(b"%PDF-changed synthetic fixture")
        return "other.pdf"

    with pytest.raises(InvoiceError):
        _publish_output(b"new", target, source, lambda: None, tmp_path, change_source)
    assert target.read_bytes() == b"existing"
    assert not (tmp_path / "other.pdf").exists()


def test_collision_during_atomic_publication_offers_another_name(sample, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    link = os.link
    attempts = 0

    def race(first, second):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise FileExistsError
        link(first, second)

    monkeypatch.setattr("e_rechnung.pdf.os.link", race)
    target = tmp_path / "output.pdf"
    result = _publish_output(b"new", target, source, lambda: None, tmp_path, lambda _: "other.pdf")
    assert result.name == "other.pdf" and result.read_bytes() == b"new"
    assert not target.exists()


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
    cii_copy = export(source, draft, tmp_path, validator, xml_only=True,
                      choose_name=lambda _: "alternate.cii.xml", **options)
    assert cii_copy.path.read_bytes() == cii.path.read_bytes()

    def synthetic_visual_check(before, after, count):
        assert count == len(PdfReader(before).pages) == len(PdfReader(after).pages) == 1
        assert PdfReader(before).pages[0].extract_text().split() == PdfReader(after).pages[0].extract_text().split()
        return True

    hybrid = export(source, draft, tmp_path, validator, xml_only=False,
                    review=synthetic_visual_check, **options)
    assert hybrid.pdfa is True and pdfa_valid(hybrid.path, tools)
    first_hybrid = hybrid.path.read_bytes()
    hybrid_copy = export(source, draft, tmp_path, validator, xml_only=False,
                         review=synthetic_visual_check, choose_name=lambda _: "alternate.pdf", **options)
    assert hybrid_copy.path.name == "alternate.pdf" and hybrid.path.read_bytes() == first_hybrid
    metadata = PdfReader(hybrid.path).trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">' in metadata
    check_attachment(hybrid.path, cii.path.read_bytes())
    with pytest.raises(InvoiceError, match="weicht ab"):
        check_attachment(hybrid.path, b"wrong")
    assert sha256(sample.read_bytes()).digest() == original_digest
    assert not list(tmp_path.glob("job-*"))


@pytest.mark.norm
def test_failed_gates_publish_nothing(draft, sample, tmp_path, monkeypatch):
    source, _ = PdfSource.open(sample)
    tools = PdfTools.discover(RUNTIME)
    options = dict(work_directory=tmp_path, check_cancel=lambda: None, progress=lambda _: None,
                   xml_only=False)
    validator = XmlValidator(RUNTIME)
    with pytest.raises(InvoiceError, match="Ghostscript"):
        export(source, draft, tmp_path, validator, tools=PdfTools(tools.java, tools.verapdf), **options)
    monkeypatch.setattr("e_rechnung.pdf._compare", lambda *_: ("abweichend", 1))
    with pytest.raises(InvoiceError, match="Bild abweichend"):
        export(source, draft, tmp_path, validator, tools=tools, review=lambda *_: False, **options)
    assert not list(tmp_path.glob("*.zugferd.pdf")) and not list(tmp_path.glob(".e-rechnung-*"))
