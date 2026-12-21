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

1. **Einlesen:** Ziehen Sie eine Text-PDF in den Belegstapel oder auf die PDF-Vorschau. Alternativ wählen Sie **PDFs auswählen…**. Ein neuer Stapel ersetzt den bisherigen; bis zu 50 PDFs sind möglich.
2. **Prüfen:** Wählen Sie den Beleg links. In der Mitte stehen erkannte Rechnungsfelder, rechts das Original. Passende gespeicherte Regeln werden automatisch angewendet, ihre Werte bleiben aber Vorschläge.
3. **Speichern vorbereiten:** Klicken Sie auf **E-Rechnung speichern…**. Vergleichen Sie Beleg und erkannte Werte in der Vorschau. Ergänzen oder korrigieren Sie fehlende und mehrdeutige Pflichtfelder vorher in der Feldliste. Kontrollieren Sie insbesondere Verkäufer, Käufer, Datum, Positionen, Steuer und Summen.
4. **Bestätigen und speichern:** Bestätigen Sie nach dem Abgleich die angezeigten Vorschläge und wählen Sie einen lokalen, nicht synchronisierten Ausgabeordner. Die Anwendung gibt ein Hybrid-PDF nur nach bestandenen Prüfungen aus. Das Original und bereits bestehende Dateien werden nicht überschrieben.

Standardannahmen und nicht im PDF belegte Positionsnummern sind gekennzeichnet und müssen fachlich geprüft werden. Prüfergebnisse sind keine rechtliche Freigabe.

## Felder bearbeiten und zuordnen

Die Feldliste ist standardmäßig nach Status sortiert: rot markierte Felder stehen oben. Ein Klick auf eine Spaltenüberschrift ändert die Sortierung. Markieren Sie ein Feld, ändern Sie bei Bedarf den Wert und wählen Sie **Bestätigen**. Bei **mehrdeutig** wählen Sie erst einen Vorschlag im Eingabefeld aus oder geben einen Wert ein; die Tabelle zeigt keinen der Vorschläge als ausgewählt. Mehrere Felder lassen sich mit Strg oder Umschalt markieren und gemeinsam bestätigen. Für Zahlen einen Dezimalpunkt und für Daten `JJJJ-MM-TT` verwenden. **Alle eindeutigen Vorschläge bestätigen…** bestätigt eindeutige Vorschläge direkt; mehrdeutige Angaben bleiben offen.

Zum Zuordnen ziehen Sie ein Feld auf den passenden Text im PDF. Alternativ **Feld im PDF zuordnen** wählen und die passende Textzeile anklicken oder mit der Maus markieren. Bei Positionen eine Zelle einer erkennbaren Tabelle mit stabilen Spaltenüberschriften wählen. Die gruppierten Pfeile und die Seitenzahl steuern den Seitenwechsel; **− / Prozent / +** und **Einpassen** steuern den Zoom. **Legende** blendet die standardmäßig verborgene Erklärung der Markierungen rechts über der Vorschau ein oder wieder aus.

Ein eindeutig im PDF zuordenbarer, manuell bestätigter Wert kann automatisch als lokale Layoutregel gespeichert werden. Bei Positionsspalten müssen die Werte aller Positionen eindeutig bestätigt sein. Nicht eindeutig belegte Werte, reine Vorschläge und Standardannahmen werden nicht automatisch als solche Regeln gelernt.

## Regeln wiederverwenden

Unter **Weitere Aktionen** können bestätigte Zuordnungen mit **Alle Regeln merken** oder **Ausgewählte Regeln merken** direkt gespeichert werden; eine kurze Meldung bestätigt das Speichern. Rechnungswerte und Entwürfe werden dabei nicht gespeichert; gespeicherte Standardwerte bleiben Vorschläge. **Zuordnungen & Regeln** bietet weitere Regelverwaltung und Import/Export. Importierte Regeln bleiben ungeprüft; prüfen Sie deren Vorschläge anhand des Originalbelegs. Regeln und ihre Versionen liegen lokal im Benutzerprofil.

## Mehrere Belege und Positionen

Mit **Datei > Mehrere Hybrid-PDFs freigeben…** können Sie bereits freigabefähige Belege einzeln auswählen. Jeder ausgewählte Beleg benötigt mindestens eine vollständig bestätigte Position. Fehlende Positionen können über **Weitere Aktionen > Position hinzufügen** ergänzt werden. Prüfen Sie jede Position und die Summen anhand des Originals.

## Optionale KI-Zuordnung

Die KI-Zuordnung ist eine gesonderte Aktion und nicht für den normalen lokalen Ablauf nötig. Nach ausdrücklicher Zustimmung erhält GitHub Copilot den extrahierten Text **aller geprüften PDFs im geladenen Stapel**, Layout- und Feldinformationen und, soweit vom Modell unterstützt, Seitenbilder. Eine Anmeldung kann unter **Zuordnungen & Regeln > GitHub Copilot anmelden…** nötig sein. Stimmen Sie nur zu, wenn diese Übertragung zulässig ist. KI-Vorschläge und Standardannahmen müssen wie andere Vorschläge geprüft und bestätigt werden.

## Was unterstützt wird

Der Pilot verarbeitet normale Rechnungen als Text-PDF mit netto bepreisten Positionen, zwei Währungsdezimalstellen und den Steuerkategorien **S** oder **Z**. Ein Nullsteuersatz allein bestimmt die Steuerkategorie nicht. Nicht unterstützt werden insbesondere OCR/Scans, Gutschriften, Storno- und Abschlagsrechnungen, signierte oder verschlüsselte PDFs, Anlagenbelege, Nachlässe, Zuschläge und Vorauszahlungen. Sonderfälle nicht als einfache Rechnung bestätigen.

Grenzen: 50 MiB und 100 Seiten pro PDF, bis zu 500 Positionen und 50 PDFs pro Stapel. Mehrzeilige oder unklare Positionen müssen besonders sorgfältig abgeglichen werden. Die Testbaseline ist ZUGFeRD 2.5.2 / Factur-X 1.09.2 EN 16931; ZUGFeRD 2.6 / Factur-X 1.10 wird nicht unterstützt. Eine separat über die Programmschnittstelle ausgegebene CII-XML ist **keine XRechnung**.

## Hilfe bei Problemen

- **Kein Text erkannt:** Prüfen Sie, ob es sich um eine Text-PDF statt eines Scans handelt. OCR wird nicht angeboten.
- **Speichern blockiert:** Ergänzen und bestätigen Sie fehlende Pflichtfelder und mindestens eine vollständige Position. Prüfen Sie die in der Anwendung genannten Fehler und Warnungen.
- **Hybrid-PDF wird nicht erzeugt:** Stellen Sie Java, Ghostscript und ICC-Profil wie in der [technischen Anleitung](TECHNICAL.md#hybrid-pdf-tools) beschrieben bereit. Auch XML-, PDF/A-, Anlagen- und Übereinstimmungsprüfungen müssen bestehen. Bei Bildabweichungen ist ein lokaler Seitenvergleich erforderlich; bei abweichendem Text wird kein Hybrid veröffentlicht.
- **Keine Ausgabe im Cloud-Ordner:** Wählen Sie einen lokalen, nicht synchronisierten Ordner. Die App kann nicht jede Betriebssystem-Synchronisierung erkennen; prüfen Sie den Speicherort selbst.

## Datenschutz

Belegverarbeitung, Regeln und Export laufen lokal. Nur die ausdrücklich gestartete KI-Zuordnung überträgt Daten nach Zustimmung. Entwürfe bleiben im Arbeitsspeicher; Regeln und Einstellungen liegen im Benutzerprofil. Wählen Sie Arbeits- und Ausgabeordner bewusst lokal und ungespiegelt. Hinweise zu Drittanbieterkomponenten stehen in [THIRD-PARTY.md](../THIRD-PARTY.md).
