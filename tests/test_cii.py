"""Check reconciliation and the three independent XML validation outcomes."""

import os
import socket
from pathlib import Path

import pytest
from lxml import etree

from e_rechnung.cii import XmlValidator, cii_bytes, xml_tree
from e_rechnung.invoice import Draft, FieldValidationError, InvoiceError, Origin, Status, Value, reconcile

RESOURCES = Path(os.environ.get("ERECHNUNG_RESOURCES", ".runtime"))


@pytest.mark.parametrize(("key", "changed"), [
    ("BT-1", None), ("BT-55", None), ("BT-9", None), ("BT-31", None),
    ("BT-84", None), ("BT-109", "119"), ("BT-112", "142.81"), ("BT-3", "381"),
])
def test_missing_or_inconsistent_header(draft, key, changed):
    head = draft.header.copy()
    if changed is None:
        del head[key]
    else:
        head[key] = Value(changed, Origin("manual"), Status.CONFIRMED)
    with pytest.raises(FieldValidationError, match=key) as error:
        reconcile(Draft(head, draft.lines))
    assert error.value.fields[0] == (-1, key)


@pytest.mark.parametrize("key", ["BT-129", "BT-130", "BT-131", "BT-153"])
def test_unconfirmed_line_fails(draft, key):
    lines = draft.lines[0].copy(), draft.lines[1]
    lines[0][key] = Value(lines[0][key].text, Origin("imported"))
    with pytest.raises(FieldValidationError, match=key) as error:
        reconcile(Draft(draft.header, lines))
    assert error.value.fields == ((0, key),)


def test_duplicate_position_numbers_identify_the_conflicting_rows(draft):
    draft.lines[1]["BT-126"] = draft.lines[0]["BT-126"]
    with pytest.raises(FieldValidationError, match="BT-126") as error:
        reconcile(draft)
    assert error.value.fields == ((0, "BT-126"), (1, "BT-126"))


@pytest.mark.norm
def test_independent_norm_gates(draft, monkeypatch):
    def reject_network(*_args, **_kwargs):
        pytest.fail("No Python network access is allowed during generation or validation")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setattr(socket, "getaddrinfo", reject_network)
    output = cii_bytes(reconcile(draft))
    assert output == cii_bytes(reconcile(draft))
    validator = XmlValidator(RESOURCES)
    result = validator.validate(output)
    assert result.sha256 and "1.09.2" in result.profile and "1.3.17" in result.cen
    root = xml_tree(output)
    assert root.xpath("count(//*[local-name()='BilledQuantity'][@unitCode='HUR'])") == 2
    gross = root.xpath("//*[local-name()='GrandTotalAmount']")[0]
    document_id = root.xpath("/*/*[local-name()='ExchangedDocument']/*[local-name()='ID']")[0]
    document_id.set("schemeID", "0088")
    with pytest.raises(InvoiceError, match="Profil-Schematron: nicht-im-Profil-erlaubt"):
        validator.validate(etree.tostring(root))
    del document_id.attrib["schemeID"]
    gross.text = "142.81"
    with pytest.raises(InvoiceError, match="Schematron"):
        validator.validate(etree.tostring(root))
    gross.getparent().remove(gross)
    with pytest.raises(InvoiceError, match="Profil-XSD"):
        validator.validate(etree.tostring(root))


def test_missing_resources_and_dtd_block(draft, tmp_path):
    output = cii_bytes(reconcile(draft))
    with pytest.raises(InvoiceError, match="Prüfressource fehlt"):
        XmlValidator(tmp_path).validate(output)
    with pytest.raises(InvoiceError, match="DTD"):
        xml_tree(b'<!DOCTYPE example [<!ENTITY x SYSTEM "file:///test">]><example>&x;</example>')
