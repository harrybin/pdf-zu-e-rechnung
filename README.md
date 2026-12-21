<div align="center">
  <img src="src/e_rechnung/app-icon.png" width="112" alt="PDF zu E-Rechnung logo">

  # PDF zu E-Rechnung

  **PDF rein. Werte prüfen. E-Rechnung speichern.**<br>
  **Drop in a PDF. Review the values. Save an e-invoice.**

  [Deutsch](#deutsch) · [English](#english) · [Handbuch](docs/HANDBUCH.md) · [User guide](docs/USER-GUIDE.md) · [Technical documentation](docs/TECHNICAL.md)
</div>

![Vier Schritte vom PDF zur E-Rechnung: Import, Regeln, Prüfen und Speichern / Four steps from PDF to e-invoice: import, rules, review and save](docs/workflow.svg)

## Deutsch

PDF zu E-Rechnung ist ein lokaler Desktop-**Pilot** für gewöhnliche Text-PDF-Rechnungen. Er unterstützt Sie dabei, erkannte Rechnungsdaten mit dem Original zu vergleichen und ein Hybrid-PDF mit eingebetteten strukturierten Rechnungsdaten zu erstellen. Passende Regeln können spätere Rechnungen desselben Layouts vorbereiten; die fachliche Prüfung bleibt bei Ihnen.

![Programmfenster mit einer synthetischen Testrechnung, PDF-Vorschau und Rechnungsfeldern](docs/screenshot.png)

*Programmfenster mit synthetischen Beispieldaten. Die Oberfläche ist derzeit deutschsprachig.*

### Loslegen

1. Laden Sie den passenden Installer von den [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases) herunter. Verfügbar sind ein Windows-Setup und ein macOS-DMG für Apple Silicon.
2. Installieren und starten Sie die Anwendung. Unter Windows geschieht das ohne Administratorrechte; auf macOS ziehen Sie die App aus dem DMG nach „Programme“.
3. Ziehen Sie eine Text-PDF in das Fenster oder wählen Sie **PDFs auswählen…**. Bis zu 50 Belege sind möglich.
4. Vergleichen Sie die Werte mit der Vorschau und bestätigen Sie sie. Die Liste zeigt standardmäßig rote Status zuerst. Wählen Sie bei mehrdeutigen Angaben zuerst einen Vorschlag oder geben Sie einen Wert ein. Wählen Sie anschließend **E-Rechnung speichern…**.
5. Wählen Sie einen lokalen, nicht synchronisierten Ausgabeordner. Die Anwendung prüft den Export; das PDF-Original wird nicht überschrieben.

Die Pfeile mit Seitenzahl steuern die Vorschau, **− / Prozent / +** den Zoom. **Legende** blendet die zunächst verborgene Erklärung rechts über dem PDF ein.

**Wichtig:** Für Hybrid-PDF werden zusätzlich Java, Ghostscript und ein passendes ICC-Profil benötigt. Die Installer enthalten veraPDF; beim Quellcode-Start müssen die Validierungsressourcen eingerichtet werden. Die Pakete sind nicht signiert beziehungsweise nicht von Apple notarisiert; SmartScreen oder Gatekeeper können sie blockieren. macOS ist noch nicht fachlich abgenommen. [Installation, Voraussetzungen und Hilfe](docs/HANDBUCH.md).

### Gut zu wissen

- **Regeln statt Wiederholung:** Bestätigte Zuordnungen lassen sich direkt lokal als Regeln merken; eine kurze Meldung bestätigt das Speichern. Vorschläge und Standardannahmen müssen geprüft und bestätigt werden.
- **Datenschutz:** Verarbeitung und Export erfolgen lokal. Die optionale KI-Zuordnung sendet erst nach Zustimmung Rechnungsdaten des geladenen Stapels an GitHub Copilot.
- **Grenzen:** Keine OCR für gescannte Rechnungen. Der Pilot unterstützt nur bestimmte einfache Rechnungen und Steuerfälle; lesen Sie vor der Nutzung die [Einschränkungen](docs/HANDBUCH.md#was-unterstützt-wird).
- **Prüfen bleibt Pflicht:** Technische Prüfungen ersetzen weder den fachlichen Abgleich noch eine rechtliche Freigabe. Der Pilot hat die Testbaseline ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931; eine separat ausgegebene CII-XML ist keine XRechnung.

➡️ **[Zum deutschen Handbuch](docs/HANDBUCH.md)**

## English

PDF zu E-Rechnung is a local desktop **pilot** for ordinary text-based PDF invoices. It helps you compare extracted invoice data with the original and create a hybrid PDF containing structured invoice data. Matching rules can prepare later invoices with the same layout; you remain responsible for reviewing their contents.

The screenshot above uses synthetic example data. The application interface is currently in German.

### Get started

1. Download the appropriate installer from [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases): Windows setup or macOS DMG for Apple Silicon.
2. Install and start the application. Windows installation does not require administrator privileges; on macOS, drag the app from the DMG into Applications.
3. Drop a text-based PDF into the window or choose **PDFs auswählen…** (“Select PDFs”). You can load up to 50 invoices.
4. Compare and confirm values against the preview. The list shows red statuses first by default. For ambiguous fields, first select a suggestion or enter a value. Then choose **E-Rechnung speichern…** (“Save e-invoice”).
5. Choose a local, non-synchronized output folder. The application validates the export; it does not overwrite the original PDF.

Use the grouped arrows and page count to navigate, and **− / percent / +** to zoom. **Legende** displays the initially hidden explanation over the right side of the PDF.

**Important:** Hybrid PDFs additionally require Java, Ghostscript and a matching ICC profile. Installers include veraPDF; source installations require validation-resource setup. The packages are unsigned and not notarized by Apple; SmartScreen or Gatekeeper may block them. macOS has not yet been functionally accepted. See [installation and troubleshooting](docs/USER-GUIDE.md).

### Good to know

- **Reusable rules:** Save confirmed mappings locally with a brief confirmation notification. Suggestions and assumptions still require review and confirmation.
- **Privacy:** Processing and export run locally. The optional AI mapping sends invoice data from the loaded batch to GitHub Copilot only after consent.
- **Limitations:** There is no OCR for scanned invoices. Only certain simple invoices and tax cases are supported; read the [limitations](docs/USER-GUIDE.md#what-is-supported) before use.
- **Review is essential:** Technical checks do not replace business review or legal approval. The pilot uses the ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931 test baseline; independently exported CII XML is not XRechnung.

➡️ **[Read the English user guide](docs/USER-GUIDE.md)**

---

[Technical documentation](docs/TECHNICAL.md) · [MIT license](LICENSE) · [Third-party notices and outstanding license evidence](THIRD-PARTY.md)
