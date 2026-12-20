# PDF zu E-Rechnung

Lokaler Desktop-Pilot für gewöhnliche Text-PDF-Rechnungen. Er liest bis zu **50 PDFs**, zeigt Vorschläge mit Fundstellen, fragt fehlende oder mehrdeutige Daten ab und kann bestätigte Layoutregeln wiederverwenden. Belegverarbeitung und Export bleiben lokal; die optionale KI-Zuordnung sendet nach Zustimmung den Text und nach Möglichkeit Seitenbilder des Stapels an GitHub Copilot. Der Hybridexport hat die Testbaseline **ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931**. Eine separat über die Programmschnittstelle ausgegebene CII-XML ist keine XRechnung und kein Hybrid-PDF.

## Installer

Der GitHub-Actions-Workflow **PR CI** prüft Pull Requests mit Ruff, synthetischen Tests, den gepinnten XML-Normprüfungen und nativen App-Builds unter Windows und macOS. Die Windows-UI-Tests laufen isoliert; die Hybrid-PDF-Normtests mit veraPDF und Ghostscript sind nicht Bestandteil dieser CI und damit nicht nachgewiesen.

Der Workflow **Build installers** startet ausschließlich manuell auf `main`. Er wiederholt zuerst die CI-Prüfungen und wartet danach auf eine ausdrückliche GitHub-Environment-Freigabe, bevor er Windows- und macOS-Installer erstellt. Dafür muss ein Repository-Administrator unter **Settings > Environments** das Environment `installer-release` mit mindestens einem **Required reviewer** konfigurieren und die Umgehung der Schutzregeln durch Administratoren deaktivieren. Ohne konfigurierte Reviewer schlägt der Lauf vor der Freigabe fehl. Nach erfolgreichen Builds erstellt der Workflow automatisch ein GitHub-Release mit dem Tag `v<Version>` aus `pyproject.toml` und hängt beide Installer an. Ein erneuter Lauf mit bereits vorhandenem Tag wird abgebrochen; für eine neue Veröffentlichung muss zuerst die Projektversion erhöht werden.

Der Windows-Installer installiert ohne Administratorrechte im Benutzerprofil und legt einen Startmenüeintrag sowie eine Deinstallation an. Auf macOS wird die App aus dem DMG nach „Programme“ gezogen. Die erzeugten Pakete sind nicht mit einem Herausgeberzertifikat signiert oder von Apple notarisiert; Windows SmartScreen bzw. macOS Gatekeeper können sie deshalb blockieren. macOS ist noch nicht fachlich abgenommen. Der Anwendungscode steht unter der [MIT-Lizenz](LICENSE); für mitgelieferte Komponenten gelten eigene Bedingungen. Vor einer Weiterverteilung sind die Lizenzhinweise und Lizenzvereinbarkeit gemäß [THIRD-PARTY.md](THIRD-PARTY.md) zu prüfen.

Die Installer enthalten Python, die App, die hashgeprüften XML-Prüfressourcen und die gepinnte veraPDF-CLI. Lizenzhinweise und versionsgebundene Maven-Quellen für veraPDF sowie Hinweise aus den Python-Laufzeitabhängigkeiten werden unter `licenses` mitgeliefert; Qt-/PySide-Attributionen und die versionierten SaxonC-Quell-/Hinweisdateien einschließlich der GraalVM-CE-Lizenz liegen dort ebenfalls bei. Die vollständige Lizenzprüfung bleibt offen; Details und Evidenzgrenzen stehen in [THIRD-PARTY.md](THIRD-PARTY.md). **Java, Ghostscript und ICC-Profil** müssen für Hybrid-PDF weiterhin getrennt bereitgestellt werden. Bei Bedarf lassen sich die Werkzeugpfade über `ERECHNUNG_VERAPDF_JAR`, `ERECHNUNG_GHOSTSCRIPT` und `ERECHNUNG_ICC` konfigurieren; `ERECHNUNG_JAVA` ist optional. `ERECHNUNG_RESOURCES` überschreibt den gesamten eingebauten Ressourcenordner, einschließlich veraPDF. macOS-Finder-Apps übernehmen Shell-Umgebungsvariablen normalerweise nicht: Für diese Konfiguration die App aus einer passend eingerichteten Terminalumgebung starten. Auch mit Installer bleiben sämtliche Exportprüfungen verpflichtend.

Zum lokalen Bauen Python 3.13, `uv` und die öffentlichen Prüfressourcen wie unten installieren. Danach im jeweiligen Zielbetriebssystem:

```powershell
uv sync --locked --group build
uv run --offline --locked --group build python scripts\package_app.py
```

Auf macOS denselben Befehl mit `scripts/package_app.py` verwenden. Das Windows-Bundle liegt anschließend unter `dist\PDF-zu-E-Rechnung`; mit NSIS 3 kann `scripts\windows-installer.nsi` zum Setup kompiliert werden. Der Workflow erstellt auf macOS zusätzlich ein DMG. Es werden ausschließlich die im Ressourcenmanifest gelisteten, vor dem Build SHA-256-geprüften XML-Dateien und die gepinnte veraPDF-CLI übernommen, keine Dateien aus dem Arbeits- oder Belegordner.

## Windows: einrichten und starten

Voraussetzungen: Python **3.13** und [uv](https://docs.astral.sh/uv/). Die Oberfläche nutzt PySide6/Qt. Aus dem Projektordner zunächst die öffentlichen Abhängigkeiten und Prüfregeln bereitstellen:

```powershell
uv sync --locked --python 3.13
& '.\.venv\Scripts\python.exe' '.\scripts\install_validation.py'
```

Der erste ausdrücklich gewählte Copilot-Aufruf lädt die zur SDK-Version passende Laufzeit automatisch herunter und prüft ihre SHA-256-Prüfsumme. Dafür ist eine Internetverbindung erforderlich; die anderen App-Funktionen brauchen sie nicht.
Das Programmsymbol wird im Fenster und unter Windows in der Taskleiste angezeigt.

```powershell
.\start.bat
```

In VS Code **Terminal > Run Task > Start PDF zu E-Rechnung** wählen.

Für **Hybrid-PDF** zusätzlich Java und für gewöhnliche PDFs einen getrennt installierten [Ghostscript 10.08.1](https://github.com/ArtifexSoftware/ghostpdl-downloads/releases/tag/gs10081) samt lokalem sRGB-ICC-Profil bereitstellen. Das Setup-Skript lädt die gepinnte [veraPDF-CLI 1.30.4](https://software.verapdf.org/releases/1.30/) in `.runtime` und prüft Archiv und JAR vor der Verwendung; der Anbieter-Installer wird nicht ausgeführt. Bei eigener Installation die absoluten lokalen Pfade über `ERECHNUNG_VERAPDF_JAR`, `ERECHNUNG_GHOSTSCRIPT` und `ERECHNUNG_ICC` setzen; `ERECHNUNG_JAVA` ist optional, wenn Java im `PATH` steht. Die veraPDF-JAR sowie die Ghostscript-Dateien und das ICC-Profil müssen dem SHA-256 im [Ressourcenmanifest](src/e_rechnung/resources.json) entsprechen; per Variable gesetzte eigene Werkzeuge verantwortet der Anwender. `.runtime` wird im Startordner oder im Projektordner gesucht, alternativ `ERECHNUNG_RESOURCES` setzen. Bei fehlendem oder fehlerhaftem Werkzeug wird kein Hybrid-PDF ausgegeben.

Die XMP-Metadaten deklarieren den RDF-Namespace auch direkt am RDF-Element, damit ältere Prüfprogramme das PDF/A-3-Profil erkennen. Bereits erzeugte Dateien werden nicht geändert; für die kompatible Fassung den Beleg erneut in einen anderen Ausgabeordner exportieren.

### macOS (Apple Silicon, noch nicht abgenommen)

Python 3.13, `uv` und für Hybrid zusätzlich lokales Java und einen separat installierten nativen Ghostscript-Pfad samt ICC verwenden. Aus dem Projektordner:

```bash
uv sync --locked --python 3.13
.venv/bin/python scripts/install_validation.py
bash ./start.sh
```

In VS Code **Terminal > Run Task > Start PDF zu E-Rechnung** wählen.

Die optionalen `ERECHNUNG_*`-Variablen gelten auch auf macOS. Die Lockdatei enthält ARM64-Wheels; das ist kein macOS-Funktionsnachweis.

## Belege verarbeiten

**Schnellablauf:** PDF auf den Belegstapel oder die PDF-Vorschau ziehen. Passende lokale Regeln
werden beim Einlesen angewendet. **E-Rechnung speichern…** zeigt den ausgewählten Beleg und
seine erkannten Werte nebeneinander. Nach dem Abgleich die Vorschläge gemeinsam bestätigen und
den lokalen Ausgabeordner wählen. Fehlende, mehrdeutige oder fachlich unzulässige Angaben müssen
vorher in der Feldliste korrigiert werden. Standardannahmen und nicht im PDF belegte
Positionsnummern sind in der Vorschau gekennzeichnet. Bei Bedarf bleibt die optionale
KI-Zuordnung eine gesonderte Aktion mit Zustimmung zur Datenübertragung.

Fenstergröße, Aufteilung und Tabellenspalten einschließlich der gewählten Sortierung werden
beim Schließen lokal im Benutzerprofil gespeichert; Rechnungsdaten gehören nicht dazu.

Die häufigen Feldaktionen stehen in der oberen Aktionsleiste. **Weitere Aktionen** enthält
unter anderem „Position hinzufügen“, „Position entfernen“ und die Regelaktionen.
Die übrige Regelverwaltung sowie Copilot stehen unter **Zuordnungen & Regeln**;
Stapel- und CII-XML-Export befinden sich unter **Datei**.

1. **PDFs auswählen…** oder ein bis 50 PDFs auf den **Belegstapel** ziehen. Wie bei der Dateiauswahl ersetzt ein neuer Stapel den bisherigen. Die Liste zeigt Status und Fehler je Dokument. Mit **Datei > Beleg aus Stapel entfernen…** lässt sich der ausgewählte Beleg aus dem Stapel nehmen, sobald kein Vorgang läuft. Sein Prüfstand geht verloren; die Originaldatei und die übrigen Belege bleiben unverändert. In der Mitte erscheint eine lokale **PDF-Vorschau**, mit Seitennavigation, Zoom und ausblendbarer Legende. Bei vergrößerter Ansicht kann mit den Bildlaufleisten oder dem Mausrad geblättert werden; Umschalt+Mausrad bewegt horizontal. **Einpassen** zeigt wieder die ganze Seite. Blau markiert Fundstellen mit Zuordnung, Orange gestrichelt erkannte Fundstellen ohne Zuordnung und Rot noch nicht zugeordneten Text. Das ausgewählte Feld wird dicker umrandet; ein Doppelklick auf eine Markierung wählt das Feld. **Zuordnungen & Regeln > PDF-Text anzeigen** öffnet zusätzlich die lokal extrahierten Fundstellen.
2. In Kopf und Positionen die Angaben bestätigen oder korrigieren. Ein Klick auf eine Spaltenüberschrift sortiert die Ansicht; ein weiterer kehrt die Reihenfolge um. Die Positionsreihenfolge im Beleg bleibt unverändert. Für unterstützte feste Codes wie Belegtyp, Währung und Steuerkategorie bietet das Eingabefeld eine Auswahlliste. Für fehlende Angaben werden **380** (Rechnung), **EUR**, **DE**, **HUR**, **S** und **0** für den offenen Zahlbetrag (BT-115) als ungeprüfte Standardannahmen vorgeschlagen; S entfällt bei einem erkennbaren Nullsatz. Der offene Zahlbetrag muss fachlich geprüft werden: Bei positiven Rechnungssummen weist der Pilot abweichende Zahlbeträge einschließlich 0 zurück, da Vorauszahlungen nicht unterstützt werden. Fehlende Positionsnummern werden kollisionsfrei anhand der angezeigten Zeilenreihenfolge vorgeschlagen und ausdrücklich als nicht im PDF belegt gekennzeichnet. Mehrere Felder können mit Strg bzw. Umschalt ausgewählt und über **Bestätigen** gemeinsam bestätigt werden. **Enter** im Eingabefeld bestätigt ebenfalls die aktuelle Auswahl. Bei Fokus in der Angaben-/Positionsliste wählt **Strg+A** alle Einträge aus. Ist genau eine Zeile ausgewählt, wechselt die erste eingegebene Taste in das Eingabefeld und ersetzt dessen bisherigen Inhalt. Bei gleichartigen Feldtypen kann ein gemeinsamer Wert eingegeben und auf alle ausgewählten Felder gesetzt werden. Ausgewählte leere optionale Kopffelder werden ohne gemeinsame Eingabe als ausgelassen markiert; mehrdeutige und fehlende Pflichtfelder bleiben prüfpflichtig. Auslassungen können ausdrücklich als Regel gespeichert und bei passendem Layout wiederverwendet werden, sofern kein Wert erkannt wurde. **Weitere Aktionen > Eindeutige Vorschläge prüfen** zeigt alle noch offenen eindeutigen Vorschläge des aktuellen Belegs mit Feldnamen und Werten zur gemeinsamen Bestätigung an. Zahlen manuell mit Dezimalpunkt, Daten mit `JJJJ-MM-TT` eingeben. Mehrdeutiges bleibt offen; ein optionaler Vorschlag kann ausdrücklich ausgelassen werden. Kontrolliere Positionenzahl, Zuordnung und Summen gegen das PDF.
   Fehlende Pflichtfelder sind mit „fehlt“ gekennzeichnet; Vorschläge bleiben ungeprüft. Blockiert die lokale Prüfung die Freigabe, kennzeichnet sie die betroffenen Felder als „prüfen“. Die betroffenen Felder werden zur Korrektur ausgewählt. Fehlen alle Positionen, erscheint ein Hinweis. Fehlt die Zahlungsart (BT-81), wird **58** (SEPA-Überweisung) als ungeprüfter Standard vorgeschlagen. Erkannte Werte und Regelvorschläge haben Vorrang. Für eine bestätigte Überweisung muss auch die IBAN (BT-84) bestätigt werden.
3. Ein [Mapping v1](src/e_rechnung/mapping-v1.schema.json) ist eine Layoutzuordnung; eine **Regel** ist eine lokal gespeicherte Mapping-Zuordnung für spätere Belege. Ein Import ist zunächst ungeprüft. **Weitere Aktionen > Alle Regeln merken** speichert eindeutig zugeordnete, bestätigte Felder; **Weitere Aktionen > Ausgewählte Regeln merken** beschränkt dies auf die ausgewählten bestätigten Felder. Für ausgewählte, bestätigte Belegtypen (380) und Steuersätze (BT-152) kann die Regel ausdrücklich einen Standardwert speichern; beim passenden Aussteller wird dieser nur als Vorschlag eingeblendet, auch für später durch KI oder manuell hinzugefügte Positionen. Einen pauschalen Steuersatz ohne passende gespeicherte Regel gibt es nicht. Bei Positionsspalten müssen die Werte aller Positionen eindeutig bestätigt sein. **Regeln verwalten** zeigt, vergleicht, versioniert, ersetzt oder entfernt gespeicherte Regeln. Unter **Zuordnungen & Regeln** lassen sich die aktuelle Mapping-Vorschau als JSON und die aktuellen Regeln zusammen mit einer vorhandenen Vorschau als ZIP exportieren; einzelne Regeln können in der Regelverwaltung als JSON exportiert werden. JSON-Regeln und ZIP-Archive werden beim Import ungeprüft im lokalen Regelspeicher (Benutzerverzeichnis, siehe unten) gespeichert und beim Einlesen passender PDFs automatisch als ungeprüfte Vorschau geladen – auch nach einem Neustart. Ihre Werte bleiben Vorschläge, bis sie bestätigt werden. Unter **Regeln verwalten > Im PDF prüfen** lassen sie sich gezielt für einen Beleg laden und nach Bestätigung als Regel speichern. Das ZIP enthält aktuelle Regeln, keine Versionshistorie. Die Aufbewahrung lokaler Versionen ist auf 3 bis 20 einstellbar (Standard: 10).
4. **KI-Zuordnung vorschlagen** fragt vor der Übertragung nach Zustimmung. Copilot erhält **alle geprüften PDFs des geladenen Stapels** in einem gemeinsamen Kontext: extrahierten Text mit Layoutkoordinaten, Felddefinitionen, das Mapping-Schema und pro PDF passende manuelle und gespeicherte Zuordnungen. Nicht lesbare oder nicht unterstützte PDFs bleiben lokal. Nur zustimmen, wenn die Übertragung sichtbarer Rechnungsdaten einschließlich enthaltener Anlagen zulässig ist. Anbieterbedingungen und Datenverarbeitung von GitHub und dem Modellanbieter gelten.
5. Wenn ein verfügbares Modell alle Seitenbilder aufnehmen kann, kommen diese hinzu. Andernfalls verwendet die KI den Text **aller** geprüften PDFs; reine Bildseiten liefern dann keine zusätzlichen Informationen. Der Textkontext ist auf 192 KiB begrenzt. Ist er zu groß, meldet die App dies vor dem Senden, statt PDFs oder Text still zu kürzen. Eine GitHub-Anmeldung kann über **Zuordnungen & Regeln > GitHub Copilot anmelden…** nötig sein. Das SDK verwaltet den Kontostatus im lokalen App-Datenordner unter `copilot`; die App liest keine Tokens aus und erlaubt keine Klartextspeicherung.
6. Copilot soll je PDF Feldvorschläge und je Layoutfamilie genau eine vollständige, wiederverwendbare Regel liefern, auf die alle passenden PDFs verweisen. Die App testet jede gelieferte Regel lokal gegen jedes PDF des Stapels und übernimmt je PDF die Regel mit den wenigsten nicht eindeutigen Pflichtangaben; der Hinweis zeigt, ob die Regel allein ohne KI alle Pflichtangaben findet. Werte werden nur anhand der Dokumentkennung und bei vorhandenen Positionen anhand eindeutiger Positionsnummern zugeordnet. Die Vorschau überschreibt keine bestätigten Werte. Beispiele für prüfbedürftige Standardwerte sind `DE`, `EUR` oder bei geeigneter Verkäufer-IBAN Zahlungsart `30`. Regeln für Betragszeilen können umgebrochene Beschreibungen zusammenführen, Anlagen über sichtbare Stoppmarken ausschließen und bei Pauschalen Menge `1`, Einheit `C62` und Einzelpreis gleich Positionsnetto vorschlagen. Steuerannahmen sind keine Bestätigung. Nicht belegte Geschäftsdaten werden nicht automatisch ergänzt.
7. **Weitere Aktionen > Alle Regeln merken** speichert geeignete Regeln für die Offline-Wiederverwendung. Passende Bestandsregeln dienen bei einer später ausdrücklich gestarteten KI-Zuordnung als Ausgangspunkt für Verbesserungen. Bei unverändertem Selektor kann die App eine neue Version vorschlagen, wenn der lokale Regeltest für die passenden PDFs im aktuellen Stapel zusätzliche eindeutige Felder liefert und bisherige eindeutige Ergebnisse unverändert lässt. Gespeichert wird erst nach Zustimmung. Das belegt keine Abdeckung unbekannter Layouts; Mehrdeutigkeiten und Standardwerte bleiben prüfbedürftig.
8. Alternativ unter **Datei > Mehrere Hybrid-PDFs freigeben…** jeden bereits freigabefähigen Beleg einzeln anhaken; andere Belege im Stapel müssen nicht fertig sein. Jeder freigegebene Beleg benötigt mindestens eine vollständig bestätigte Position; grüne Kopffelder allein reichen nicht. Falls nötig, **Weitere Aktionen > Position hinzufügen** wählen und deren Angaben mit dem PDF abgleichen. Die Liste zeigt Positionszahl und Anzahl automatisch aus gelernten Regeln übernommener Werte. Schematron-Warnungen werden mit Regelcode angezeigt. Ausgabe nur in einen lokalen, nicht synchronisierten Ordner. Wenn sich das Bild trotz gleichen Texts unterscheidet, jede Seite lokal vergleichen; ohne Abschluss des Vergleichs wird kein Hybrid veröffentlicht. Bei abweichendem Text wird kein Hybrid veröffentlicht. Bestehende Dateien und Originale werden nicht überschrieben.

### Bereiche direkt im PDF zuordnen

Ein manuell eingegebener Wert wird beim Bestätigen automatisch als lokale Layoutregel gespeichert, wenn er eindeutig im PDF gefunden und sicher zugeordnet werden kann. Ist er nicht eindeutig auffindbar oder anders formatiert, das Feld zuerst hier einer PDF-Fundstelle zuordnen. Reine Vorschläge, Standardwerte und Auslassungen werden dabei nicht automatisch gelernt.

Ein Feld aus der Liste auf eine Textzeile in der Vorschau ziehen; die Auswahl wird dabei übernommen. Alternativ das Feld auswählen, **Feld im PDF zuordnen** drücken und die Textzeile anklicken. Ein Rechteck um den Wert (ggf. samt Feldlabel) lässt sich ebenfalls mit gedrückter Maustaste aufziehen. Die Auswahl muss genau eine Textzeile enthalten. Bei Positionsfeldern eine Tabellenzelle wählen; eine erkennbare Tabelle mit stabilen Spaltenüberschriften ist Voraussetzung. Ein Drop rastet auf die erkannte Zeile bzw. Tabellenspalte ein.

Die Zuordnung erscheint zunächst als ungeprüfte Vorschau (Mapping v1). Erst beim Bestätigen speichert die App eine geeignete Regel dauerhaft, ohne weiteren Klick. Bei Positionsspalten müssen die Werte aller Positionen eindeutig bestätigt sein. Die Regel speichert PDF-Anker, Bereiche und Formate statt des einmaligen Rechnungswerts. Bei passenden PDFs liest sie den neuen Wert anhand des Labels, auch wenn dieser länger ist oder die Zeile leicht verschoben ist. Reine Positionsbereiche ohne Feldlabel bleiben bei der Wiederverwendung Vorschläge; Mehrdeutigkeiten bleiben prüfbedürftig. Der Hinweis im Belegeditor meldet, welche Felder als Regel gespeichert oder nur für den aktuellen Beleg bestätigt wurden. Alles läuft lokal; PDF-Originale werden weder verändert noch übertragen.

### Steuerkategorien

| Code | Bedeutung | Steuersatz | Beispiel |
| --- | --- | --- | --- |
| S | Standard rate | über 0 % | Reguläre oder ermäßigte Umsätze |
| Z | Zero rated | 0 % | Steuerpflichtige Umsätze zum Nullsatz, z. B. bestimmte Solaranlagen |
| E | Exempt from tax | 0 % | Steuerbefreite Umsätze, z. B. Kleinunternehmer oder Ärzte |
| AE | Reverse Charge | 0 % | Umkehr der Steuerschuldnerschaft, z. B. bestimmte Bauleistungen |
| K | Intra-community | 0 % | Steuerfreie innergemeinschaftliche Lieferung |

Der Pilot kann nur **S** und **Z** exportieren; **E**, **AE** und **K** werden nicht unterstützt. Ein Nullsatz allein bestimmt die Kategorie nicht.

### Mapping und Grenzen

Das JSON nutzt Seiten ab 1 und Rechtecke `[links, oben, rechts, unten]` normiert auf `0..1`. Ein Ausstellerliteral und stabile Anker identifizieren das Layout. Standardwerte bleiben Vorschläge: BT-3 (`380`), BT-5 (`EUR`), BT-40 und BT-55 (`DE`), BT-81 (`30`, nur bei eindeutig erkannter IBAN) und BT-152 (über 0 bis 100). Kopffelder lesen eine Region ggf. nach einem Literal; Tabellen prüfen die Spaltenüberschriften. Das optionale `amount_rows` benötigt Spalten für Beschreibung, Menge, Einzelpreis und Betrag sowie Stoppmarken innerhalb des Tabellenbereichs. `quantity_unit` (`HUR` oder `C62`) gilt dort nur für Positionen mit ausgewiesener Menge. Ein Kopffeld kann mit `page_end` einen Seitenbereich durchsuchen, etwa für Summen, die je nach Positionszahl auf Seite 1 oder 2 stehen. `select: "first"` nimmt die erste Zeile der Region mit Treffer (z. B. Postleitzahl/Ort im Adressblock), `select: "before-postcode"` die Zeile direkt vor der ersten Postleitzahlzeile (Straße, unabhängig von der Länge des Adressblocks). `omitted` enthält ausschließlich IDs optionaler, bewusst ausgelassener Kopffelder. Ältere Programmversionen unterstützen solche Erweiterungen möglicherweise nicht. Nur bekannte BT-Felder und Parser sind erlaubt. Keine Pfade, URLs oder ausführbaren Ausdrücke. Mapping-JSON kann auch außerhalb der App erstellt werden.

Der Pilot verarbeitet normale Rechnungen (380) mit zwei Währungsdezimalstellen, netto bepreisten Positionen, Steuerkategorie `S` oder `Z` und ggf. Überweisung. Keine OCR, Gutschriften, Storno-, Korrektur-, Teil-, Schluss-, Abschlags- oder Proformarechnungen, signierten oder verschlüsselten PDFs, Anlagenbelege, Nachlässe, Zuschläge, Vorauszahlungen, Rückbelastungen oder Versand. Sonderfälle nicht als einfache Rechnung bestätigen. Grenzen: 50 MiB, 100 Seiten pro PDF, 500 Positionen, 256 KiB pro Mapping. Klassische Kopf- und Tabellenlayouts werden vorgeschlagen, unklare oder mehrzeilige Positionen brauchen menschlichen Abgleich. Länder- und Einheitencodes werden nicht als Defaults gesetzt und müssen anhand des jeweiligen Belegs bestätigt werden.

## Prüfnachweis und Datenschutz

Die drei XML-Gates prüfen dieselben Bytes: Profil-XSD, Profil-Schematron samt CodeDB und CEN-CII-D16B-Schematron 1.3.17. Danach prüft veraPDF das **fertige** hybride PDF auf PDF/A-3b; die App vergleicht Seiten, Text und 144-DPI-Render und liest die bytegenaue `factur-x.xml` sowie ihre Verknüpfung zurück. Technische Prüfungen ersetzen weder fachlichen Abgleich noch rechtliche Freigabe.

Vor der Qt-Umstellung wurden unter Windows x64 ein synthetischer nativer App-Start und technische Exportproben mit den gepinnten Prüfsätzen durchgeführt. **Nicht abgenommen:** der vollständige Qt-Ablauf, macOS, der echte Beleg, Abgleich mit dem Original-FeRD-Infopaket/Profilanhang und vollständige native Netzwerkisolation. Die Profilregeln im Pilot sind über gepinnte Release-Spiegel bezogen und gegen ein zweites Paket abgeglichen. Der für **4. Januar 2027** vorgesehene Stand ZUGFeRD 2.6 / Factur-X 1.10 ist nicht unterstützt; vor operativem Einsatz die dann geltende Version und Anforderungen prüfen.

Das Regelgedächtnis, ungeprüfte Importe und Regelversionen liegen unter `%LOCALAPPDATA%\PDF-zu-E-Rechnung` bzw. `~/Library/Application Support/PDF-zu-E-Rechnung` in SQLite. Entwürfe bleiben im Arbeitsspeicher. GitHub-Kontodaten verwaltet das Copilot SDK im Unterordner `copilot`; die App übernimmt keine Tokens. Normprüfung und Exporte verwenden keine KI-Netzwerkverbindung. Keine Rechnungswerte in Logs; der Pilot kann unbekannte Betriebssystem-Synchronisierung nicht erkennen. Arbeits- und Ausgabeordner selbst auf lokale, ungespiegelte Ablage prüfen. Drittanbieterhinweise: [THIRD-PARTY.md](THIRD-PARTY.md).

Lokale Regressionen, einschließlich Norm- und UI-Tests (bei vorhandenen Werkzeugen):

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q
```
