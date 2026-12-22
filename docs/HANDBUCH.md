# Handbuch

[English user guide](USER-GUIDE.md) · [Zurück zur Startseite](../README.md)

## Installation

Laden Sie das passende Paket von den [GitHub Releases](https://github.com/harrybin/pdf-zu-e-rechnung/releases) herunter:

- **Windows:** Setup ausführen; die Installation erfolgt im Benutzerprofil ohne Administratorrechte. Starten Sie „PDF zu E-Rechnung“ anschließend über das Startmenü.
- **macOS mit Apple Silicon:** DMG öffnen und die App nach „Programme“ ziehen. macOS ist noch nicht fachlich abgenommen.

Die Pakete sind nicht mit einem Herausgeberzertifikat signiert und nicht von Apple notarisiert. SmartScreen oder Gatekeeper können den Start blockieren; prüfen Sie deshalb die Herkunft des Downloads.

Für den **Hybrid-PDF-Export** müssen zusätzlich Java, Ghostscript 10.08.1 und ein passendes lokales sRGB-ICC-Profil bereitstehen. Die Prüfung erwartet die im [Ressourcenmanifest](../src/e_rechnung/resources.json) vorgegebenen SHA-256-Werte. Fehlende oder fehlerhafte Komponenten verhindern den Export. Die Pfade und die Einrichtung aus dem Quellcode beschreibt die [technische Dokumentation](TECHNICAL.md#hybrid-pdf-tools).

Die Installer enthalten die geprüfte veraPDF-CLI. Wird sie als fehlend gemeldet, prüfen Sie gegebenenfalls konfigurierte Ressourcenpfade und installieren Sie die App erneut. Beim Start aus dem Quellcode müssen die Validierungsressourcen vorab wie in der technischen Dokumentation eingerichtet werden.

## Eine Rechnung umwandeln

![Ablauf: PDF importieren, Regeln anwenden, Werte prüfen und speichern](workflow.svg)

1. **Einlesen:** Ziehen Sie Text-PDFs in den Belegstapel oder auf die PDF-Vorschau. Alternativ wählen Sie **PDFs auswählen…**. Ein neuer Stapel ersetzt den bisherigen; bis zu 50 PDFs sind möglich. Nach dem Einlesen sind alle Belege markiert, der erste Beleg ist aktiv. Mit **Alle auswählen** markieren Sie wieder den ganzen Stapel.
2. **Prüfen:** Wählen Sie den Beleg links. In der Mitte stehen erkannte Rechnungsfelder, rechts das Original. Passende gespeicherte Regeln werden automatisch angewendet, ihre Werte bleiben aber Vorschläge.
3. **Speichern vorbereiten:** Klicken Sie auf **E-Rechnung speichern…**. Vergleichen Sie Beleg und erkannte Werte in der Vorschau. Ergänzen oder korrigieren Sie fehlende und mehrdeutige Pflichtfelder vorher in der Feldliste. Kontrollieren Sie insbesondere Verkäufer, Käufer, Datum, Positionen, Steuer und Summen.
4. **Bestätigen und speichern:** Bestätigen Sie nach dem Abgleich die angezeigten Vorschläge und wählen Sie einen lokalen, nicht synchronisierten Ausgabeordner. Bei gleichem Dateinamen können Sie eine unveränderte, von dieser Version registrierte PDF-Ausgabe nach Rückfrage ersetzen, einen anderen Namen mit derselben Endung wählen oder abbrechen. Ältere, nicht registrierte Dateien und geladene Originale bleiben geschützt; separat ausgegebene CII-XML wird nicht überschrieben. Die Anwendung gibt ein Hybrid-PDF nur nach bestandenen Prüfungen aus.

Standardannahmen und nicht im PDF belegte Positionsnummern sind gekennzeichnet und müssen fachlich geprüft werden. Fehlt eine Positionsmenge, wird 1 als ungeprüfte Standardannahme vorgeschlagen; vorhandene oder mehrdeutige Werte bleiben erhalten. Prüfergebnisse sind keine rechtliche Freigabe.

**Mehrere PDFs gemeinsam speichern:** Markieren Sie links mehrere Belege mit Strg (auf macOS Cmd) oder Umschalt. Wählen Sie **E-Rechnung speichern…** und einmal den Ausgabeordner. Ohne Einzeldialoge prüft und speichert die App bis zu zwei PDFs parallel, sofern ihre Ausgabenamen verschieden sind. Sie speichert nur ausgewählte, freigabefähige Belege, die alle vorgeschriebenen Prüfungen bestehen. Sie bestätigt keine Vorschläge und überschreibt keine Dateien. Nicht blockierende XML-Hinweise werden gesammelt angezeigt. Belege mit offenen Angaben, Prüfungsfehlern, ungelösten Text- oder Bildabweichungen, notwendiger Sichtfreigabe oder Namenskonflikten werden nicht gespeichert und stehen mit Grund im Abschlussbericht.

Beim Einlesen zeigt ein animierter Balken links, dass die App arbeitet, auch wenn das erste PDF länger dauert. Der Hinweis darüber nennt die aktuelle Dateinummer und die Gesamtzahl. Beim Export zeigt der Balken den Dateifortschritt. **Abbrechen** stoppt an der nächsten sicheren Stelle; bereits erstellte Dateien bleiben erhalten.

![Ladeanzeige für einen Stapel synthetischer PDFs](screenshot-import-progress.png)

![Fortschritt beim Export synthetischer Belege](screenshot-export-progress.png)

Beim Export toleriert der Bildvergleich begrenzte Farbabweichungen und kleine Verschiebungen an gerenderten Kanten. Dadurch können auch kleine tatsächliche Änderungen unbemerkt bleiben. Bei größeren Bildabweichungen oder abweichendem extrahiertem Text zeigt der Einzelexport den seitenweisen visuellen Vergleich. Prüfen Sie jede Seite und geben Sie nur frei, wenn der sichtbare Inhalt stimmt. Bei Textabweichungen können Sie optional einzelne Seiten für genau dieses PDF künftig vom Textvergleich ausnehmen; der Bildvergleich läuft auf allen Seiten weiter. Standardmäßig wird keine Seite ausgelassen. Die gespeicherten Ausnahmen lassen sich über das Kontextmenü des PDFs zurücksetzen. Der abschließende Klick auf **Alle Seiten freigeben** bestätigt zugleich die aktuell angezeigte Seite; bei einem einseitigen PDF genügt dieser Klick.

![Seitenweiser visueller Vergleich mit optionaler Textausnahme für eine synthetische Anlage](screenshot-fidelity-review.png)

## Felder bearbeiten und zuordnen

Die Feldliste ist standardmäßig nach Status sortiert: rot markierte Felder stehen oben. Ein Klick auf eine Spaltenüberschrift ändert die Sortierung. Markieren Sie ein Feld, ändern Sie bei Bedarf den Wert und wählen Sie **Bestätigen**. Bei **mehrdeutig** können Sie einen Vorschlag direkt in der Wertspalte auswählen; die Auswahl bestätigt ihn sofort. Dasselbe gilt, wenn Sie oben einen der Vorschläge wählen und **Bestätigen** klicken. In beiden Fällen merkt sich die App lokal, dass die Regeln für den gewählten Wert für dieses Feld Vorrang vor den Regeln und PDF-Fundstellen mit anderen Werten haben. Liefert eine Regel selbst mehrere Werte, lernt die App die gewählte Fundstelle als eigene Regel, sofern das eindeutig möglich ist. Wird ein eingegebener oder im PDF zugeordneter Wert als Regel gespeichert und wäre das Feld beim erneuten Laden sonst mehrdeutig, erhält diese neue Regel ebenfalls Vorrang. Beim erneuten Laden desselben oder eines gleich aufgebauten PDFs ist das Feld dann eindeutig; Werte aus gelernten Regeln mit Ankertext gelten als bestätigt. Mehrere Felder lassen sich mit Strg oder Umschalt markieren und gemeinsam bestätigen. Für Zahlen einen Dezimalpunkt und für Daten `JJJJ-MM-TT` verwenden.

**Alle eindeutigen Vorschläge bestätigen** übernimmt offene eindeutige Vorschläge direkt, auch Regel-Standardwerte. Sind links mehrere PDFs markiert, prüft und bestätigt die App die Vorschläge für jeden markierten Beleg nach denselben Regeln wie bei einem einzelnen PDF. Nicht markierte Belege bleiben unverändert, mehrdeutige und fehlende Werte bleiben offen.

Identische Vorschläge von mehreren Fundstellen erscheinen als ein zu prüfender Wert und können gemeinsam bestätigt werden. Ist die Herkunft nicht eindeutig, wird keine einzelne PDF-Fundstelle angegeben. Bei abgeschnittener Kandidatenliste bleibt der Konflikt vorsichtshalber offen.

Zum Zuordnen ziehen Sie ein Feld auf den passenden Text im PDF. Alternativ **Feld im PDF zuordnen** wählen und die passende Textzeile anklicken oder mit der Maus markieren. Bei Positionen eine Zelle einer erkennbaren Tabelle mit stabilen Spaltenüberschriften wählen. Die gruppierten Pfeile und die Seitenzahl steuern den Seitenwechsel; **− / Prozent / +** und **Einpassen** steuern den Zoom. Die Auflösung berücksichtigt die Bildschirmdichte und bleibt durch eine Speichergrenze begrenzt. **Legende** blendet die standardmäßig verborgene Erklärung der Markierungen rechts über der Vorschau ein oder wieder aus.

Ein eindeutig im PDF zuordenbarer, manuell bestätigter Wert kann automatisch als lokale Layoutregel gespeichert werden. Bei Positionsspalten müssen die Werte aller Positionen eindeutig bestätigt sein. Nicht eindeutig belegte Werte, reine Vorschläge und Standardannahmen werden nicht automatisch als solche Regeln gelernt.

## Regeln wiederverwenden

Unter **Weitere Aktionen** können bestätigte Zuordnungen mit **Alle Regeln merken** oder **Ausgewählte Regeln merken** direkt gespeichert werden; eine kurze Meldung bestätigt das Speichern. Rechnungswerte und Entwürfe werden dabei nicht gespeichert; gespeicherte Standardwerte bleiben Vorschläge. **Zuordnungen & Regeln** bietet weitere Regelverwaltung und Import/Export. Importierte Regeln bleiben ungeprüft; prüfen Sie deren Vorschläge anhand des Originalbelegs. Regeln und ihre Versionen liegen lokal im Benutzerprofil.

Beim Export lassen sich bestehende gültige JSON-Zuordnungen und ZIP-Regelarchive nach Rückfrage ersetzen. Andere Dateien werden nicht überschrieben.

Unter **Zuordnungen & Regeln > Layoutregeln und Versionen verwalten…** löscht **Alle Regeln löschen** nach Rückfrage die Regeln aller Aussteller, deren Versionen und Prioritäten sowie ungeprüfte Importe. PDFs bleiben unverändert. **Regeln als ZIP exportieren…** sichert bei Bedarf vorher die Zuordnungen, aber nicht deren Versionsverlauf oder Prioritäten. Ein anschließender Import ersetzt keine verbliebenen Regeln und ist zunächst ungeprüft.

![Regelverwaltung mit dem Button „Alle Regeln löschen“ und synthetischen Regeln](screenshot-rule-manager.png)

Wenn mehrere Regeln für ein Feld unterschiedliche Vorschläge liefern, wählen Sie das Feld und **Regel für dieses Feld bevorzugen…**. Der Dialog zeigt die beteiligten Regeln und ihre Vorschläge. Die Priorität gilt nur für dieses Feld gegenüber den angezeigten Regeln und wird lokal gespeichert; sie wird nicht mit Regeln exportiert. Wird eine Regel automatisch verbessert oder eine ältere Version wiederhergestellt, bleiben ihre Prioritäten erhalten; beim Löschen einer Regel werden sie entfernt. Mehrere Regeln, die denselben Wert liefern, gelten nicht als Konflikt. Bei Positionen setzt sich die Tabelle durch, deren Regeln Sie bei widersprechenden Tabellen gewählt haben. Neue, bisher nicht verglichene Regeln mit anderem Wert bleiben als Konflikt sichtbar. Der bevorzugte Wert ist im aktuellen Durchgang zu prüfen und zu bestätigen. Unter **Weitere Aktionen** oder im Kontextmenü lässt sich die Regelpriorität für das ausgewählte Feld zurücksetzen; bereits bestätigte Werte bleiben dabei erhalten.

![Regelauswahl bei einem synthetischen Konflikt](screenshot-rule-priority.png)

## Mehrere Belege und Positionen

Mit **Datei > Mehrere Hybrid-PDFs freigeben…** können Sie bereits freigabefähige Belege einzeln auswählen. Jeder ausgewählte Beleg benötigt mindestens eine vollständig bestätigte Position. Fehlende Positionen können über **Weitere Aktionen > Position hinzufügen** ergänzt werden. Prüfen Sie jede Position und die Summen anhand des Originals.

## Optionale KI-Zuordnung

Die KI-Zuordnung ist eine gesonderte Aktion und nicht für den normalen lokalen Ablauf nötig. Nach ausdrücklicher Zustimmung erhält GitHub Copilot den extrahierten Text **aller geprüften PDFs im geladenen Stapel**, Layout- und Feldinformationen und, soweit vom Modell unterstützt, Seitenbilder. Eine Anmeldung kann unter **Zuordnungen & Regeln > GitHub Copilot anmelden…** nötig sein. Stimmen Sie nur zu, wenn diese Übertragung zulässig ist. KI-Vorschläge und Standardannahmen müssen wie andere Vorschläge geprüft und bestätigt werden.

Die PDFs werden nacheinander in Teilstapeln von höchstens fünf verarbeitet. Pro Teilstapel sind höchstens 192 KiB Textkontext und zehn Minuten für die Copilot-Anfrage vorgesehen. Schlägt ein Teilstapel fehl oder wird abgebrochen, werden keine Ergebnisse des Vorgangs übernommen; wählen Sie gegebenenfalls weniger PDFs gleichzeitig. Der Fortschrittsdialog zeigt Teilstapel, Vorbereitung, gegebenenfalls Bildaufbereitung, Copilot-Verarbeitung, Ergebnisprüfung und verstrichene Zeit – keine Rechnungsinhalte. Vollständige oder eindeutige Vorschläge sind nicht garantiert.

![Fortschritt einer synthetischen KI-Zuordnung](screenshot-copilot-progress.png)

Meldet das Copilot SDK bereits ein angemeldetes Konto, wählen Sie **Bestehende Anmeldung verwenden** oder **Erneut anmelden** für ein anderes Konto. Der angezeigte Status allein garantiert keinen erfolgreichen Modellzugriff. Für eine neue Anmeldung den Gerätecode ausschließlich auf GitHub bestätigen; eine unverschlüsselte Speicherung wird nicht automatisch erlaubt.

![Synthetische Auswahl einer bestehenden Copilot-Anmeldung](screenshot-copilot-account.png)

## Was unterstützt wird

Der Pilot verarbeitet normale Rechnungen als Text-PDF mit netto bepreisten Positionen, zwei Währungsdezimalstellen und den Steuerkategorien **S** oder **Z**. Ein Nullsteuersatz allein bestimmt die Steuerkategorie nicht. Nicht unterstützt werden insbesondere OCR/Scans, Gutschriften, Storno- und Abschlagsrechnungen, signierte oder verschlüsselte PDFs, Anlagenbelege, Nachlässe, Zuschläge und Vorauszahlungen. Sonderfälle nicht als einfache Rechnung bestätigen.

Grenzen: 50 MiB und 100 Seiten pro PDF, bis zu 500 Positionen und 50 PDFs pro Stapel. Mehrzeilige oder unklare Positionen müssen besonders sorgfältig abgeglichen werden. Die Testbaseline ist ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931; ZUGFeRD 2.6 / Factur-X 1.10 wird nicht unterstützt. Eine separat über die Programmschnittstelle ausgegebene CII-XML ist **keine XRechnung**.

## Hilfe bei Problemen

- **Kein Text erkannt:** Prüfen Sie, ob es sich um eine Text-PDF statt eines Scans handelt. OCR wird nicht angeboten.
- **Speichern blockiert:** Ergänzen und bestätigen Sie fehlende Pflichtfelder und mindestens eine vollständige Position. Prüfen Sie die in der Anwendung genannten Fehler und Warnungen.
- **Bestätigter Wert bleibt rot:** Wählen Sie **korrigieren**, um den Wert zu bearbeiten. Bei `BT-106` muss die Summe der Positionsnettos ohne Umsatzsteuer zum PDF passen. Prüfen Sie auch die Positionen und verwenden Sie nicht den Bruttobetrag. Erneutes Bestätigen allein behebt keinen Summenfehler.
- **Hybrid-PDF wird nicht erzeugt:** Stellen Sie Java, Ghostscript und ICC-Profil wie in der [technischen Anleitung](TECHNICAL.md#hybrid-pdf-tools) beschrieben bereit. Auch XML-, PDF/A-, Anlagen- und Übereinstimmungsprüfungen müssen bestehen. Bei Bildabweichungen außerhalb der Toleranz oder Textabweichungen braucht es beim Einzelexport eine ausdrückliche seitenweise Sichtprüfung. Ein Textvergleich darf nur auf ausgewählten Seiten dieses PDFs künftig ausgelassen werden; Bildvergleich und die übrigen Prüfungen bleiben aktiv.
- **Keine Ausgabe im Cloud-Ordner:** Wählen Sie einen lokalen, nicht synchronisierten Ordner. Die App kann nicht jede Betriebssystem-Synchronisierung erkennen; prüfen Sie den Speicherort selbst.

## Datenschutz

Belegverarbeitung, Regeln und Export laufen lokal. Nur die ausdrücklich gestartete KI-Zuordnung überträgt Daten nach Zustimmung. Entwürfe bleiben im Arbeitsspeicher; Regeln und Einstellungen liegen im Benutzerprofil. Wählen Sie Arbeits- und Ausgabeordner bewusst lokal und ungespiegelt. Hinweise zu Drittanbieterkomponenten stehen in [THIRD-PARTY.md](../THIRD-PARTY.md).
