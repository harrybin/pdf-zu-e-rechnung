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

1. **Import:** Drop text-based PDFs onto the document list or PDF preview, or choose **PDFs auswählen…** (“Select PDFs”). A new batch replaces the current one; up to 50 PDFs are supported. After loading, all documents are selected and the first invoice is active. Use **Alle auswählen** (“Select all”) to select the entire batch again.
2. **Review:** Select the invoice on the left. Extracted fields appear in the center and the original on the right. Matching saved rules are applied automatically, but their values remain suggestions.
3. **Prepare to save:** Choose **E-Rechnung speichern…** (“Save e-invoice”). Compare the document and values in the preview. First fill in or correct missing and ambiguous required fields in the field list. Check the seller, buyer, date, lines, taxes and totals especially carefully.
4. **Confirm and save:** After reviewing, confirm the displayed suggestions and choose a local, non-synchronized output folder. If the filename exists, you can confirm replacement of an unchanged PDF output registered by this version, choose another name with the same extension, or cancel. Older unregistered files and loaded originals remain protected; separately exported CII XML is not overwritten. A hybrid PDF is created only after the required checks pass.

Default assumptions and line numbers not evidenced in the PDF are marked and require review. A missing line quantity is suggested as an unconfirmed default of 1; existing or ambiguous values are preserved. Technical checks are not legal approval.

**Save several PDFs together:** Select multiple documents on the left with Ctrl (Cmd on macOS) or Shift. Choose **E-Rechnung speichern…** and select the output folder once. When no individual prompts are needed and output names are distinct, the app checks and saves up to two PDFs concurrently. It saves only selected, ready documents that pass all required checks. It does not confirm suggestions or overwrite files. Non-blocking XML warnings are reported together. Documents with missing information, failed checks, unresolved text or image differences, pending visual reviews or filename conflicts are not saved and appear in the final report with the reason.

During loading, an animated bar on the left shows that the app is working, even if the first PDF takes a while. The label above it gives the current file number and total. During export, the bar shows file progress. **Abbrechen** (“Cancel”) stops at the next safe point; previously saved files are kept.

![Loading indicator for a batch of synthetic PDFs](screenshot-import-progress.png)

![Export progress for synthetic invoices](screenshot-export-progress.png)

During export, the image comparison tolerates limited color differences and small shifts along rendered edges. Small actual changes can therefore pass unnoticed. For individual exports, larger image differences or differing extracted text open the page-by-page visual review. Inspect every page and approve only when its visible content is correct. For text differences, you may optionally exclude individual pages from future text comparisons for that exact PDF; image comparison still runs on every page. By default, no page is excluded. Reset saved exclusions from the PDF's context menu. The final **Alle Seiten freigeben** (“Approve all pages”) click also confirms the current page; for a single-page PDF it is the only click needed.

![Page-by-page visual review with an optional text exclusion for a synthetic attachment](screenshot-fidelity-review.png)

## Edit and map fields

By default the field list is sorted by status, with red fields first. Click a column heading to change the sort order. Select a field, edit its value if necessary and choose **Bestätigen** (“Confirm”). For **mehrdeutig** (“ambiguous”), selecting a suggestion in the value column immediately confirms it. The same applies when you select one of the suggestions above and choose **Bestätigen**. In both cases the app records locally that, for this field, the rules supporting the chosen value take precedence over rules and PDF label matches with other values. If one rule itself proposes several values, the app learns the chosen location as its own rule where this is unambiguous. If an entered or PDF-mapped value is stored as a rule and the field would otherwise be ambiguous on reload, the new rule also takes precedence. Reloading the same or an identically structured PDF then resolves the field; values from learned rules with an anchor text count as confirmed. Select multiple fields with Ctrl or Shift to confirm them together. Use a decimal point for numbers and `YYYY-MM-DD` for dates.

**Alle eindeutigen Vorschläge bestätigen** (“Confirm all unambiguous suggestions”) confirms pending unambiguous suggestions directly, including rule defaults. When multiple PDFs are selected on the left, the app applies the same checks as for an individual PDF to each selected document. Unselected documents are unchanged, and ambiguous or missing values remain open.

Identical suggestions from several locations appear as one value to review and can be confirmed together. If the origin is uncertain, no single PDF location is claimed. A truncated candidate list remains ambiguous.

To map a field, drag it onto matching PDF text. Alternatively choose **Feld im PDF zuordnen** (“Map field in PDF”) and click or draw around the relevant text line. For invoice lines, select a cell in a recognized table with stable column headers. Grouped arrows and the page count control navigation; **− / percent / +** and **Einpassen** (“Fit”) control zoom. Preview resolution accounts for display density within a memory limit. **Legende** (“Legend”) toggles the normally hidden explanation of markings over the right side of the preview.

A manually confirmed value that can be mapped unambiguously to the PDF may be saved automatically as a local layout rule. For line columns, values for all lines must be confirmed unambiguously. Values without unambiguous evidence, suggestions alone and default assumptions are not automatically learned as such rules.

## Reuse rules

Under **Weitere Aktionen** (“More actions”), use **Alle Regeln merken** (“Remember all rules”) or **Ausgewählte Regeln merken** (“Remember selected rules”) to save confirmed mappings directly; a brief notification confirms the save. Invoice values and drafts are not stored; saved defaults remain suggestions. **Zuordnungen & Regeln** (“Mappings & rules”) provides further rule management and import/export. Imported rules are unreviewed: check their suggestions against the original. Rules and versions are stored locally in your user profile.

When exporting rules, existing valid JSON mappings and ZIP rule archives can be replaced after confirmation. Other files are not overwritten.

Under **Zuordnungen & Regeln > Layoutregeln und Versionen verwalten…** (“Mappings & rules > Manage layout rules and versions”), **Alle Regeln löschen** (“Delete all rules”) asks for confirmation, then removes all issuers' rules, their versions and priorities, and unreviewed imports. PDFs are not affected. Use **Regeln als ZIP exportieren…** to back up the mappings first if needed; the ZIP does not include version history or priorities. Importing afterwards does not replace any remaining rules and starts as unreviewed.

![Rule manager with the Delete all rules button and synthetic rules](screenshot-rule-manager.png)

When rules propose different values for a field, select it and use **Regel für dieses Feld bevorzugen…** (“Prefer a rule for this field”). The dialog shows the rules and their proposals. The preference applies only to this field against the displayed rules; it is stored locally and is not included in rule exports. When a rule is improved automatically or an older version is restored, its preferences carry over; deleting a rule removes them. Several rules proposing the same value are not a conflict. For positions, the table whose rules you chose over a disagreeing table takes precedence. New rules with a different value that have not yet been compared remain visible as a conflict. Review and confirm the preferred value in the current pass. Use **Weitere Aktionen** or the context menu to reset the selected field's rule preference; already confirmed values remain unchanged.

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
- **A confirmed value stays red:** Choose **korrigieren** (“Correct”) to edit it. For `BT-106`, compare the sum of net line amounts, excluding VAT, with the PDF. Check the invoice lines as well and do not use the gross total. Confirming the same value again does not resolve a totals mismatch.
- **No hybrid PDF is produced:** Install Java, Ghostscript and an ICC profile as described in the [technical guide](TECHNICAL.md#hybrid-pdf-tools). XML, PDF/A, attachment and fidelity checks must also pass. Image differences beyond the tolerance or text differences require explicit page-by-page approval for an individual export. Text comparison can be optionally excluded on selected pages of that PDF only; image comparison and all other gates remain active.
- **Cloud output folder rejected:** Choose a local, non-synchronized folder. The application cannot detect every form of OS synchronization, so check the location yourself.

## Privacy

Invoice processing, rules and export run locally. Only the explicitly initiated AI mapping transfers data, after consent. Drafts remain in memory; rules and settings are stored in the user profile. Choose local, non-synchronized working and output locations. See [THIRD-PARTY.md](../THIRD-PARTY.md) for third-party notices.
