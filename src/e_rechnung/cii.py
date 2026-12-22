"""CII serialization and independent, resource-pinned local validation."""

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from facturx import generate_cii_xml
from lxml import etree
from saxonche import PySaxonApiError, PySaxonProcessor

from .invoice import PROFILE_ID, Invoice, InvoiceError

SVRL = "{http://purl.oclc.org/dsdl/svrl}"
CII_ROOT = "{urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100}CrossIndustryInvoice"
_SAXON_LOCK = Lock()


@dataclass(frozen=True)
class XmlReport:
    """Success for three distinct gates on a single identified XML payload."""

    profile: str
    cen: str
    sha256: str
    profile_warnings: tuple[str, ...]
    cen_warnings: tuple[str, ...]


def manifest() -> dict:
    """Return the application-owned resource manifest."""
    return json.loads(files("e_rechnung").joinpath("resources.json").read_text(encoding="utf-8"))


def parser() -> etree.XMLParser:
    """Create a parser without external entities, DTD loads or network resolution."""
    return etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)


def xml_tree(data: bytes) -> etree._Element:
    """Parse bytes without accepting a DTD or entity declarations."""
    try:
        root = etree.fromstring(data, parser=parser())
    except etree.XMLSyntaxError as exc:
        raise InvoiceError("XML ist nicht wohlgeformt.") from exc
    if root.getroottree().docinfo.doctype:
        raise InvoiceError("DTD und XML-Entitäten sind nicht erlaubt.")
    return root


def cii_bytes(invoice: Invoice) -> bytes:
    """Serialize a reconciled invoice without using the library's remote validator."""
    values = invoice.values

    def select(*keys: str) -> dict[str, str]:
        return {key: values[key] for key in keys if key in values}

    def amount(value: Decimal) -> str:
        return format(value, "f")

    def party(fields: dict[str, str]) -> dict[str, str]:
        return {target: values[key] for target, key in fields.items() if key in values}

    data = {
        **select("BT-1", "BT-3", "BT-5", "BT-10", "BT-20", "BT-81", "BT-83", "BT-84"),
        "BT-2": date.fromisoformat(values["BT-2"]),
        "BT-24": PROFILE_ID,
        "BT-106": amount(invoice.net),
        "BT-109": amount(invoice.net),
        "BT-110": amount(invoice.tax),
        "BT-112": amount(invoice.total),
        "BT-115": amount(invoice.total),
        "BG-4": party({
            "name": "BT-27", "vat_identifier": "BT-31", "tax_identifier": "BT-32",
            "addr_l1": "BT-35", "city": "BT-37", "postcode": "BT-38", "country_code": "BT-40",
        }),
        "BG-7": party({
            "name": "BT-44", "addr_l1": "BT-50", "city": "BT-52",
            "postcode": "BT-53", "country_code": "BT-55",
        }),
        "BG-23": [
            {"BT-116": amount(tax.net), "BT-117": amount(tax.amount),
             "BT-118": tax.category, "BT-119": amount(tax.rate)}
            for tax in invoice.taxes
        ],
        "BG-25": [
            {"BT-126": line.number, "BT-129": amount(line.quantity), "BT-130": line.unit,
             "BT-131": amount(line.net), "BT-146": amount(line.price),
             "BT-151": line.tax_category, "BT-152": amount(line.rate), "BT-153": line.name}
            for line in invoice.items
        ],
    }
    if "BT-9" in values:
        data["BT-9"] = date.fromisoformat(values["BT-9"])
    try:
        raw = generate_cii_xml(data, level="en16931", check_xsd=False, check_schematron=False)
    except (ValueError, KeyError, TypeError, etree.LxmlError) as exc:
        raise InvoiceError("CII-Erzeugung fehlgeschlagen: Angaben und Feldformate prüfen.") from exc
    root = xml_tree(raw)
    ram = "{urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100}"
    delivery = root.find(f".//{ram}ApplicableHeaderTradeDelivery")
    if delivery is not None and not len(delivery) and not delivery.text:
        # An empty delivery group is valid, but the wheel marks it xsi:nil.
        delivery.attrib.pop("{http://www.w3.org/2001/XMLSchema-instance}nil", None)
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


class _SchemaResolver(etree.Resolver):
    def __init__(self, resources: dict[str, tuple[Path, bytes]]):
        self.resources = resources

    def resolve(self, url: str, public_id: str | None, context: object) -> object:
        for path, data in self.resources.values():
            if url in {path.name, path.as_uri(), str(path)}:
                return self.resolve_string(data, context, base_url=path.as_uri())
        raise OSError("Nicht freigegebene Schema-Referenz.")


def _schematron(
    processor: PySaxonProcessor, data: bytes, sheet: Path, label: str
) -> tuple[str, ...]:
    try:
        transformer = processor.new_xslt30_processor()
        compiled = transformer.compile_stylesheet(stylesheet_file=str(sheet))
        invoice = processor.parse_xml(xml_text=data.decode("utf-8"))
        raw = compiled.transform_to_string(xdm_node=invoice)
    except (PySaxonApiError, UnicodeError) as exc:
        raise InvoiceError(f"{label}: Lokale Schematron-Ausführung fehlgeschlagen.") from exc
    if not raw:
        raise InvoiceError(f"{label}: Kein Schematron-Bericht.")
    report = xml_tree(raw.encode("utf-8"))
    if (report.tag != f"{SVRL}schematron-output"
            or report.find(f"{SVRL}active-pattern") is None
            or report.find(f"{SVRL}fired-rule") is None):
        raise InvoiceError(f"{label}: Unvollständiger Schematron-Bericht.")
    warnings, errors = set(), set()
    for assertion in report.iter(f"{SVRL}failed-assert"):
        rule = assertion.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", rule):
            raise InvoiceError(f"{label}: Prüfergebnis ohne gültige Regel-ID.")
        collection = warnings if assertion.get("flag", "").casefold() == "warning" else errors
        collection.add(rule)
    # Profile rules report forbidden ("not used") elements via successful-report.
    for report_item in report.iter(f"{SVRL}successful-report"):
        rule = report_item.get("id", "")
        if report_item.get("flag", "").casefold() == "warning" and rule:
            warnings.add(rule)
        else:
            errors.add(rule if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", rule) else "nicht-im-Profil-erlaubt")
    if errors:
        raise InvoiceError(f"{label}: {', '.join(sorted(errors)[:12])}.")
    return tuple(sorted(warnings))


class XmlValidator:
    """Verify every asset and run profile XSD, profile XSLT and CEN XSLT in isolation."""

    def __init__(self, directory: Path):
        self.directory = directory.resolve()

    def validate(self, data: bytes) -> XmlReport:
        """Return verified profile evidence, or fail closed before any publication."""
        description = manifest()
        assets: dict[str, tuple[Path, bytes]] = {}
        for key, (_, relative, expected) in description["assets"].items():
            path = self.directory / relative
            try:
                if path.resolve() != path or path.stat().st_size > 8 * 1024 * 1024:
                    raise OSError("Nicht zugelassener Ressourcenpfad.")
                content = path.read_bytes()
            except OSError as exc:
                raise InvoiceError(f"Lokale XML-Prüfressource fehlt: {relative}.") from exc
            if sha256(content).hexdigest() != expected:
                raise InvoiceError(f"XML-Prüfressource hat unerwarteten SHA-256: {relative}.")
            assets[key] = path, content

        root = xml_tree(data)
        if root.tag != CII_ROOT:
            raise InvoiceError("Keine CII-Rechnung.")
        xsd_parser = parser()
        xsd_parser.resolvers.add(_SchemaResolver({
            key: assets[key] for key in ("schema", "qualified", "reusable", "unqualified")
        }))
        path, schema_bytes = assets["schema"]
        try:
            schema = etree.XMLSchema(
                etree.fromstring(schema_bytes, parser=xsd_parser, base_url=path.as_uri())
            )
        except (etree.LxmlError, OSError) as exc:
            raise InvoiceError("Lokales Profil-XSD konnte nicht geladen werden.") from exc
        if not schema.validate(root):
            rule = schema.error_log.last_error
            raise InvoiceError(f"Profil-XSD: {rule.type_name if rule is not None else 'Fehler'}.")

        # Feed Saxon the manifest-verified bytes, not a path that could change after hashing.
        with TemporaryDirectory(prefix="cii-rules-") as directory:
            trusted: dict[str, Path] = {}
            for key in ("profile", "codedb", "cen"):
                asset, pinned = assets[key]
                trusted[key] = Path(directory) / asset.name
                trusted[key].write_bytes(pinned)
            with _SAXON_LOCK, PySaxonProcessor(license=False) as processor:
                processor.set_configuration_property("http://saxon.sf.net/feature/allowedProtocols", "file")
                processor.set_configuration_property("http://saxon.sf.net/feature/allow-external-functions", "false")
                profile = _schematron(processor, data, trusted["profile"], "Profil-Schematron")
                cen = _schematron(processor, data, trusted["cen"], "CEN-Schematron")
        return XmlReport(description["profile"], description["cen"], sha256(data).hexdigest(), profile, cen)
