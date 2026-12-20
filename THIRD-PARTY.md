# Third-party components

The application source license does not apply to third-party packages, validator rules, Java, external tools or ICC profiles. Native application bundles include the pinned veraPDF CLI JAR; Java, Ghostscript, ICC profiles and standards publications are not included. Keep the vendors' license and attribution files with any separately acquired distribution.

| Component | Purpose | License / source |
|---|---|---|
| pdfplumber / pdfminer.six | PDF words and positions | MIT; [pdfplumber](https://github.com/jsvine/pdfplumber) |
| factur-x | CII serialization, XMP and hybrid attachment | BSD-3-Clause; [Akretion](https://github.com/akretion/factur-x) |
| lxml | XML parsing and XSD | BSD-3-Clause (native libraries retain their own licenses); [lxml](https://github.com/lxml/lxml) |
| SaxonC-HE | Local Schematron XSLT execution | MPL-2.0; [Saxonica licensing and source information](https://www.saxonica.com/html/saxon-c/index.html). Its source is generally marked incompatible with secondary licenses; assess the actual bundled components separately |
| pypdf / pypdfium2 / Pillow | PDF object checks and rendering | BSD-3-Clause / Apache-2.0 or BSD-3-Clause for the binding (PDFium and dependencies have separate notices) / MIT-CMU for Pillow 13.0.0; inspect installed wheel notices and native dependencies |
| jsonschema, iso4217, python-stdnum | Mapping structure and codes | MIT, Public Domain (per wheel metadata), LGPL respectively; pinned in `uv.lock` |
| Microsoft Copilot SDK | Optional GitHub Copilot integration | MIT; [GitHub Copilot SDK](https://github.com/github/copilot-sdk); bundled runtime has separate notices |
| PySide6 Essentials / Shiboken6 / Qt | Qt desktop interface | LGPL-3.0-only or GPL-2.0-only or GPL-3.0-only for the Python bindings; Qt modules and bundled components carry their own licenses. See [Qt licensing](https://doc.qt.io/qt-6.10/licensing.html), [Qt LGPLv3](https://doc.qt.io/qtforpython-6.10/overviews/qtdoc-lgpl.html) and [Qt for Python third-party notices](https://doc.qt.io/qtforpython-6.10/licenses.html). |
| tkinterdnd2 / tkdnd | Native file drag-and-drop | MIT; [tkinterdnd2](https://github.com/Eliav2/tkinterdnd2); bundled tkdnd has separate notices |
| FeRD / FNFE-MPE technical files | Profile XSD, XSLT and CodeDB | [FeRD rights and Apache-2.0 technical artifacts](https://www.ferd-net.de/en/ueber-uns/ressourcen-1/veroeffentlichungen/disclaimer-and-rights-of-use-zugferd); no specification prose included |
| CEN/TC 434 CII validation 1.3.17 | Independent XML checks | [EUPL-1.2 release](https://github.com/ConnectingEurope/eInvoicing-EN16931/releases/tag/validation-1.3.17) |
| veraPDF CLI 1.30.4, Java | Standalone PDF/A verification | [veraPDF GPL-3.0-or-later or MPL-2.0](https://verapdf.org/license/); the JAR contains third-party license and notice files. Java license per separately installed runtime |
| Ghostscript and sRGB profile | Standalone PDF/A conversion | [Artifex AGPL or commercial licensing](https://www.ghostscript.com/licensing/); ICC separately supplied under applicable profile terms |

[Resource manifest](src/e_rechnung/resources.json): exact Windows tool archive / observed file hashes, XML input rules, provenance and local paths. `uv.lock` enumerates direct and transitive Python dependencies and their distribution hashes. License compatibility and notices must be resolved separately before redistribution.

## Qt distribution status

The current native bundles are **not cleared for redistribution**. Before distributing them:

- Include the applicable LGPLv3 and GPLv3 license texts and prominent notices with each copy.
  Packaging includes the unmodified GNU license texts in `licenses/`, but the complete
  set of component-specific notices still needs verification.
- Inventory the exact shipped Qt modules, plugins and other bundled dependencies and include their applicable copyright and third-party notices. Some Qt modules are GPL-only.
- Provide the corresponding source and installation information where required, and verify that recipients can replace the LGPL libraries with compatible modified versions. A PyInstaller folder layout alone is not proof of compliance.
- Review the applicable licenses and distribution method for each platform. These notes are not a legal determination.
- Review veraPDF and the JAR's embedded third-party notices and provide applicable notices and source availability required by the chosen licenses.

Versioned upstream source starting points are [Qt 6.10.1](https://download.qt.io/archive/qt/6.10/6.10.1/single/),
[PySide6 and Shiboken 6.10.1](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.10.1-src/),
[veraPDF applications 1.30.4](https://github.com/veraPDF/veraPDF-apps/tree/v1.30.4), and
[veraPDF library 1.30.4](https://github.com/veraPDF/veraPDF-library/tree/v1.30.4).
These links are starting points, not proof that all corresponding sources for the shipped binaries
and their dependencies have been identified or made available under the applicable terms.

CI records a hash inventory and extracts available license evidence from each built platform bundle
as a temporary artifact. That evidence is for inspection; it is not a complete license notice package,
does not identify every component inside a binary, and does not establish redistribution compliance.

The Windows bundle inspected before adding `licenses/` includes the veraPDF JAR's embedded
notices and dependency metadata, but its PySide6 and Shiboken metadata contained only the
commercial-license reference. Their source availability, third-party notices and replacement
with compatible modified libraries remain unverified. Rebuilt Windows and macOS bundles require
a separate inventory and replacement test.

The inspected Windows bundle contained Qt Core, Gui, Network, Svg and Widgets libraries,
PySide6 and Shiboken bindings, Microsoft runtime libraries and `opengl32sw.dll`. Its Qt plugins
included platform, image-format, icon-engine, TLS, network-information, style and input plugins.
This inventory identifies components to review; it does not establish their complete notices
or the licenses of their embedded dependencies.
