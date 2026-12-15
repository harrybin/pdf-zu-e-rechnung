# PDF zu E-Rechnung

Lokaler Desktop-Pilot für gewöhnliche Text-PDF-Rechnungen. Er liest bis zu **50 PDFs**, zeigt Vorschläge mit Fundstellen, fragt fehlende oder mehrdeutige Daten ab und kann bestätigte Layoutregeln wiederverwenden. Belegverarbeitung und Export bleiben lokal; KI-Aufrufe und die Übertragung von Regelmetadaten sind optional und werden einzeln bestätigt. Der Hybridexport hat die Testbaseline **ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931**. Die separate CII-XML-Ausgabe ist keine XRechnung und kein Hybrid-PDF.

## Windows: einrichten und starten

Voraussetzungen: Python **3.13** mit Tkinter (z. B. python.org) und [uv](https://docs.astral.sh/uv/). Aus dem Projektordner zunächst die öffentlichen Abhängigkeiten und Prüfregeln bereitstellen:

```powershell
uv sync --locked --python 3.13
& '.\.venv\Scripts\python.exe' '.\scripts\install_validation.py'
```

Der erste ausdrücklich gewählte Copilot-Aufruf lädt die zur SDK-Version passende Laufzeit automatisch herunter und prüft ihre SHA-256-Prüfsumme. Dafür ist eine Internetverbindung erforderlich; die anderen App-Funktionen brauchen sie nicht.

```powershell
& '.\.venv\Scripts\python.exe' -m e_rechnung.desktop
```

Für **Hybrid-PDF** zusätzlich Java, die [veraPDF-CLI 1.30.4](https://software.verapdf.org/releases/1.30/) und für gewöhnliche PDFs einen getrennt installierten [Ghostscript 10.08.1](https://github.com/ArtifexSoftware/ghostpdl-downloads/releases/tag/gs10081) samt lokalem sRGB-ICC-Profil bereitstellen. Die Werkzeuge werden nicht mitgeliefert; `.runtime` ist ein lokaler Entwicklungsordner und wird nicht veröffentlicht. Bei eigener Installation die absoluten lokalen Pfade über `ERECHNUNG_VERAPDF_JAR`, `ERECHNUNG_GHOSTSCRIPT` und `ERECHNUNG_ICC` setzen; `ERECHNUNG_JAVA` ist optional, wenn Java im `PATH` steht. Die veraPDF-JAR sowie die Ghostscript-Dateien und das ICC-Profil müssen dem SHA-256 im [Ressourcenmanifest](src/e_rechnung/resources.json) entsprechen; per Variable gesetzte eigene Werkzeuge verantwortet der Anwender. `.runtime` wird im Startordner oder im Projektordner gesucht, alternativ `ERECHNUNG_RESOURCES` setzen. Bei fehlendem oder fehlerhaftem Werkzeug wird kein Hybrid-PDF ausgegeben. XML ist ein eigener, ausdrücklich gewählter Export.

### macOS (Apple Silicon, noch nicht abgenommen)

Python 3.13 mit Tk, `uv` und für Hybrid zusätzlich lokales Java, veraPDF und einen separat installierten nativen Ghostscript-Pfad samt ICC verwenden. Aus dem Projektordner:

```bash
uv sync --locked --python 3.13
.venv/bin/python scripts/install_validation.py
.venv/bin/python -m e_rechnung.desktop
```

Die optionalen `ERECHNUNG_*`-Variablen gelten auch auf macOS. Die Lockdatei enthält ARM64-Wheels; das ist kein macOS-Funktionsnachweis.

## Belege verarbeiten

1. **PDFs wählen** oder ein bis 50 PDFs auf den **Belegstapel** ziehen. Wie bei der Dateiauswahl ersetzt ein neuer Stapel den bisherigen. Die Liste zeigt Status und Fehler je Dokument. Rechts erscheint eine lokale, seitliche **PDF-Vorschau** mit Seitennavigation. Blau markiert Fundstellen mit Mapping-Regel, Orange gestrichelt erkannte Fundstellen ohne Regel und Rot noch nicht zugeordneten Text. Das ausgewählte Feld wird dicker umrandet; ein Doppelklick auf eine Markierung wählt das Feld. **Weitere Aktionen > PDF-Text** öffnet zusätzlich die lokal extrahierten Fundstellen.
2. In Kopf und Positionen die Angaben bestätigen oder korrigieren. Zahlen manuell mit Dezimalpunkt, Daten mit `JJJJ-MM-TT` eingeben. Mehrdeutiges bleibt offen; ein optionaler Vorschlag kann ausdrücklich ausgelassen werden. Kontrolliere Positionenzahl, Zuordnung und Summen gegen das PDF.
3. Optional unter **Weitere Aktionen** ein [Mapping v1](src/e_rechnung/mapping-v1.schema.json) importieren (siehe [synthetisches Beispiel](examples/synthetic.mapping.json)). Ein Import ist nur Vorschau für den ausgewählten Beleg. **Zuordnung merken** speichert separat bestätigte Layoutregeln; **Regeln verwalten** zeigt, vergleicht, versioniert, ersetzt oder entfernt sie. Die Aufbewahrung ist je Regel auf 3 bis 20 Versionen einstellbar (Standard: 10); Wiederherstellen erzeugt eine neue Version.
4. Für **Mappings per KI erstellen…** zuerst den Aussteller und mindestens ein eindeutig gefundenes Feld bestätigen. Anschließend bei **GitHub Copilot** anmelden, die Modellliste laden und **Regelvorschau und KI-Anfrage…** wählen. Copilot prüft und verbessert die vorhandenen Regeln; ohne Rechnungstext kann ein vollständiges Mapping nicht garantiert werden. Für Copilot sind weder eine eigene OAuth-App noch Client-ID, Client-Secret oder manueller Runtime-Download nötig. Die App startet den SDK-Login und lädt dessen zur Version passende Laufzeit beim ersten Copilot-Aufruf automatisch herunter. Das SDK verwaltet den GitHub-Kontostatus unter `%LOCALAPPDATA%\PDF-zu-E-Rechnung\copilot` bzw. `~/Library/Application Support/PDF-zu-E-Rechnung/copilot`; die App liest keine Tokens aus. Erfordert das SDK ausdrücklich eine Klartext-Speicherzustimmung, bricht die App fail-closed ab.
5. Vor jeder KI-Anfrage zeigt die App die genaue Regelspezifikation und die passenden lokalen Mapping-Regeln; erst **Regeln an … senden** überträgt diesen Kontext an den gewählten Anbieter. PDFs, extrahierter PDF-Text und Rechnungsentwürfe werden nicht übertragen. GitHub Copilot läuft im toolfreien SDK-Modus. Anbieterbedingungen und deren Datenverarbeitung gelten für den gesendeten Aussteller-/Layoutkontext.
6. Den KI-Diff vor einer Übernahme vollständig prüfen. **Für dieses PDF als Vorschau übernehmen** bestätigt keine Rechnungswerte. Anschließend alle Mapping-Werte fachlich prüfen und bestätigen; erst **Weitere Aktionen > Zuordnung merken** speichert die geprüfte Regel zur späteren Nutzung ohne KI. Mehrdeutige oder fehlende Werte werden nie automatisch bestätigt. Punkte an lokalen Vorschlägen beschreiben Fundstellen und Format, keine statistische Wahrscheinlichkeit.
7. **Hybrid-PDF freigeben** oder **CII-XML freigeben** wählen und jeden freizugebenden Beleg einzeln anhaken; die Liste zeigt Positionszahl und Anzahl automatisch aus gelernten Regeln übernommener Werte. Schematron-Warnungen werden mit Regelcode angezeigt. Ausgabe nur in einen lokalen, nicht synchronisierten Ordner. Wenn sich das Bild trotz gleichen Texts unterscheidet, jede Seite lokal vergleichen; ohne Abschluss des Vergleichs wird kein Hybrid veröffentlicht. Bestehende Dateien und Originale werden nicht überschrieben.

### Bereiche direkt im PDF zuordnen

Zuerst den Verkäufernamen **BT-27** bestätigen. Dann ein Feld aus der Liste auf eine Textzeile in der Vorschau ziehen oder das Feld auswählen und mit gedrückter Maustaste ein Rechteck um den Wert (ggf. samt Feldlabel) aufziehen. Die Auswahl muss genau eine Textzeile enthalten. Bei Positionsfeldern auf eine Tabellenzelle ziehen; eine erkennbare Tabelle mit stabilen Spaltenüberschriften ist Voraussetzung. Ein Drop rastet auf die erkannte Zeile bzw. Tabellenspalte ein.

Nach Rückfrage entsteht sofort eine Mapping-v1-Regel als lokale Vorschau für diesen Beleg. Andere Kopfangaben bleiben erhalten; das zugeordnete Kopffeld bzw. bei einer Tabellenänderung alle Positionen müssen erneut geprüft und bestätigt werden. Mehrdeutige Datums- und Zahlenformate bleiben offen. Anschließend speichert **Weitere Aktionen > Zuordnung merken** die bestätigte Regel dauerhaft im lokalen Regelgedächtnis. Ohne eindeutigen Aussteller und Layoutanker wird keine Regel erzeugt. Die Vorschau arbeitet offline und nur lesend; PDF-Originale werden weder verändert noch übertragen.

### Mapping und Grenzen

Das JSON nutzt Seiten ab 1 und Rechtecke `[links, oben, rechts, unten]` normiert auf `0..1`. Ein Ausstellerliteral und stabile Anker identifizieren das Layout. Kopffelder lesen eine Region ggf. nach einem Literal; Tabellen prüfen Literalüberschriften in den Spalten vor der Auswertung. Nur bekannte BT-Felder und Parser sind erlaubt. Keine Pfade, URLs, regulären Ausdrücke, Ausdrücke oder vorgegebenen Zielwerte. Mapping-JSON kann zusätzlich außerhalb der App erstellt werden. Ein KI-Regelkontext kann den bestätigten Ausstellernamen und Layoutanker enthalten; nur senden, wenn diese Metadaten geteilt werden dürfen.

Der Pilot verarbeitet normale Rechnungen (380) mit zwei Währungsdezimalstellen, netto bepreisten Positionen, Steuerkategorie `S` oder `Z` und ggf. Überweisung. Keine OCR, Gutschriften, Storno-, Korrektur-, Teil-, Schluss-, Abschlags- oder Proformarechnungen, signierten oder verschlüsselten PDFs, Anlagenbelege, Nachlässe, Zuschläge, Vorauszahlungen, Rückbelastungen oder Versand. Sonderfälle nicht als einfache Rechnung bestätigen. Grenzen: 50 MiB, 100 Seiten pro PDF, 500 Positionen, 256 KiB pro Mapping. Klassische Kopf- und Tabellenlayouts werden vorgeschlagen, unklare oder mehrzeilige Positionen brauchen menschlichen Abgleich. Länder- und Einheitencodes werden nicht als Defaults gesetzt und müssen anhand des jeweiligen Belegs bestätigt werden.

## Prüfnachweis und Datenschutz

Die drei XML-Gates prüfen dieselben Bytes: Profil-XSD, Profil-Schematron samt CodeDB und CEN-CII-D16B-Schematron 1.3.17. Danach prüft veraPDF das **fertige** hybride PDF auf PDF/A-3b; die App vergleicht Seiten, Text und 144-DPI-Render und liest die bytegenaue `factur-x.xml` sowie ihre Verknüpfung zurück. Technische Prüfungen ersetzen weder fachlichen Abgleich noch rechtliche Freigabe.

Windows x64: synthetischer nativer App-Start und technische Exportproben mit den gepinnten Prüfsätzen. **Nicht abgenommen:** macOS, der echte Beleg, Abgleich mit dem Original-FeRD-Infopaket/Profilanhang und vollständige native Netzwerkisolation. Die Profilregeln im Pilot sind über gepinnte Release-Spiegel bezogen und gegen ein zweites Paket abgeglichen. Der für **4. Januar 2027** vorgesehene Stand ZUGFeRD 2.6 / Factur-X 1.10 ist nicht unterstützt; vor operativem Einsatz die dann geltende Version und Anforderungen prüfen.

Das Regelgedächtnis und seine Versionen liegen unter `%LOCALAPPDATA%\PDF-zu-E-Rechnung` bzw. `~/Library/Application Support/PDF-zu-E-Rechnung` in SQLite. Entwürfe bleiben im Arbeitsspeicher. GitHub-Kontodaten verwaltet das Copilot SDK im Unterordner `copilot`; die App übernimmt keine Tokens. Normprüfung und Exporte verwenden keine KI-Netzwerkverbindung. Keine Rechnungswerte in Logs; der Pilot kann unbekannte Betriebssystem-Synchronisierung nicht erkennen. Arbeits- und Ausgabeordner selbst auf lokale, ungespiegelte Ablage prüfen. Drittanbieterhinweise: [THIRD-PARTY.md](THIRD-PARTY.md).

Lokale Regressionen, einschließlich Normtests und Tk-Start (bei vorhandenen Werkzeugen):

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q
```
