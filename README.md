# To-Do

Veranstaltungen mit ihren To-Dos (Unterkunft, Geschenk, …), Notizen pro To-Do und Vorlagen für wiederkehrende Listen.

Eine Flask-Datei (`todo.py`), Daten in SQLite.

## Server

Einmalig (Deploy-Key und Aufruf stehen im Kopf von `deploy/install.sh`):

```
bash /root/todo/deploy/install.sh todo.kartengriese.de
```

Danach aktualisiert sich der Server alle 5 Minuten selbst von `main`.

- Einstellungen und Passwort: `/etc/todo.env` (Passwort wird bei der Installation abgefragt, ändern mit `bash /opt/todo/deploy/install.sh --passwort`)
- Daten: `/var/lib/todo/todo.db`, tägliches Backup nach `/var/backups/todo/`
- Log: `journalctl -u todo`, Updates: `journalctl -u todo-update`

## Lokal

```
pip install -r requirements.txt
python todo.py
```
