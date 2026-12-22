# Technical documentation

This document covers setup, validation, packaging and implementation constraints. For day-to-day use, see the [German manual](HANDBUCH.md) or [English user guide](USER-GUIDE.md).

## Status and scope

This is a local desktop pilot for ordinary text-based PDF invoices. The hybrid export test baseline is ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931. Independently emitted CII XML is **not XRechnung** and is not a hybrid PDF. ZUGFeRD 2.6 / Factur-X 1.10, scheduled for 4 January 2027, is not supported; check the applicable requirements before operational use.

Supported invoices have document type 380, two currency decimal places, net-priced lines, tax category S or Z and, where applicable, a bank transfer. OCR, credit notes, cancellations, corrections, partial/final/advance/pro-forma invoices, signed or encrypted PDFs, supporting documents, discounts, surcharges, prepayments, chargebacks and shipping are outside the pilot. Limits are 50 PDFs per batch, 50 MiB and 100 pages per PDF, 500 lines and 256 KiB per mapping. Human review is essential, especially for ambiguous or multi-line items. A zero rate alone does not determine the correct tax category.

Before the Qt migration, a synthetic Windows x64 native startup and technical export samples were checked against pinned validation resources. The complete Qt workflow, macOS, a real invoice, comparison with the original FeRD information package/profile appendix and complete native network isolation have not been accepted. Profile rules come from pinned release mirrors and were compared with a second package. Technical tests do not replace business review or legal approval.

## Run from source

Python 3.13 and [uv](https://docs.astral.sh/uv/) are required. On Windows, from the project directory:

```powershell
uv sync --locked --python 3.13
& '.\.venv\Scripts\python.exe' '.\scripts\install_validation.py'
.\start.bat
```

In VS Code, choose **Terminal > Run Task > Start PDF zu E-Rechnung**. The first explicitly requested Copilot action downloads the runtime matching the SDK version and verifies its SHA-256 checksum; it requires internet access. Other app functions do not require that connection.

On macOS Apple Silicon, from the project directory:

```bash
uv sync --locked --python 3.13
.venv/bin/python scripts/install_validation.py
bash ./start.sh
```

The lock file contains ARM64 wheels; this does not establish macOS functional acceptance.

### Hybrid PDF tools

Hybrid PDF export requires Java, [Ghostscript 10.08.1](https://github.com/ArtifexSoftware/ghostpdl-downloads/releases/tag/gs10081) and a local sRGB ICC profile. The setup script downloads the pinned [veraPDF CLI 1.30.4](https://software.verapdf.org/releases/1.30/) to `.runtime` and verifies the archive and JAR; it does not execute the vendor installer.

The veraPDF JAR, Ghostscript files and ICC profile must match the SHA-256 values in [`resources.json`](../src/e_rechnung/resources.json). Set absolute paths via `ERECHNUNG_VERAPDF_JAR`, `ERECHNUNG_GHOSTSCRIPT` and `ERECHNUNG_ICC` as needed; `ERECHNUNG_JAVA` is optional if Java is on `PATH`. Users are responsible for tools configured through environment variables. `.runtime` is searched in the working or project directory. `ERECHNUNG_RESOURCES` overrides the entire resource directory, including veraPDF. Finder-launched macOS apps normally do not inherit shell variables; start the app from a suitably configured terminal when using these overrides. Ghostscript uses compatibility policy 1 to avoid silently dropping scanned image content; veraPDF independently validates the finished PDF/A-3b output. No hybrid PDF is published if a required tool is missing or fails.

XMP declares the RDF namespace on the RDF element for compatibility with older PDF/A-3 checkers. Existing files are not changed automatically.

New hybrid PDF outputs are registered locally by hashed output path and content digest. Only an unchanged registered PDF that is not a loaded input may be replaced after explicit confirmation; older unregistered files cannot be replaced. The complete checked output is staged before atomic replacement, and changed or linked targets are rejected. CII-XML remains exclusive. Rule exports may replace an existing valid mapping or rule archive after confirmation.

## Validation and tests

Three XML gates check the same bytes: profile XSD, profile Schematron with CodeDB and CEN CII D16B Schematron 1.3.17. The finished hybrid PDF must then pass veraPDF PDF/A-3b validation. The app checks page and text fidelity, compares 144-DPI RGB renders, and reads back the byte-identical `factur-x.xml` and its attachment relationship. XML, PDF/A, attachment and fidelity are separate fail-closed gates.

Matching-size renders may pass with a maximum per-channel difference of 96/255. The first 1/255 of each channel's difference is disregarded as rounding; beyond that, at most 0.5% of color channels may differ and the remaining total deviation may be at most 0.05% of the maximum across all channels. If that first pass fails, the same limits apply to differences outside a two-pixel local color range, measured in both directions. The mean RGB values across each 5×5 neighborhood must also stay within 96/255 per channel, so this fallback is not a blanket increase to the raw pixel limits. Small real changes can still pass. Larger image or extracted-text differences require manual review on individual exports. The review identifies text-difference pages and optionally saves a per-source-PDF exclusion for future text comparisons. Page images are still compared on every page; XML, PDF/A, attachment and publication-integrity gates are unchanged. Exclusions are keyed by absolute source path and content digest and can be cleared from the PDF-list context menu. By default, all pages are compared. The selected-document batch runs without per-document prompts: it reports non-blocking XML warnings together and does not publish documents with failed checks, unresolved visual differences or name conflicts.

The unattended export runs at most two document jobs concurrently in separate temporary directories. Batches with case-insensitively equal output stems run in input order, as do exports with interactive prompts. Saxon and PDFium calls remain serialized; external PDF/A validation and conversion can overlap. Progress counts finished attempts against the approved subset, not the size of the original PDF list.

Run local regression tests with the required resources and tools installed:

```powershell
uv run --offline --locked ruff check src tests scripts
uv run --offline --locked pytest -q
```

Norm tests require the local resources installed as described above; missing evidence is not a pass. CI runs Ruff, synthetic tests (including the current Qt desktop offscreen), pinned XML normative gates and native application builds on Windows and macOS. A separate job exercises the Qt layout and PDF intake using the native Windows platform plugin. Hybrid PDF normative tests with veraPDF and Ghostscript are not part of this CI and are therefore not evidenced by it.

The separate **Qt source replacement** workflow tests the packaged app with a locally modified Qt Widgets library. On Windows the pinned source download, extraction, configuration and compilation have separate time limits and log steps. A failed transfer falls back to a second Qt mirror; both must provide the same pinned archive. Neither a timeout nor a failed smoke test counts as replacement evidence.

## Packaging and releases

The manually dispatched **Build installers** workflow runs only on `main`, repeats CI, and requires approval through the `installer-release` GitHub environment before building both packages. A repository administrator must configure at least one required reviewer under **Settings > Environments** and disable administrator bypass. Missing reviewers make the workflow fail before approval.

After both builds succeed, the workflow creates a GitHub Release with a `v<version>` tag from `pyproject.toml` and attaches both installers. An existing tag causes the run to fail; increase the project version before publishing a new release. The Windows setup installs into the user profile without administrator rights and provides Start menu and uninstall entries. The macOS DMG contains an Apple Silicon app and an Applications shortcut. Neither package is publisher-signed or Apple-notarized.

For a local Windows build, after installing the public validation resources:

```powershell
uv sync --locked --group build
uv run --offline --locked --group build python scripts\package_app.py
```

The bundle is `dist\PDF-zu-E-Rechnung`; NSIS 3 can build `scripts\windows-installer.nsi`. On macOS, run `uv run --offline --locked --group build python scripts/package_app.py`; the workflow additionally creates a DMG. Bundling includes only resource-manifest files verified by SHA-256 before the build, not files from the working or invoice directory.

Installers contain Python, the application, pinned XML resources and the pinned veraPDF CLI. Included license/source material covers veraPDF Maven components, Python runtime notices, Qt/PySide attributions, versioned SaxonC sources/notices and the GraalVM CE license. Java, Ghostscript and the ICC profile remain separate prerequisites. License review and evidence limitations remain open; see [THIRD-PARTY.md](../THIRD-PARTY.md) before redistribution.

## Mappings and rules

The [Mapping v1 schema](../src/e_rechnung/mapping-v1.schema.json) describes reusable layout mappings. JSON uses one-based page numbers and normalized `[left, top, right, bottom]` rectangles in `0..1`; an issuer literal and stable anchors identify a layout. Only known BT fields and parsers are allowed, not paths, URLs or executable expressions.

Header mappings read regions, optionally after a literal; table mappings check column headings. Optional `amount_rows` needs description, quantity, unit-price and amount columns and stop markers within the table region. `quantity_unit` (`HUR` or `C62`) applies there only to lines with a visible quantity. `page_end` extends a header search across pages; `select: "first"` selects the first matching line, and `select: "before-postcode"` selects the line before the first postcode line. `omitted` contains only explicitly omitted optional header IDs. Older application versions may not support these extensions.

Values proposed by mappings, imports, AI or defaults are not confirmations. The editor may suggest document type `380`, currency `EUR`, country `DE`, unit `HUR`, category `S`, payment means `58` and zero amount due as unreviewed assumptions; S is omitted when a zero rate is identified. The pilot rejects divergent payable amounts including zero for positive totals because prepayments are unsupported. For a confirmed transfer, the IBAN must also be confirmed. Mapping defaults include BT-81 `30` only with an unambiguously recognized IBAN; review all defaults against the invoice. Suggested line numbers not present in the PDF are marked as such.

Confirmed suitable mappings can be stored in the local rule database. Imported JSON and ZIP rules are unreviewed; rules can be compared, versioned, replaced, removed and tested against a PDF. Exports contain current rules, not version history. Retention is configurable from 3 to 20 versions, with 10 as the default. Rules for line columns require all line values to be confirmed unambiguously.

## Privacy and storage

Processing, validation and export are local. AI mapping is optional and requires explicit consent: Copilot receives text and layout coordinates for all inspected PDFs, field definitions, the mapping schema and relevant manual/saved mappings; supported models also receive page images. Requests process at most five PDFs sequentially per chunk, with a 600-second request timeout; results are applied only after all chunks complete. Unreadable or unsupported PDFs remain local. Each chunk's text context is limited to 192 KiB; the app reports an oversized context rather than silently truncating it. Provider terms and data processing apply.

Rules, unreviewed imports and versions are stored in SQLite under `%LOCALAPPDATA%\PDF-zu-E-Rechnung` or `~/Library/Application Support/PDF-zu-E-Rechnung`. Drafts remain in memory. The Copilot SDK manages account state in the `copilot` subdirectory; the app does not extract tokens. The app cannot detect all operating-system synchronization; users must choose local, non-synchronized working and output directories. Invoice values must not be logged.
