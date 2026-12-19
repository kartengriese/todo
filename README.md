# To-Do

Veranstaltungen mit Datum, Vorfristen und ihren To-Dos (Unterkunft, Geschenk, …), Unterpunkte, Notizen (auch als eigene Notizliste je Veranstaltung, z. B. Geschenkideen), Vorlagen und regelmäßige Veranstaltungen (wöchentlich bis jährlich).

Zweiter Reiter **Sendungen**: liest alle 10 Minuten neue Mails im Postfach (IMAP, nur lesen) und merkt sich bei Versandmails Shop, Datum und den Tracking-Link. Antippen öffnet die Sendungsverfolgung, Haken = angekommen (Zustellmails haken automatisch ab). Falsche Treffer: löschen oder Absender ignorieren.

Eine Flask-Datei (`todo.py`), Daten in SQLite.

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

## Lokal

```
pip install -r requirements.txt
python todo.py
```
