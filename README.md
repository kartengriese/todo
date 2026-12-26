# To-Do

Veranstaltungen mit Datum, Vorfristen und ihren To-Dos (Unterkunft, Geschenk, …), Unterpunkte, Notizen (auch als eigene Notizliste je Veranstaltung, z. B. Geschenkideen), Vorlagen und regelmäßige Veranstaltungen (wöchentlich bis jährlich).

Zweiter Reiter **Sendungen**: liest stündlich neue Mails im Postfach (IMAP, nur lesen) und merkt sich ab 10.12.2026 (`MAIL_AB` in `/etc/todo.env`) bei Versandmails Shop, Datum und den Tracking-Link. Weitere Mails zum selben Paket (kommt morgen, kommt heute, Packstation, verzögert, zugestellt) werden über die Sendungsnummer zugeordnet – bei Shop-Mails ohne Nummer über den Absender, wenn von dort genau eine Sendung offen ist – und setzen den Status; der Verlauf steht auf der Detailseite. Antippen öffnet die Sendungsverfolgung, Haken = angekommen (bei „Zugestellt“ automatisch). Falsche Treffer: löschen oder Absender ignorieren.

Dritter Reiter **Ausflüge**: Ziele für Ausflüge mit Kind (und ggf. Hund) im Umkreis von etwa einer Stunde um Gernsheim. Zeigt täglich 5 Vorschläge aus verschiedenen Kategorien, filterbar nach Hund, Schlechtwetter, Dauer und Fahrzeit; „Andere Vorschläge“ blättert weiter. Je Ziel: Kartenzahlung, Parken (wie nah, Details), Hund erlaubt, Kosten, Saison, Route in Google Maps. „Merken“ setzt ein Ziel auf die Merkliste oben auf der Seite (nach einem Besuch fliegt es automatisch runter). „Waren wir heute“ trägt einen Besuch ein – danach wird das Ziel 3 Monate nicht vorgeschlagen (`PAUSE_MONATE`). Ziele außerhalb ihrer Saison (z. B. Freizeitparks 4–10) werden ebenfalls ausgeblendet. „Einplanen“ legt eine Veranstaltung mit Adresse, Parken und Kartenzahlung an (bei unbekannter oder fehlender Kartenzahlung zusätzlich das To-Do „Bargeld einstecken“); wird sie nach dem Termin abgeschlossen, zählt das als Besuch. Die Startliste steht in `ausfluege_start.json`; neue Einträge dort kommen beim nächsten Start dazu, gelöschte oder umbenannte Ziele kommen nicht wieder. „?“ heißt noch unbekannt.

Vierter Reiter **Pi**: Projekte rund um den Raspberry Pi (Display, Licht am Platz, Heizung, Sprachassistent, Pool). Funktionieren wie Veranstaltungen – To-Dos mit Unterpunkten, Notizen, Abschließen –, brauchen aber kein Datum und erscheinen nicht in der Übersicht. Bekommt ein Projekt einen Termin, kommen die Erinnerungen trotzdem. Die Startliste mit den Notizen aus den Chats steht in `pi_projekte_start.json` und wird nur einmal eingelesen.

**Display** (`/display.json`): Daten für das Schreibtisch-Display der Kartenapp (app.kartengriese.de/display) – als Nächstes, Pakete unterwegs, Ausflugstipp. Ohne Anmeldung, aber nur mit Schlüssel im Kopf `X-Display-Key` = `DISPLAY_SCHLUESSEL` aus `/etc/todo.env` (trägt das Deploy-Skript der Kartenapp ein, steht nicht im Repo).

**Events**: Veranstaltungen bis 60 Minuten Fahrzeit um Gernsheim, einmal pro Woche (donnerstags 8 Uhr, nach den Erinnerungen; dazwischen über „Aktualisieren“) aus mehreren Quellen geholt – Stadtkalender Gernsheim, hessenschau-Wochenübersicht, Bergstraße-Odenwald, Rhein-Neckar, Rheinhessen, Mittelalterkalender, kartenmesse.de, street-food-market.de, wXw (Wrestling), retrofinder.de, carsmeetphotographers.de (Autotreffen), ADFC Frankfurt (autofreie Sonntage), meine-kunsthandwerker-/meine-flohmarkt-termine.de. Arten: Feste & Märkte, Burg & Mittelalter, Familie & Kinder (Angebote ab 6 Jahren fallen raus, `MAX_ALTER`), Börsen & Messen, Flohmarkt, Streetfood & Grillen, Bauernhof & Tiere, Lichter & Feuerwerk, Gaming & Wrestling, Oldtimer & Dampfloks, Wein- & Bierfeste, Weihnachten & Advent, Kunsthandwerk & Garten, Spiele & LEGO, Verkaufsoffene Sonntage, Fußball, Natur & Mitmachen, Wissen & Museum, Musik im Freien, Läufe & Radtage, Tag der offenen Tür (ohne Schulen und Kitas), Kürbis/Drachen/Ostern, Zirkus & Freizeitparks. Filter für Zeit, Entfernung, drinnen/draußen (geschätzt, `drinnen()`) und Art sind frei kombinierbar. Termine bis 3 Stunden Dauer mit über 30 Minuten Fahrt sind ausgeblendet (`KURZ_DAUER`, `KURZ_FAHRT`), oben auf der Seite einblendbar; ohne Endzeit bleiben sie sichtbar. Wetter von Open-Meteo. Gemerkte Events: Erinnerung per ntfy drei Tage vorher und Kalender-Abo (Adresse mit geheimem Schlüssel unten auf der Event-Seite). Auf der Seite eines Events stehen Ausflugsziele in der Nähe. Fastnacht in jeder Form, Konzerte, Kabarett, Führungen und Ausstellungen fallen raus, außer im Freien (`_NIE`, `_FASTNACHT`, `_KULTUR`). Danach sieht Claude Haiku jeden neuen Titel einmal durch (`ki.py`, braucht `ANTHROPIC_API_KEY`, Einrichtung `install.sh --ki`); Aussortiertes steht mit Grund unter „aussortiert – ansehen“ und lässt sich zurückholen. Eigene Entscheidungen (ausgeblendet, gemerkt, zurückgeholt) stehen in `event_urteil`, gehen vor und dienen als Beispiele. Merken, Ausblenden (alle Termine mit dem Titel an dem Ort, auch künftige) oder als Veranstaltung einplanen. Donnerstags kommt per ntfy die Übersicht fürs Wochenende. Das Auslesen steht in `events.py` (neue Quelle = Funktion + Eintrag in `QUELLEN`), die Fahrzeiten je PLZ und Ort in `orte.json`. Dazu kommen die Veranstaltungskalender von gut 140 Städten und Gemeinden im 50-km-Umkreis (`staedte.py`): Das Programm sucht auf jeder Stadtseite den Kalender und liest ihn aus; welche Städte klappen, steht unter Events → Quellen → Stadtkalender. Klappt eine nicht, dort in der Liste die genaue Kalenderadresse eintragen. Beachtet `robots.txt`; Seiten, die automatisches Auslesen untersagen, sind bewusst nicht dabei. Ändert eine Seite ihren Aufbau, steht das unter „Quellen“ auf der Event-Seite. Von Hand: `python todo.py events`.

Flask-App in `todo.py`, Auslesen der Events in `events.py`, Daten in SQLite.

## Server

Einmalig (Deploy-Key und Aufruf stehen im Kopf von `deploy/install.sh`):

```
bash /root/todo/deploy/install.sh todo.kartengriese.de
```

Danach aktualisiert sich der Server alle 5 Minuten selbst von `main`.

- Einstellungen und Passwort: `/etc/todo.env` (Passwort wird bei der Installation abgefragt, ändern mit `bash /opt/todo/deploy/install.sh --passwort`)
- Daten: `/var/lib/todo/todo.db`, tägliches Backup nach `/var/backups/todo/`
- Erinnerungen: täglich 8 Uhr per ntfy an Vorfristen und Termin (nur bei offenen To-Dos); Thema steht als `NTFY_THEMA` in `/etc/todo.env`; `bash /opt/todo/deploy/install.sh` erneut ausführen schickt eine Testnachricht
- Sendungen: Postfach einrichten/ändern mit `bash /opt/todo/deploy/install.sh --mail` (Standard-Server `imap.goneo.de`, anderer per `MAIL_SERVER` in `/etc/todo.env`); Log: `journalctl -u todo-mails`
- Log: `journalctl -u todo`, Updates: `journalctl -u todo-update`, Erinnerungen: `journalctl -u todo-erinnern`

## Dokumentenarchiv (`/dokumente`)

[Paperless-ngx](https://docs.paperless-ngx.com/) läuft per Docker neben der App unter `/dokumente`: Scans hochladen, Texterkennung (deutsch/englisch), Suche, Absender und Schlagworte. Eigenes Konto mit 2FA, unabhängig vom Passwort der To-Do-App.

```
bash /opt/todo/deploy/dokumente.sh                 # einrichten oder reparieren
bash /opt/todo/deploy/dokumente.sh --backup-ziel   # Backup-Ziel außerhalb des Servers (S3, z. B. Cloudflare R2)
bash /opt/todo/deploy/dokumente.sh --test          # prüfen, ob sich das Backup zurückholen lässt
bash /opt/todo/deploy/dokumente.sh --update        # neue Version holen (Backup läuft vorher)
```

- Dateien und Datenbank: `/opt/dokumente` (unverschlüsselt, wie bei Paperless üblich)
- Backup: jede Nacht 3:30 Uhr, verschlüsselt mit restic, Ziel und Passwort in `/etc/dokumente-backup.env`; Log: `journalctl -u dokumente-backup`
- Zurückholen auf einem neuen Server: restic installieren, `/etc/dokumente-backup.env` mit den alten Werten anlegen, dann `set -a; . /etc/dokumente-backup.env; set +a; restic restore latest --target /`, danach `dokumente.sh` ausführen

## Adresse ändern

DNS-Eintrag (A) für den neuen Namen anlegen, dann `bash /opt/todo/deploy/umzug.sh neu.kartengriese.de`. Zieht App und Dokumentenarchiv um, die alte Adresse leitet weiter. Klappt etwas nicht, bleibt alles auf der alten Adresse.

## Lokal

```
pip install -r requirements.txt
python todo.py
```
