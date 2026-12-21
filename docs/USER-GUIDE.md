# User guide

[Deutsches Handbuch](HANDBUCH.md) · [Back to the README](../README.md)

The application interface is currently in German; the exact German menu labels are included below.

## Installation

Download the appropriate package from [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases):

- **Windows:** Run the setup. It installs into your user profile without administrator privileges. Start “PDF zu E-Rechnung” from the Start menu.
- **macOS on Apple Silicon:** Open the DMG and drag the app into Applications. macOS has not yet been functionally accepted.

The packages are not publisher-signed or notarized by Apple. SmartScreen or Gatekeeper may block them; verify the download source.

**Hybrid PDF export** also requires Java, Ghostscript 10.08.1 and a matching local sRGB ICC profile. Validation requires the SHA-256 values specified in the [resource manifest](../src/e_rechnung/resources.json). Missing or incorrect components prevent export. For paths and building from source, see the [technical documentation](TECHNICAL.md#hybrid-pdf-tools).

The installers include the verified veraPDF CLI. If it is reported missing, check any configured resource paths and reinstall the application. When running from source, set up validation resources first as described in the technical documentation.

## Convert an invoice

![Workflow: import a PDF, apply rules, review the values and save](workflow.svg)

1. **Import:** Drop a text-based PDF onto the document list or PDF preview, or choose **PDFs auswählen…** (“Select PDFs”). A new batch replaces the current one; up to 50 PDFs are supported.
2. **Review:** Select the invoice on the left. Extracted fields appear in the center and the original on the right. Matching saved rules are applied automatically, but their values remain suggestions.
3. **Prepare to save:** Choose **E-Rechnung speichern…** (“Save e-invoice”). Compare the document and values in the preview. First fill in or correct missing and ambiguous required fields in the field list. Check the seller, buyer, date, lines, taxes and totals especially carefully.
4. **Confirm and save:** After reviewing, confirm the displayed suggestions and choose a local, non-synchronized output folder. If the filename exists, you can confirm replacement of an unchanged PDF output registered by this version, choose another name with the same extension, or cancel. Older unregistered files and loaded originals remain protected; separately exported CII XML is not overwritten. A hybrid PDF is created only after the required checks pass.

Default assumptions and line numbers not evidenced in the PDF are marked and require review. A missing line quantity is suggested as an unconfirmed default of 1; existing or ambiguous values are preserved. Technical checks are not legal approval.

During export, the image comparison tolerates limited color differences, including one color level over large areas. Small actual changes can therefore pass unnoticed. Larger differences require you to compare the original and output page by page and confirm each page. The final **Alle Seiten freigeben** (“Approve all pages”) click also confirms the current page; for a single-page PDF it is the only click needed. Differing text blocks hybrid PDF publication.

## Edit and map fields

By default the field list is sorted by status, with red fields first. Click a column heading to change the sort order. Select a field, edit its value if necessary and choose **Bestätigen** (“Confirm”). For **mehrdeutig** (“ambiguous”), selecting a suggestion in the value column immediately confirms it and prioritizes unambiguously associated rules over competing rules for that field. No priority is saved without unambiguously associated and competing rules. Alternatively, select or enter a value above and choose **Bestätigen**. Select multiple fields with Ctrl or Shift to confirm them together. Use a decimal point for numbers and `YYYY-MM-DD` for dates. **Alle eindeutigen Vorschläge bestätigen…** (“Confirm all unambiguous suggestions”) confirms unambiguous suggestions directly; ambiguous values remain open.

Identical suggestions from several locations appear as one value to review and can be confirmed together. If the origin is uncertain, no single PDF location is claimed. A truncated candidate list remains ambiguous.

To map a field, drag it onto matching PDF text. Alternatively choose **Feld im PDF zuordnen** (“Map field in PDF”) and click or draw around the relevant text line. For invoice lines, select a cell in a recognized table with stable column headers. Grouped arrows and the page count control navigation; **− / percent / +** and **Einpassen** (“Fit”) control zoom. Preview resolution accounts for display density within a memory limit. **Legende** (“Legend”) toggles the normally hidden explanation of markings over the right side of the preview.

A manually confirmed value that can be mapped unambiguously to the PDF may be saved automatically as a local layout rule. For line columns, values for all lines must be confirmed unambiguously. Values without unambiguous evidence, suggestions alone and default assumptions are not automatically learned as such rules.

## Reuse rules

Under **Weitere Aktionen** (“More actions”), use **Alle Regeln merken** (“Remember all rules”) or **Ausgewählte Regeln merken** (“Remember selected rules”) to save confirmed mappings directly; a brief notification confirms the save. Invoice values and drafts are not stored; saved defaults remain suggestions. **Zuordnungen & Regeln** (“Mappings & rules”) provides further rule management and import/export. Imported rules are unreviewed: check their suggestions against the original. Rules and versions are stored locally in your user profile.

When exporting rules, existing valid JSON mappings and ZIP rule archives can be replaced after confirmation. Other files are not overwritten.

When rules propose different values for a field, select it and use **Regel für dieses Feld bevorzugen…** (“Prefer a rule for this field”). The dialog shows the rules and their proposals. The preference applies only to this field against the displayed rules; it is stored locally and is not included in rule exports. Changed rules count as new rules; new or unresolved conflicts remain visible. Review and confirm the preferred value. Use **Weitere Aktionen** or the context menu to reset the selected field's rule preference; already confirmed values remain unchanged.

![Rule selection for a synthetic conflict](screenshot-rule-priority.png)

## Multiple invoices and line items

Use **Datei > Mehrere Hybrid-PDFs freigeben…** (“File > Approve multiple hybrid PDFs”) to select invoices that are already ready for release. Each selected invoice needs at least one fully confirmed line. Add missing lines through **Weitere Aktionen > Position hinzufügen** (“More actions > Add line”). Compare each line and the totals with the original.

## Optional AI mapping

AI mapping is a separate action and is not required for the normal local workflow. After explicit consent, GitHub Copilot receives extracted text from **all inspected PDFs in the loaded batch**, layout and field information and, where supported by the model, page images. Sign-in may be necessary under **Zuordnungen & Regeln > GitHub Copilot anmelden…**. Consent only if transferring this data is permitted. Review and confirm AI suggestions and default assumptions just like other suggestions.

PDFs are processed sequentially in chunks of at most five. Each chunk has a 192 KiB text-context limit and a ten-minute Copilot request timeout. If a chunk fails or is canceled, no results from that operation are applied; select fewer PDFs if needed. The progress dialog displays the chunk, preparation, image preparation when applicable, Copilot processing, result validation and elapsed time, not invoice contents. Complete or unambiguous suggestions are not guaranteed.

![Progress of a synthetic AI mapping request](screenshot-copilot-progress.png)

If the Copilot SDK reports an existing account, choose **Bestehende Anmeldung verwenden** (“Use existing sign-in”) or **Erneut anmelden** (“Sign in again”) for another account. The displayed status alone does not guarantee model access. For a new sign-in, confirm the device code only on GitHub; plaintext credential storage is not automatically allowed.

![Synthetic choice to reuse an existing Copilot sign-in](screenshot-copilot-account.png)

## What is supported

The pilot supports ordinary text-PDF invoices with net-priced lines, two currency decimal places and tax categories **S** or **Z**. A zero tax rate alone does not determine the category. Unsupported cases include OCR/scans, credit notes, cancellations, advance invoices, signed or encrypted PDFs, supporting documents, discounts, surcharges and advance payments. Do not confirm special cases as ordinary invoices.

Limits: 50 MiB and 100 pages per PDF, up to 500 line items and 50 PDFs per batch. Review ambiguous or multi-line items especially carefully. The test baseline is ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931; ZUGFeRD 2.6 / Factur-X 1.10 is not supported. CII XML exported separately through the program interface is **not XRechnung**.

## Troubleshooting

- **No text detected:** Check whether the file is a text-based PDF rather than a scan. OCR is not provided.
- **Saving is blocked:** Fill in and confirm required fields and at least one complete line. Check the errors and warnings shown in the application.
- **No hybrid PDF is produced:** Install Java, Ghostscript and an ICC profile as described in the [technical guide](TECHNICAL.md#hybrid-pdf-tools). XML, PDF/A, attachment and fidelity checks must also pass. Image differences beyond the tolerance require a local page-by-page comparison; differing text prevents publication.
- **Cloud output folder rejected:** Choose a local, non-synchronized folder. The application cannot detect every form of OS synchronization, so check the location yourself.

## Privacy

Invoice processing, rules and export run locally. Only the explicitly initiated AI mapping transfers data, after consent. Drafts remain in memory; rules and settings are stored in the user profile. Choose local, non-synchronized working and output locations. See [THIRD-PARTY.md](../THIRD-PARTY.md) for third-party notices.
