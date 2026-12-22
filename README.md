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

![Programmfenster mit zwei ausgewählten synthetischen Belegen und einer zu korrigierenden Nettosumme](docs/screenshot.png)

*Programmfenster mit synthetischen Beispieldaten. Die Oberfläche ist derzeit deutschsprachig.*

### Loslegen

1. Laden Sie den passenden Installer von den [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases) herunter. Verfügbar sind ein Windows-Setup und ein macOS-DMG für Apple Silicon.
2. Installieren und starten Sie die Anwendung. Unter Windows geschieht das ohne Administratorrechte; auf macOS ziehen Sie die App aus dem DMG nach „Programme“.
3. Ziehen Sie Text-PDFs in das Fenster oder wählen Sie **PDFs auswählen…**. Beim Laden von bis zu 50 Belegen sehen Sie einen animierten Balken und die aktuelle Dateinummer. Anschließend sind alle Belege markiert; mit **Alle auswählen** stellen Sie die Gesamtauswahl wieder her.
4. Vergleichen Sie die Werte mit der Vorschau. **Alle eindeutigen Vorschläge bestätigen** bestätigt offene eindeutige Werte in allen links markierten PDFs. Mehrdeutige Werte bleiben offen. Die Liste zeigt standardmäßig rote Status zuerst. **Korrigieren** öffnet die Eingabe für einen Wert, der die Prüfung nicht bestanden hat. Die direkte Auswahl eines mehrdeutigen Vorschlags bestätigt den Wert und priorisiert zugehörige eindeutige Regeln für dieses Feld. Wählen Sie anschließend **E-Rechnung speichern…**. Bei Textabweichungen zeigt ein Einzelexport den manuellen Seitenvergleich; einzelne Seiten können optional für dieses PDF künftig vom Textvergleich ausgenommen werden. Der Bildvergleich bleibt aktiv. Sind links mehrere PDFs markiert, speichert die App die freigabefähigen Belege ohne Einzelrückfragen und meldet Hinweise gesammelt.
5. Wählen Sie einen lokalen, nicht synchronisierten Ausgabeordner. Bei einem vorhandenen Dateinamen können Sie einen anderen Namen wählen. Nach Rückfrage lassen sich nur unveränderte, von dieser Version registrierte PDF-Ausgaben überschreiben; Originale und ältere, nicht registrierte Dateien bleiben geschützt.

Die Pfeile mit Seitenzahl steuern die Vorschau, **− / Prozent / +** den Zoom. **Legende** blendet die zunächst verborgene Erklärung rechts über dem PDF ein.

**Wichtig:** Für Hybrid-PDF werden zusätzlich Java, Ghostscript und ein passendes ICC-Profil benötigt. Die Installer enthalten veraPDF; beim Quellcode-Start müssen die Validierungsressourcen eingerichtet werden. Die Pakete sind nicht signiert beziehungsweise nicht von Apple notarisiert; SmartScreen oder Gatekeeper können sie blockieren. macOS ist noch nicht fachlich abgenommen. [Installation, Voraussetzungen und Hilfe](docs/HANDBUCH.md).

### Gut zu wissen

- **Regeln statt Wiederholung:** Bestätigte Zuordnungen lassen sich direkt lokal als Regeln merken. Bei widersprechenden Regeln kann für das betroffene Feld eine Regel bevorzugt werden; fehlende Positionsmengen erhalten den Vorschlag 1. Vorschläge und Standardannahmen bleiben zu prüfen und zu bestätigen.
- **Gleicher Wert, mehrere Fundstellen:** Identische Vorschläge können zusammen bestätigt werden; bei unterschiedlicher Herkunft wird keine einzelne PDF-Fundstelle behauptet.
- **Datenschutz:** Verarbeitung und Export erfolgen lokal. Die optionale KI-Zuordnung sendet erst nach Zustimmung Rechnungsdaten in Teilstapeln von höchstens fünf PDFs an GitHub Copilot und zeigt Bearbeitungsschritte und Wartezeit. Eine bestehende Copilot-Anmeldung kann weiterverwendet werden.
- **Grenzen:** Keine OCR für gescannte Rechnungen. Der Pilot unterstützt nur bestimmte einfache Rechnungen und Steuerfälle; lesen Sie vor der Nutzung die [Einschränkungen](docs/HANDBUCH.md#was-unterstützt-wird).
- **Prüfen bleibt Pflicht:** Der Bildvergleich toleriert kleine Farb- und Kantenabweichungen; bei größeren Abweichungen ist ein visueller Abgleich nötig. Technische Prüfungen ersetzen weder den fachlichen Abgleich noch eine rechtliche Freigabe. Der Pilot hat die Testbaseline ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931; eine separat ausgegebene CII-XML ist keine XRechnung.

➡️ **[Zum deutschen Handbuch](docs/HANDBUCH.md)**

## English

PDF zu E-Rechnung is a local desktop **pilot** for ordinary text-based PDF invoices. It helps you compare extracted invoice data with the original and create a hybrid PDF containing structured invoice data. Matching rules can prepare later invoices with the same layout; you remain responsible for reviewing their contents.

The screenshot above uses synthetic example data. The application interface is currently in German.

### Get started

1. Download the appropriate installer from [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases): Windows setup or macOS DMG for Apple Silicon.
2. Install and start the application. Windows installation does not require administrator privileges; on macOS, drag the app from the DMG into Applications.
3. Drop text-based PDFs into the window or choose **PDFs auswählen…** (“Select PDFs”). An animated bar and the current file number show loading activity for up to 50 invoices. All documents are selected when loading finishes; use **Alle auswählen** (“Select all”) to restore that selection.
4. Compare and confirm values against the preview. The list shows red statuses first by default. **Korrigieren** (“Correct”) focuses the input for a value that failed validation. Selecting an ambiguous suggestion in the table, or selecting it above and confirming, confirms it and records a local priority for that field, so reloading the same layout resolves it again. Then choose **E-Rechnung speichern…** (“Save e-invoice”). If multiple PDFs are selected on the left, the app saves the ready documents without individual prompts and reports warnings together.
5. Choose a local, non-synchronized output folder. If a filename already exists, you can choose another name. After confirmation, only unchanged PDF outputs registered by this version can be overwritten; originals and older, unregistered files remain protected.

Identical suggestions from multiple locations can be confirmed together; no single PDF location is claimed when their origins differ.

Export shows file progress and the current step. Batch exports without individual prompts can process up to two PDFs concurrently, with the same checks for each file.

Use the grouped arrows and page count to navigate, and **− / percent / +** to zoom. **Legende** displays the initially hidden explanation over the right side of the PDF.

**Important:** Hybrid PDFs additionally require Java, Ghostscript and a matching ICC profile. Installers include veraPDF; source installations require validation-resource setup. The packages are unsigned and not notarized by Apple; SmartScreen or Gatekeeper may block them. macOS has not yet been functionally accepted. See [installation and troubleshooting](docs/USER-GUIDE.md).

### Good to know

- **Reusable rules:** Save confirmed mappings locally. When rules conflict, prefer one for the affected field; missing line quantities are suggested as 1. Suggestions and assumptions still require review and confirmation.
- **Reset rules:** Use **Zuordnungen & Regeln > Layoutregeln und Versionen verwalten… > Alle Regeln löschen** to clear rules for all issuers, including version history, priorities, and pending imports. Export a ZIP first if you need to keep the mappings; it does not include history or priorities. PDFs are not affected.
- **Privacy:** Processing and export run locally. The optional AI mapping sends invoice data to GitHub Copilot in chunks of at most five PDFs only after consent and displays processing stages and elapsed time. An existing Copilot sign-in can be reused.
- **Limitations:** There is no OCR for scanned invoices. Only certain simple invoices and tax cases are supported; read the [limitations](docs/USER-GUIDE.md#what-is-supported) before use.
- **Review remains essential:** The image comparison tolerates limited color differences; larger differences require a visual comparison. Technical checks do not replace a substantive review or legal approval.
- **Review is essential:** Technical checks do not replace business review or legal approval. The pilot uses the ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931 test baseline; independently exported CII XML is not XRechnung.

➡️ **[Read the English user guide](docs/USER-GUIDE.md)**

---

[Technical documentation](docs/TECHNICAL.md) · [MIT license](LICENSE) · [Third-party notices and outstanding license evidence](THIRD-PARTY.md)
