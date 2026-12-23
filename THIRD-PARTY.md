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
The [Qt Base 6.10.1 source archive](https://download.qt.io/archive/qt/6.10/6.10.1/submodules/qtbase-everywhere-src-6.10.1.tar.xz)
used for replacement testing has SHA-256
`5a6226f7e23db51fdc3223121eba53f3f5447cf0cc4d6cb82a3a2df7a65d265d`.
The [Qt SVG](https://download.qt.io/archive/qt/6.10/6.10.1/submodules/qtsvg-everywhere-src-6.10.1.tar.xz)
and [Qt Image Formats](https://download.qt.io/archive/qt/6.10/6.10.1/submodules/qtimageformats-everywhere-src-6.10.1.tar.xz)
source archives have SHA-256
`c02f355a58f3bbcf404a628bf488b6aeb2d84a94c269afdb86f6e529343ab01f` and
`498eabdf2381db96f808942b3e3c765f6360fe6c0e9961f0a45ff7a4c68d7a72` respectively.
The `licenses/qt*-6.10.1-attributions.zip` archives contain the upstream attribution
records, their referenced license files and each module's `LICENSES/` directory. They
can be regenerated offline with `scripts/create_qt_attributions.py` and the verified
source archives. This material is deliberately overinclusive: it describes source trees,
not the components proven to be present in either shipped PySide wheel, and does not
establish a complete notice package. Source license directories include alternative
commercial-license references; their inclusion does not grant a commercial license.
The [PySide and Shiboken 6.10.1 source archive](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.10.1-src/pyside-setup-everywhere-src-6.10.1.tar.xz)
has SHA-256 `fd54f40853d61dfd845dbb40d4f89fbd63df5ed341b3d9a2c77bb5c947a0a838`.
Its source attributions and referenced license files are likewise included in
`licenses/pyside-setup-6.10.1-attributions.zip`; the same limitations apply.

For SaxonC-HE 13.1.1, Saxonica identifies SaxonJ 13.1 and GraalVM Community Edition
25.0.1 as build inputs, and describes SaxonC-HE as open source under MPL-2.0. The
[Saxon-HE 13.1 GitHub release](https://github.com/Saxonica/Saxon-HE/releases/tag/SaxonHE13-1)
publishes `saxon13-1source.zip` (SHA-256
`2c9ff507ec9ec8b7864d3e0cdb6d60eb5d48bd7aa772153b0594063b744bc00d`), containing 1,856
Java sources. The same release publishes `saxon-resources-13.zip` (SHA-256
`688db7101493f6ca0e211a42067219238bbe005e33e9b75d7f516ac6c442f30f`), whose `notices/`
directory contains the Saxon MPL text and ICU-J, JLine2 and XML Resolver notices.

The public PyPI 13.1.1 release contains platform wheels but no source distribution. The
locked Windows and macOS ARM64 wheels (SHA-256 `577c6bba1d4633ac8bc4b960329f42c5e28ee38e9ed7216712c941e36586790c`
and `1882728633e9c7961d8459d506baaa56d5b9ff2fdcdc42442b7a05d36c7b3698`) each contain
the generated `saxonc/saxonc.cpp` and two Cython support headers, but no `.pyx` or `.pxd`
files. The official Saxonica 13.1.1 Windows and macOS ARM64 packages additionally include
the C/C++ API source, its build metadata, headers, and `notices/` files. Their hashes and
the extracted paths are recorded in `licenses/saxonche-13.1.1-source.zip`; its generator
validates the package and wheel hashes before creating the reproducible archive.

The same archive includes the GraalVM Community Edition 25.0.1 `LICENSE` from the exact
[upstream source tag](https://github.com/oracle/graal/tree/vm-25.0.1), also provided as
`licenses/graalvm-ce-25.0.1-LICENSE.txt`. However, Saxonica's package README explicitly
distinguishes the C/C++ API sources from its GraalVM Native Image core, which is shipped as
compiled libraries. Saxonica's [13.1.1 release notes](https://blog.saxonica.com/announcements/2026/10/saxon-12.10.1-13.1.1.html)
state those libraries were rebuilt with updates removing affected eMudhra root
certificates. The available 13.1 Java source does not establish corresponding source for
that patch-level native-image change. The exact GraalVM components and all notices
contained in the native core also remain unmapped; this archive is evidence for the
published sources and license, not a complete corresponding-source/build package for the
native core. Saxonica's [13/README](https://github.com/Saxonica/Saxon-HE/blob/main/13/README.md)
points to a raw-source mirror for the latest patches at
`https://saxonica.plan.io/projects/saxonmirrorhe/repository`; an unauthenticated request
during this review redirected to a login page, so it was not treated as an accessible
source artifact.

CI records a hash inventory and extracts available license evidence from each built platform bundle
as a temporary artifact; its `INDEX.txt` maps extracted evidence to its original paths. That
evidence is for inspection; it is not a complete license notice package, does not identify every
component inside a binary, and does not establish redistribution compliance.

For easier access, packaging also copies the license and notice files and Maven component
metadata embedded in the verified veraPDF JAR to `licenses/verapdf-notices.zip`, preserving
their paths within the JAR. `licenses/verapdf-1.30.4-sources.zip` contains the Maven source
JARs for all 20 coordinates discovered in that CLI JAR's embedded `pom.properties`; its
`SOURCE-INDEX.txt` records the exact coordinates and SHA-256 digest for every nested source
archive. `scripts/create_verapdf_sources.py` verifies those digests before creating the
bundle. The JAR notices and source archives are now provided together; this does not replace
review of license compatibility or prove coverage of native components not represented by
the embedded Maven metadata.

The `licenses/` directory also contains the [Apache-2.0 license text](https://www.apache.org/licenses/LICENSE-2.0.txt)
and unmodified license texts from the versioned upstream
[veraPDF applications release](https://github.com/veraPDF/veraPDF-apps/blob/v1.30.4/LICENSE.MPL),
[CEN validation release](https://github.com/ConnectingEurope/eInvoicing-EN16931/blob/validation-1.3.17/LICENSE.txt)
and [Copilot SDK release](https://github.com/github/copilot-sdk/blob/v2.0.12/LICENSE).
Their inclusion does not resolve the remaining component-specific notices or source obligations.

The inspected 0.3.0 CI bundles each contained metadata for 39 Python distributions and the
veraPDF JAR's embedded notices and Maven metadata. The Windows PySide6 and Shiboken metadata
contained only a commercial-license reference; the inspected macOS wheel metadata did not
include their license files. The inspected builds also lacked wheel-supplied license files for
SaxonC-HE, the Copilot SDK and iso4217. The source-versioned Copilot SDK license has since been
added to `licenses/`. An iso4217 attribution based on the 1.16.20260101 source distribution
metadata has also been added; the source archive does not include a separate license file.
SaxonC's versioned Java, C/C++ API and wrapper sources and notices, and the GraalVM license
are now included. Exact patch-level native-image source completeness, all embedded native
notices, and replacement with compatible modified Qt libraries remain unverified.

The Windows CI bundle inspected for the 0.3.0 preparation contained Qt Core, Gui, Network, Svg and Widgets libraries,
PySide6 and Shiboken bindings, Microsoft runtime libraries and `opengl32sw.dll`. Its Qt plugins
included platform, image-format, icon-engine, TLS, network-information, style and input plugins.
The macOS CI bundle contained Qt Core, DBus, Gui, Network, Svg and Widgets frameworks, PySide6 and
Shiboken bindings, and platform, image-format, icon-engine, TLS, network-information, style and input
plugins. Both builds contained the pinned veraPDF JAR and Python distribution metadata. These
inventories identify components to review; they do not establish complete notices or the licenses
of embedded dependencies.

## Inspected Python distributions

The inspected Windows and macOS ARM64 0.3.0 CI bundles contained the same 39 distribution
names and versions below. License labels come from their bundled metadata or license files;
they are inventory evidence, not a determination that every notice or native dependency
has been identified. See `uv.lock` and the platform inventory artifacts for exact files.

| Distribution | Version | Metadata license |
|---|---|---|
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.3 | MIT |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| factur-x | 7.10 | BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| iso4217 | 1.16.20260101 | Public Domain |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| lxml | 6.1.1 | BSD-3-Clause; native dependencies separate |
| microsoft-copilot-sdk | 2.0.12 | MIT |
| pdf-zu-e-rechnung | 0.3.0 | MIT |
| pdfminer.six | 20260107 | MIT |
| pdfplumber | 0.11.11 | MIT classifier |
| pillow | 13.0.0 | MIT-CMU |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| pypdf | 6.7.5 | BSD-3-Clause |
| pypdfium2 | 5.15.2 | See bundled license files and PDFium dependency notices |
| PySide6-Essentials | 6.10.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| python-stdnum | 2.2 | LGPL; version not specified in wheel metadata |
| referencing | 0.37.0 | MIT |
| requests | 2.34.2 | Apache-2.0 |
| rpds-py | 2026.9.1 | MIT |
| saxonche | 13.1.1 | Not specified in wheel metadata; see Saxonica source above |
| shiboken6 | 6.10.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| tkinterdnd2 | 0.7.0 | MIT classifier; tkdnd notices separate |
| typing_extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.0 | MIT |

At package time, `scripts/create_python_notices.py` walks the locked runtime
dependency graph and places each installed distribution's license files and
metadata in `licenses/python-package-notices.zip`. The archive has an index of
the exact files and hashes. Package-reported metadata labels are evidence, not
a legal determination; bundled native components and any missing upstream
notices still require separate review.

An isolated Windows 0.3.0 test replaced the PySide6 wheel's Qt Widgets library with a different
official Qt 6.10.1 SDK build. The packaged application's offscreen smoke test passed before and
after the replacement. Replacing it with the older Qt 6.10.0 build timed out; compatibility of
that mixed-version combination was not established. These checks cover one unmodified
alternative library only, not a recipient-modified build or other Qt components.

A subsequent [Windows CI test](https://github.com/harrybin/pdf-zu-e-rechnung/actions/runs/51106484499/job/157815167243)
rebuilt Qt Widgets from modified Qt 6.10.1 source, replaced the DLL in an isolated
copy of the packaged app, and verified that its offscreen smoke test emitted the
marker from the rebuilt library. This does not establish replacement of other Qt
components.

On the macOS ARM64 CI runner, the same smoke test passed after replacing Qt Widgets in
an isolated copy of the app with a different official Qt 6.10.1 SDK build. A subsequent
[CI test](https://github.com/harrybin/pdf-zu-e-rechnung/actions/runs/50633089830) also
built Qt Widgets from modified Qt 6.10.1 source, observed its test marker and verified the
library was loaded from the app rather than the build directory. This does not establish
replacement of other Qt components or behavior on macOS Intel or a separately signed
distribution. An earlier source build loaded additional Qt libraries from its build
directory and did not pass the smoke test.
