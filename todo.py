"""To-Do – Veranstaltungen mit ihren Aufgaben. Eine Datei, SQLite.

Installieren:  pip install flask
Starten:       python todo.py            (lokal, Port 5070)
Server:        gunicorn -w 2 -b 127.0.0.1:5070 todo:app
Erinnerungen:  python todo.py erinnern    (täglich per Timer; schickt Vorfristen und Termine per ntfy)
Testnachricht: python todo.py testpush
Sendungen:     python todo.py mails      (per Timer stündlich; holt Tracking-Links aus neuen Mails)
Ausflüge:      Startliste in ausfluege_start.json (neue Einträge kommen beim Start dazu)
Events:        python todo.py events     (Termine aus dem Umkreis holen; läuft donnerstags mit den Erinnerungen, siehe events.py)
Pi-Projekte:   Startliste in pi_projekte_start.json (wird einmal eingelesen)

Umgebungsvariablen:
  TODO_PASSWORT  Passwort für den Login (Standard: todo)
  SECRET_KEY     zufälliger String für die Session-Cookies
  TODO_DB        Pfad zur SQLite-Datei (Standard: todo.db neben dieser Datei)
  BASE_URL       Adresse der App, z. B. https://todo.kartengriese.de (für den Link in der Nachricht)
  FROSTER_URL    Adresse der Gefriertruhe für /zuhause (Standard: https://froster.kartengriese.de)
  NTFY_THEMA     ntfy-Thema für die Erinnerungen (ohne Thema keine Nachrichten)
  NTFY_SERVER    ntfy-Server (Standard: https://ntfy.sh)
  ANTHROPIC_API_KEY  Claude-API für die Durchsicht neuer Events (ohne = nur Stichwörter, siehe ki.py)
  MAIL_USER      Postfach für die Sendungen, z. B. name@domain.de (ohne = kein Mailabruf)
  MAIL_PASSWORT  Passwort des Postfachs
  MAIL_SERVER    IMAP-Server (Standard: imap.goneo.de, Port 993)
  MAIL_AB        ab welchem Tag Mails berücksichtigt werden (Standard: 2026-12-10)
"""
import email
import email.policy
import email.utils
import hmac
import imaplib
import json
import math
import os
import random
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.request
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, abort, g, redirect, render_template, request, session, url_for
from jinja2 import DictLoader
from markupsafe import Markup, escape

import events as quellen
import ki
import staedte
import zuhause as haus

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "bitte-aendern")
app.permanent_session_lifetime = timedelta(days=365)
# Cookie nur über HTTPS und nicht bei Anfragen von fremden Seiten mitschicken
app.config.update(SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("BASE_URL", "").startswith("https://"))

PASSWORT = os.environ.get("TODO_PASSWORT", "todo")
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")
NTFY_THEMA = os.environ.get("NTFY_THEMA", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
DB = os.environ.get("TODO_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "todo.db"))
MAIL_USER = os.environ.get("MAIL_USER", "").strip()
MAIL_PASSWORT = os.environ.get("MAIL_PASSWORT", "")
MAIL_SERVER = os.environ.get("MAIL_SERVER", "imap.goneo.de").strip()
MAIL_AB = date.fromisoformat(os.environ.get("MAIL_AB", "").strip() or "2026-12-10")


def _version():
    """Laufender Stand aus dem Git-Checkout (wird bei jedem Neustart nach einem Update neu gelesen)."""
    ordner = os.path.dirname(os.path.abspath(__file__))
    try:
        aus = subprocess.run(
            ["git", "-c", f"safe.directory={ordner}", "-C", ordner, "log", "-1",
             "--format=%h|%cd|%s", "--date=format-local:%d.%m.%Y %H:%M"],
            capture_output=True, text=True, timeout=5, env={**os.environ, "TZ": "Europe/Berlin"},
        ).stdout.strip()
        kurz, datum, betreff = aus.split("|", 2)
        return f"Version {kurz} vom {datum} – {betreff}"
    except Exception:
        return "Version unbekannt"


VERSION = _version()

SCHEMA = """
CREATE TABLE IF NOT EXISTS veranstaltung (
    id            INTEGER PRIMARY KEY,
    titel         TEXT NOT NULL,
    notiz         TEXT NOT NULL DEFAULT '',
    angelegt      TEXT NOT NULL,
    abgeschlossen TEXT,
    datum         TEXT,
    vorfrist1     TEXT,
    vorfrist2     TEXT,
    wiederholung  TEXT NOT NULL DEFAULT '',
    vorgaenger_id INTEGER,
    bis           TEXT,
    ausflug_id    INTEGER,
    bereich       TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS punkt (
    id               INTEGER PRIMARY KEY,
    veranstaltung_id INTEGER NOT NULL REFERENCES veranstaltung(id) ON DELETE CASCADE,
    titel            TEXT NOT NULL,
    notiz            TEXT NOT NULL DEFAULT '',
    erledigt         TEXT,
    eltern_id        INTEGER REFERENCES punkt(id) ON DELETE CASCADE,
    menge            REAL,
    einheit          TEXT,
    tage             INTEGER
);
CREATE INDEX IF NOT EXISTS ix_punkt ON punkt(veranstaltung_id);
CREATE TABLE IF NOT EXISTS erinnert (
    veranstaltung_id INTEGER NOT NULL REFERENCES veranstaltung(id) ON DELETE CASCADE,
    art              TEXT NOT NULL,
    termin           TEXT NOT NULL,
    PRIMARY KEY (veranstaltung_id, art, termin)
);
CREATE TABLE IF NOT EXISTS vorlage (
    id     INTEGER PRIMARY KEY,
    name   TEXT NOT NULL,
    punkte TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notiz (
    id               INTEGER PRIMARY KEY,
    veranstaltung_id INTEGER NOT NULL REFERENCES veranstaltung(id) ON DELETE CASCADE,
    text             TEXT NOT NULL,
    angelegt         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_notiz ON notiz(veranstaltung_id);
CREATE TABLE IF NOT EXISTS sendung (
    id         INTEGER PRIMARY KEY,
    shop       TEXT NOT NULL,
    absender   TEXT NOT NULL DEFAULT '',
    betreff    TEXT NOT NULL DEFAULT '',
    link       TEXT NOT NULL,
    nummer     TEXT,
    datum      TEXT NOT NULL,
    angekommen TEXT,
    message_id TEXT,
    status     TEXT,
    status_zeit TEXT,
    titel_fest INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_sendung_mail ON sendung(message_id) WHERE message_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS sendung_mail (
    id         INTEGER PRIMARY KEY,
    sendung_id INTEGER NOT NULL REFERENCES sendung(id) ON DELETE CASCADE,
    zeit       TEXT NOT NULL,
    status     TEXT,
    betreff    TEXT NOT NULL DEFAULT '',
    message_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_sendung_mail_sendung ON sendung_mail(sendung_id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_sendung_mail_mid ON sendung_mail(message_id) WHERE message_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS sendung_nummer (
    sendung_id INTEGER NOT NULL REFERENCES sendung(id) ON DELETE CASCADE,
    nummer     TEXT NOT NULL,
    PRIMARY KEY (sendung_id, nummer)
);
CREATE INDEX IF NOT EXISTS ix_sendung_nummer ON sendung_nummer(nummer);
CREATE TABLE IF NOT EXISTS absender_ignoriert (adresse TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS stand (schluessel TEXT PRIMARY KEY, wert TEXT);
CREATE TABLE IF NOT EXISTS ausflug (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    kategorie   TEXT NOT NULL DEFAULT '',
    ort         TEXT NOT NULL DEFAULT '',
    adresse     TEXT NOT NULL DEFAULT '',
    fahrzeit    INTEGER,
    dauer       TEXT NOT NULL DEFAULT '',
    wetter      TEXT NOT NULL DEFAULT '',
    hund        TEXT NOT NULL DEFAULT '?',
    karte       TEXT NOT NULL DEFAULT '?',
    parken      TEXT NOT NULL DEFAULT '?',
    parken_info TEXT NOT NULL DEFAULT '',
    kosten      TEXT NOT NULL DEFAULT '',
    saison      TEXT NOT NULL DEFAULT '',
    link        TEXT NOT NULL DEFAULT '',
    notiz       TEXT NOT NULL DEFAULT '',
    aus         INTEGER NOT NULL DEFAULT 0,
    gemerkt     INTEGER NOT NULL DEFAULT 0,
    angelegt    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS besuch (
    id         INTEGER PRIMARY KEY,
    ausflug_id INTEGER NOT NULL REFERENCES ausflug(id) ON DELETE CASCADE,
    datum      TEXT NOT NULL,
    notiz      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_besuch ON besuch(ausflug_id);
CREATE TABLE IF NOT EXISTS event (
    id         INTEGER PRIMARY KEY,
    quelle     TEXT NOT NULL,
    schluessel TEXT NOT NULL,
    titel      TEXT NOT NULL,
    datum      TEXT NOT NULL,
    bis        TEXT,
    zeit       TEXT NOT NULL DEFAULT '',
    ort        TEXT NOT NULL DEFAULT '',
    plz        TEXT NOT NULL DEFAULT '',
    adresse    TEXT NOT NULL DEFAULT '',
    minuten    INTEGER NOT NULL,
    kategorie  TEXT NOT NULL,
    link       TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL DEFAULT '',
    entdeckt   TEXT NOT NULL,
    gemerkt    INTEGER NOT NULL DEFAULT 0,
    aus        INTEGER NOT NULL DEFAULT 0,
    erinnert   TEXT,
    veranstaltung_id INTEGER REFERENCES veranstaltung(id) ON DELETE SET NULL,
    UNIQUE (quelle, schluessel)
);
CREATE INDEX IF NOT EXISTS ix_event ON event(datum);
CREATE TABLE IF NOT EXISTS event_urteil (  -- je Titel und Ort: passt es? hand = selbst entschieden, sonst von der KI
    titel      TEXT NOT NULL,
    ort        TEXT NOT NULL,
    passt      INTEGER NOT NULL,
    hand       INTEGER NOT NULL DEFAULT 0,
    art        TEXT NOT NULL DEFAULT '',
    grund      TEXT NOT NULL DEFAULT '',
    wann       TEXT NOT NULL,
    PRIMARY KEY (titel, ort)
);
CREATE TABLE IF NOT EXISTS event_seite (url TEXT PRIMARY KEY, geholt TEXT NOT NULL, daten TEXT NOT NULL);
"""


# ---------------------------------------------------------------- Datenbank

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def spalte_ergaenzen(conn, tabelle, spalte, art):
    spalten = {r[1] for r in conn.execute(f"PRAGMA table_info({tabelle})")}
    if spalten and spalte not in spalten:
        try:
            conn.execute(f"ALTER TABLE {tabelle} ADD COLUMN {spalte} {art}")
            conn.commit()
        except sqlite3.OperationalError:  # hat ein zweiter Worker gleichzeitig schon erledigt
            pass


def einrichten(conn):
    neu = not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'vorlage'").fetchone()
    # Spalten, die nach der ersten Version dazugekommen sind
    spalte_ergaenzen(conn, "punkt", "eltern_id", "INTEGER REFERENCES punkt(id) ON DELETE CASCADE")
    for spalte, art in (("menge", "REAL"), ("einheit", "TEXT"), ("tage", "INTEGER")):
        spalte_ergaenzen(conn, "punkt", spalte, art)
    for spalte, art in (("datum", "TEXT"), ("vorfrist1", "TEXT"), ("vorfrist2", "TEXT"),
                        ("wiederholung", "TEXT NOT NULL DEFAULT ''"), ("vorgaenger_id", "INTEGER"), ("bis", "TEXT"),
                        ("ausflug_id", "INTEGER"), ("bereich", "TEXT NOT NULL DEFAULT ''")):
        spalte_ergaenzen(conn, "veranstaltung", spalte, art)
    for spalte in ("status", "status_zeit"):
        spalte_ergaenzen(conn, "sendung", spalte, "TEXT")
    spalte_ergaenzen(conn, "sendung", "titel_fest", "INTEGER NOT NULL DEFAULT 0")
    spalte_ergaenzen(conn, "event", "erinnert", "TEXT")
    spalte_ergaenzen(conn, "ausflug", "gemerkt", "INTEGER NOT NULL DEFAULT 0")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO event_urteil (titel, ort, passt, hand, wann)"  # vor der Tabelle ausgeblendet
                 " SELECT DISTINCT titel, ort, 0, 1, entdeckt FROM event WHERE aus = 1")
    conn.commit()
    if neu:  # nur beim allerersten Start: Beispiel-Vorlagen
        conn.executemany("INSERT INTO vorlage (name, punkte) VALUES (?, ?)", [
            ("Feier / Einladung", "Zu- oder Absage\nUnterkunft\nGeschenk\nAnfahrt"),
            ("Dienstreise", "Zugdaten buchen\nHotel buchen\nUnterlagen vorbereiten\nKoffer packen\nReisekosten abrechnen"),
        ])
        conn.commit()
    ausfluege_einspielen(conn)
    pi_projekte_einspielen(conn)


# Ziele, die in der Startliste umbenannt wurden: alter Name -> neuer Name
AUSFLUG_UMBENANNT = {"Tierpark Siegelbach": "Zoo Kaiserslautern",
                     "Eisenbahnmuseum Darmstadt-Kranichstein": "Bahnwelt Darmstadt-Kranichstein"}


def ausfluege_einspielen(conn):
    """Startliste abgleichen (bei jedem Start, sicher auch bei zwei Workern gleichzeitig):
    - neue Ziele kommen dazu; was einmal übernommen wurde, kommt nicht wieder, auch wenn es gelöscht wurde
    - bei vorhandenen Zielen werden Felder aktualisiert, die noch unbekannt („?“/leer) sind oder noch genau
      so dastehen wie beim letzten Einlesen – was von Hand geändert wurde, bleibt"""
    datei = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ausfluege_start.json")
    if not os.path.exists(datei):
        return
    with open(datei, encoding="utf-8") as f:
        liste = json.load(f)
    conn.execute("BEGIN IMMEDIATE")
    zeile = conn.execute("SELECT wert FROM stand WHERE schluessel = 'ausfluege_import'").fetchone()
    gespeichert = json.loads(zeile[0]) if zeile else {}
    if isinstance(gespeichert, list):  # frühere Form: nur die Namen
        gespeichert = {name: {} for name in gespeichert}
    for alt, neu in AUSFLUG_UMBENANNT.items():
        conn.execute("UPDATE ausflug SET name = ? WHERE name = ?", (neu, alt))
        if alt.casefold() in gespeichert:
            gespeichert[neu.casefold()] = gespeichert.pop(alt.casefold())
    vorhanden = {r["name"].casefold(): r for r in conn.execute("SELECT * FROM ausflug")}
    for name in vorhanden:
        gespeichert.setdefault(name, {})
    for a in liste:
        schluessel = a["name"].casefold()
        werte = {feld: a.get(feld, "") for feld in AUSFLUG_FELDER}
        if schluessel not in gespeichert:
            conn.execute(f"INSERT INTO ausflug ({', '.join(AUSFLUG_FELDER)}, angelegt) VALUES "
                         f"({', '.join('?' * len(AUSFLUG_FELDER))}, ?)", (*werte.values(), heute().isoformat()))
            gespeichert[schluessel] = werte
            continue
        row = vorhanden.get(schluessel)
        if not row:
            continue  # gelöscht
        vorher = gespeichert[schluessel]
        for feld, neu in werte.items():
            alt = row[feld]
            unbekannt = alt in ("?", "", None)
            unveraendert = feld in vorher and alt == vorher[feld]
            # Adresse: Platzhalter ohne Hausnummer darf durch eine echte Adresse ersetzt werden
            platzhalter = feld == "adresse" and not vorher and not any(c.isdigit() for c in alt or "") \
                and any(c.isdigit() for c in neu or "")
            if neu not in ("?", "", None) and neu != alt and (unbekannt or unveraendert or platzhalter):
                conn.execute(f"UPDATE ausflug SET {feld} = ? WHERE id = ?", (neu, row["id"]))
        gespeichert[schluessel] = werte
    if not zeile and not conn.execute("SELECT 1 FROM vorlage WHERE name = 'Ausflug'").fetchone():
        conn.execute("INSERT INTO vorlage (name, punkte) VALUES (?, ?)",
                     ("Ausflug", "Wickeltasche packen\nSnacks und Trinken\nWechselkleidung"))
    conn.execute("INSERT INTO stand (schluessel, wert) VALUES ('ausfluege_import', ?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert",
                 (json.dumps(gespeichert, ensure_ascii=False, sort_keys=True),))
    conn.commit()


def pi_projekte_einspielen(conn):
    """Pi-Projekte samt To-Dos und Notizen aus pi_projekte_start.json – nur einmal (gemerkt in 'stand')."""
    datei = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pi_projekte_start.json")
    conn.execute("BEGIN IMMEDIATE")
    if not conn.execute("SELECT 1 FROM stand WHERE schluessel = 'pi_start'").fetchone() and os.path.exists(datei):
        tag_ = heute().isoformat()
        with open(datei, encoding="utf-8") as f:
            for pr in json.load(f):
                vid = conn.execute("INSERT INTO veranstaltung (titel, notiz, angelegt, bereich) VALUES (?, ?, ?, 'pi')",
                                   (pr["titel"], pr.get("notiz", ""), tag_)).lastrowid
                punkte_anlegen(vid, gliedern(pr.get("punkte", "")))
                for titel in pr.get("erledigt", []):
                    conn.execute("UPDATE punkt SET erledigt = ? WHERE veranstaltung_id = ? AND titel = ?",
                                 (tag_, vid, titel))
                for text in pr.get("notizen", []):
                    conn.execute("INSERT INTO notiz (veranstaltung_id, text, angelegt) VALUES (?, ?, ?)",
                                 (vid, text, tag_))
        conn.execute("INSERT INTO stand (schluessel, wert) VALUES ('pi_start', ?)", (tag_,))
        neu_installiert = True
    else:
        neu_installiert = False
    conn.commit()
    pi_nachtraege_einspielen(conn, neu_installiert)
    pi_links_einspielen(conn)


# Ergänzungen für Pi-Projekte, die nach dem ersten Einlesen dazukamen. Jeder Eintrag wird genau einmal
# übernommen (gemerkt in 'stand'); bei einer neuen Installation stehen sie schon in der Startliste.
PI_NACHTRAEGE = {
    "pool-roboter-2026-12-20": ("Pool-Automatik", 'Poolroboter Dolphin E25: Automatikmodus am Netzteil testen\n- Timer-Taste 10 Sekunden halten, dann Ein-Taste drücken, dann Stecker ziehen\n- Stecker wieder einstecken (evtl. zweimal) – läuft der Roboter von selbst los?\n- Wenn ja: Netzteil an eigene Shelly-Außensteckdose, Pi schaltet nach Zeitplan\nPoolroboter Dolphin E25: Falls kein Automatikmodus – SwitchBot Bot auf die Ein-Taste\n- SwitchBot Bot kaufen und vor die Ein-Taste am Netzteil kleben\n- ESP32 mit ESPHome als Bluetooth-Proxy in die Nähe des Netzteils\n- In Home Assistant über die SwitchBot-Integration einbinden', ['Poolroboter (Chat 20.12.): Der Dolphin E25 hat weder WLAN noch Bluetooth, am Netzteil gibt es nur Ein/Aus und den Wochentimer (1 = täglich, 2 = jeden zweiten Tag, 3 = dreimal pro Woche, endet nach 7 Tagen). Ob der versteckte Automatikmodus (startet bei Strom an) beim E25 geht, ist nicht belegt – bestätigt nur für E20, E30, S200. Im Automatikmodus läuft kein Wochentimer, die Steckdose muss zwischen zwei Läufen aus sein. Zuerst den kostenlosen Test am Netzteil machen, erst dann SwitchBot.']),
}


# Kauflinks für die Pi-Projekte: (Projekt, To-Do oder Unterpunkt) -> Notiz. Wird genau einmal übernommen und nur,
# wenn die Notiz noch leer ist – eigene Notizen bleiben stehen. Preise: Stand 20.12.2026.
PI_LINKS_STAND = "pi_links_2026-12-20"
PI_LINKS = {
    ("Schreibtisch-Display (Dashboard)", "Touch Display 2, 5 Zoll – Berrybase 43,50 €"):
        "Berrybase 43,50 €, lieferbar\nhttps://www.berrybase.de/raspberry-pi-touch-display-2-5-portrait",
    ("Schreibtisch-Display (Dashboard)", "Waveshare-Gehäuse für Pi 5 und 5-Zoll-Display – Berrybase 11,90 €"):
        "Berrybase 11,90 €, lieferbar\nhttps://www.berrybase.de/waveshare-schutzgehaeuse-raspberry-pi-5-5-zoll-touch-display-2-hat-kompatibel-tisch-wandmontage",
    ("Schreibtisch-Display (Dashboard)", "Imager auf dem PC installieren"):
        "Kostenlos, Download für Windows\nhttps://www.raspberrypi.com/software/",
    ("Schreibtisch-Display (Dashboard)", "Kartenleser besorgen, falls der PC keinen SD-Slot hat"):
        "Berrybase 3,90 € (microSD, USB-A und USB-C), lieferbar\nhttps://www.berrybase.de/2in1-microsd-cardreader-mit-usb-a-und-usb-c-stecker-usb-2.0-schwarz",
    ("Licht am Platz mit Anwesenheitserkennung", "mmWave-Sensor HLK-LD2410, Version ohne Bluetooth (ca. 4–5 €)"):
        "eBay ca. 4,30 € plus ca. 5 € Versand, kommt aus China\nhttps://www.ebay.de/itm/403928784807",
    ("Licht am Platz mit Anwesenheitserkennung", "Jumper-Kabel Buchse–Buchse"):
        "Berrybase 1,60 € (40 Stück, 10 cm, trennbar), lieferbar\nhttps://www.berrybase.de/40pin-jumper-dupont-kabel-female-female-trennbar",
    ("Licht am Platz mit Anwesenheitserkennung", "Lichtsensor BH1750"):
        "Berrybase 2,40 €, lieferbar\nhttps://www.berrybase.de/en/bh1750-digital-light-sensor",
    ("Licht am Platz mit Anwesenheitserkennung", "Shelly Plug M Gen3 für das Licht (12,90 €)"):
        "Shelly-Shop 12,90 €, auf Lager\nhttps://www.shelly.com/de/products/shelly-plug-m-gen3-white",
    ("Heizung mit Home Assistant", "Sonoff Dongle Plus MG24 – Berrybase 32,90 €"):
        "Berrybase jetzt 29,90 €, lieferbar\nhttps://www.berrybase.de/sonoff-dongle-plus-mg24-zigbee-thread-usb-dongle-fuer-home-assistant-openhab-zigbee2mqtt",
    ("Heizung mit Home Assistant", "2× Thermostat Sonoff TRVZB (ca. 20–23 € pro Stück)"):
        "Preisvergleich: ab ca. 24,90 € plus Versand (Stand 17.12.)\nhttps://preisvergleich.heise.de/sonoff-trvzb-heizkoerperthermostat-a3050810.html",
    ("Heizung mit Home Assistant", "2× Fensterkontakt Sonoff SNZB-04P"):
        "Berrybase 11,80 €, aktuell nicht lieferbar\nhttps://www.berrybase.de/sonoff-snzb-04p-door-window-sensor-tuer-und-fensterkontakt-zigbee\n"
        "Sonst eBay (SNZB-04PR1) 15,90 €\nhttps://www.ebay.de/p/20070234255",
    ("Sprachassistent statt Alexa", "Home Assistant Voice Preview Edition kaufen (ca. 60–75 €)"):
        "Berrybase 64,90 €, aktuell nicht lieferbar – dort kann man sich benachrichtigen lassen\nhttps://www.berrybase.de/home-assistant-voice-preview-edition",
    ("Sprachassistent statt Alexa", "USB-C-Netzteil für den Lautsprecher (mind. 5 V / 2 A, nicht dabei)"):
        "Offizielles Raspberry-Pi-Netzteil 5,1 V / 3 A, Berrybase 7,90 €, lieferbar\nhttps://www.berrybase.de/offizielles-raspberry-pi-usb-c-netzteil-5-1v-3-0a-eu-schwarz",
    ("Pool-Automatik", "Shelly Outdoor Plug S Gen3 (IP44) kaufen und Zeitplan einrichten"):
        "Shelly-Shop 32 €, im Preisvergleich ab ca. 15–18 €\nhttps://preisvergleich.heise.de/shelly-outdoor-plug-s-gen3-a3414365.html\nhttps://www.shelly.com/de/products/shelly-outdoor-plug-s-gen3",
    ("Pool-Automatik", "ESP32 mit Netzteil in wasserdichter Box"):
        "ESP32 bei Berrybase 6,80 € (ungelötet), lieferbar\nhttps://www.berrybase.de/berrybase-nodemcu-esp32-dev-board-wroom32-240-mhz-dual-core-cp2102-34-gpio-5v-ungeloetet",
    ("Pool-Automatik", "Temperaturfühler DS18B20"):
        "Berrybase 2,70 € (wasserdicht, 1 m Kabel), lieferbar\nhttps://www.berrybase.de/en/detail/019234a366f87133892803ff381b0afd",
    ("Pool-Automatik", "Atlas Scientific pH-Kit"):
        "RobotShop 175,99 €, zuletzt „bald wieder da“\nhttps://eu.robotshop.com/products/atlas-scientific-ph-sensor-kit",
    ("Pool-Automatik", "Atlas Scientific Redox-Kit"):
        "Beim Hersteller 185 $\nhttps://atlas-scientific.com/orp-kit/",
    ("Pool-Automatik", "2× Elektrodenhalter mit Anbohrschelle"):
        "eBay 18,40 € pro Stück (für 12-mm-Sonden)\nhttps://www.ebay.de/p/1938357976",
    ("Pool-Automatik", "Von Granulat auf Flüssigchlor und flüssiges pH-Minus umsteigen"):
        "Flüssigchlor 13 %, 25 kg – eBay 53,40 €\nhttps://www.ebay.de/p/1404718867\n"
        "pH-Minus flüssig, 20 kg – eBay 42,90 €\nhttps://www.ebay.de/itm/225690630927",
    ("Pool-Automatik", "2 Schlauchpumpen 12 V, geschaltet über Relais oder MOSFET am ESP32"):
        "Schlauchpumpe 12 V, Berrybase 28,90 € pro Stück, lieferbar\nhttps://www.berrybase.de/adafruit-peristaltische-fluessigkeitspumpe-mit-silikonschlauch-12v-dc\n"
        "MOSFET-Modul (schaltet 12 V mit 3,3 V vom ESP32), eBay ca. 4,40 € plus Versand, kommt aus China\nhttps://www.ebay.de/itm/387075160239",
    ("Pool-Automatik", "2 Impfventile mit Anbohrschellen im Rücklauf hinter dem Filter"):
        "Impfventil G1/2\", 4x6 mm, eBay 21 €\nhttps://www.ebay.de/itm/354545129475\n"
        "Anbohrschelle, Variante Ø50x1/2\" wählen (vorher Rohr messen), eBay ca. 2,20 €\nhttps://www.ebay.de/itm/166816675397",
    ("Pool-Automatik", "Chemiefester Dosierschlauch PE 4x6 mm"):
        "PTFE 4x6 mm, eBay 4,40 € – Länge in der Anzeige prüfen\nhttps://www.ebay.de/itm/126298021298",
    ("Pool-Automatik", "Schwimmerschalter und Auffangwannen für die Kanister"):
        "Schwimmerschalter Berrybase 1,80 €, lieferbar\nhttps://www.berrybase.de/en/vertical-float-switch",
}


def pi_links_einspielen(conn):
    conn.execute("BEGIN IMMEDIATE")
    if not conn.execute("SELECT 1 FROM stand WHERE schluessel = ?", (PI_LINKS_STAND,)).fetchone():
        for (projekt, titel), notiz in PI_LINKS.items():
            conn.execute("""UPDATE punkt SET notiz = ? WHERE notiz = '' AND titel = ? AND veranstaltung_id IN
                (SELECT id FROM veranstaltung WHERE bereich = 'pi' AND titel = ?)""", (notiz, titel, projekt))
        conn.execute("INSERT INTO stand (schluessel, wert) VALUES (?, ?)", (PI_LINKS_STAND, heute().isoformat()))
    conn.commit()


URL = re.compile(r"https?://[^\s<>\"]+")


@app.template_filter("links")
def links_aus(text):
    return [u.rstrip(".,;)") for u in URL.findall(text or "")]


@app.template_filter("ohne_links")
def ohne_links(text):
    """Text ohne die Adressen – für Listen, in denen die Links als eigene Knöpfe daneben stehen."""
    return "\n".join(z.strip() for z in URL.sub("", text or "").splitlines() if z.strip())


@app.template_filter("domain")
def domain(url):
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.").removeprefix("eu.").removeprefix("preisvergleich.")


@app.template_filter("verlinkt")
def verlinkt(text):
    """Adressen in einem Text anklickbar machen (öffnen in neuem Tab)."""
    teile, start = [], 0
    for m in URL.finditer(text or ""):
        url = m.group(0).rstrip(".,;)")
        teile += [escape(text[start:m.start()]),
                  Markup('<a href="{0}" target="_blank" rel="noopener" class="kauf">{1} ›</a>').format(url, domain(url))]
        start = m.start() + len(url)
    teile.append(escape((text or "")[start:]))
    return Markup("").join(teile)


def pi_nachtraege_einspielen(conn, neu_installiert):
    conn.execute("BEGIN IMMEDIATE")
    zeile = conn.execute("SELECT wert FROM stand WHERE schluessel = 'pi_nachtraege'").fetchone()
    erledigt = set(json.loads(zeile[0])) if zeile else set()
    for schluessel, (titel, punkte, notizen) in PI_NACHTRAEGE.items():
        if schluessel in erledigt:
            continue
        erledigt.add(schluessel)
        if neu_installiert:
            continue
        v = conn.execute("SELECT id FROM veranstaltung WHERE bereich = 'pi' AND titel = ?", (titel,)).fetchone()
        if not v:
            continue  # Projekt gelöscht oder umbenannt
        punkte_anlegen(v["id"], gliedern(punkte))
        for text in notizen:
            conn.execute("INSERT INTO notiz (veranstaltung_id, text, angelegt) VALUES (?, ?, ?)",
                         (v["id"], text, heute().isoformat()))
    conn.execute("INSERT INTO stand (schluessel, wert) VALUES ('pi_nachtraege', ?) "
                 "ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert", (json.dumps(sorted(erledigt)),))
    conn.commit()


def liste_von(v):
    """Pi-Projekte haben ihre eigene Seite, alles andere die Übersicht."""
    return url_for("pi_projekte") if v["bereich"] == "pi" else url_for("index")


def veranstaltung_oder_404(vid):
    v = db().execute("SELECT * FROM veranstaltung WHERE id = ?", (vid,)).fetchone()
    return v or abort(404)


def punkt_oder_404(pid):
    p = db().execute("SELECT * FROM punkt WHERE id = ?", (pid,)).fetchone()
    return p or abort(404)


def zeilen(text):
    return [z.strip(" \t-•*") for z in (text or "").splitlines() if z.strip(" \t-•*")]


def gliedern(text):
    """Vorlagentext -> [(To-Do, [Unterpunkte])]. Unterpunkte stehen mit - davor (oder eingerückt) unter ihrem To-Do."""
    liste = []
    for roh in (text or "").splitlines():
        titel = roh.strip(" \t-•*")
        if not titel:
            continue
        if liste and (roh[:1] in " \t" or roh.lstrip()[:1] in "-•*"):
            liste[-1][1].append(titel)
        else:
            liste.append((titel, []))
    return liste


def vorlagentext(gliederung):
    return "\n".join(t + "".join(f"\n- {u}" for u in unter) for t, unter in gliederung)


# Mengen in Packlisten: "Socken 1 pro Tag", "Pullover 0,5 pro Tag", "Schlafshirt pro Nacht", "Hemd 1/Tag"
REGEL = re.compile(r"^(?P<name>.+?)\s+\(?(?:(?P<menge>\d+(?:[.,]\d+)?)\s*[x×]?\s*)?(?:(?:pro|je)\s+|/\s*)"
                   r"(?P<einheit>tag|nacht)\)?$", re.IGNORECASE)


def regel_lesen(text):
    """'Socken 1 pro Tag' -> ('Socken', 1.0, 'tag'); ohne Regel -> (text, None, None)."""
    m = REGEL.match(text.strip())
    if not m:
        return text.strip(), None, None
    return m["name"].strip(), float((m["menge"] or "1").replace(",", ".")), m["einheit"].lower()


def regel_text(menge, einheit):
    if not menge or einheit not in ("tag", "nacht"):
        return ""
    zahl = f"{menge:g}".replace(".", ",")
    return f"{zahl} pro {'Tag' if einheit == 'tag' else 'Nacht'}"


def mit_regel(p):
    """Titel samt Mengenregel, so wie er in einer Vorlage steht."""
    regel = regel_text(p["menge"], p["einheit"])
    return f"{p['titel']} {regel}" if regel else p["titel"]


def anzahl(u, tage):
    """Stückzahl für die Packliste: pro Tag = Tage, pro Nacht = Tage − 1, immer aufgerundet."""
    if tage is None or not u["menge"] or u["einheit"] not in ("tag", "nacht"):
        return None
    faktor = tage if u["einheit"] == "tag" else max(tage - 1, 0)
    return math.ceil(u["menge"] * faktor - 1e-9)


def gliederung_von(vid):
    """Alle To-Dos einer Veranstaltung als [(Titel, [Unterpunkte])], mit Mengenregeln."""
    alle = db().execute("SELECT * FROM punkt WHERE veranstaltung_id = ? ORDER BY id", (vid,)).fetchall()
    return [(mit_regel(p), [mit_regel(u) for u in alle if u["eltern_id"] == p["id"]]) for p in alle if not p["eltern_id"]]


def punkte_anlegen(vid, gliederung, eltern_id=None):
    """Legt To-Dos samt Unterpunkten an; was es (gleich geschrieben) schon gibt, wird nicht doppelt angelegt."""
    sql = "SELECT id, titel FROM punkt WHERE veranstaltung_id = ? AND eltern_id IS ?"
    da = {r["titel"].casefold(): r["id"] for r in db().execute(sql, (vid, eltern_id))}
    for text, unter in gliederung:
        titel, menge, einheit = regel_lesen(text)
        pid = da.get(titel.casefold())
        if pid is None:
            pid = db().execute(
                "INSERT INTO punkt (veranstaltung_id, titel, eltern_id, menge, einheit) VALUES (?, ?, ?, ?, ?)",
                (vid, titel, eltern_id, menge, einheit)).lastrowid
            da[titel.casefold()] = pid
        if unter:
            punkte_anlegen(vid, [(u, []) for u in unter], pid)


def vorlage_punkte(vorlage_id):
    if not vorlage_id:
        return []
    v = db().execute("SELECT punkte FROM vorlage WHERE id = ?", (vorlage_id,)).fetchone()
    return gliedern(v["punkte"]) if v else []


def unterpunkte_sql(wo):
    return f"""SELECT p.*, (SELECT COUNT(*) FROM punkt u WHERE u.eltern_id = p.id) AS unter,
        (SELECT COUNT(u.erledigt) FROM punkt u WHERE u.eltern_id = p.id) AS unter_fertig
        FROM punkt p WHERE {wo} ORDER BY p.erledigt IS NOT NULL, p.erledigt, p.id"""


def heute():
    """Heutiges Datum in deutscher Zeit (der Server läuft evtl. in UTC)."""
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


VORFRISTEN = (28, 14)  # Tage vor der Veranstaltung: 1. und 2. Vorfrist
WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


@app.template_filter("datum")
def datum(iso):
    return date.fromisoformat(iso[:10]).strftime("%d.%m.%Y") if iso else ""


@app.template_filter("kurzzeit")
def kurzzeit(zeit):
    """'2026-12-18 10:05' -> '18.12. 10:05'"""
    return f"{zeit[8:10]}.{zeit[5:7]}. {zeit[11:16]}".strip() if zeit else ""


@app.template_filter("tag")
def tag(iso):
    """2027-04-18 -> So 18.04.2027"""
    if not iso:
        return ""
    d = date.fromisoformat(iso)
    return f"{WOCHENTAGE[d.weekday()]} {d:%d.%m.%Y}"


@app.template_filter("abstand")
def abstand(iso):
    tage = (date.fromisoformat(iso) - heute()).days
    if tage == 0:
        return "heute"
    if tage == 1:
        return "morgen"
    if tage == -1:
        return "seit gestern"
    return f"in {tage} Tagen" if tage > 0 else f"seit {-tage} Tagen"


def iso_datum(wert):
    try:
        return date.fromisoformat((wert or "").strip()).isoformat()
    except ValueError:
        return None


def bis_lesen(form, start_iso):
    """Ende eines Zeitraums; nur gültig, wenn es nach dem Start liegt (sonst eintägig)."""
    bis = iso_datum(form.get("bis"))
    return bis if bis and start_iso and bis > start_iso else None


def reisetage(v):
    """Tage eines Zeitraums inklusive Start und Ende, sonst None."""
    if not v["datum"] or not v["bis"]:
        return None
    return (date.fromisoformat(v["bis"]) - date.fromisoformat(v["datum"])).days + 1


@app.template_filter("zeitraum")
def zeitraum(v):
    """Mi 09.12. – Fr 11.12.2026 bzw. Mi 09.12.2026"""
    if not v["datum"]:
        return ""
    if not v["bis"]:
        return tag(v["datum"])
    von, bis = date.fromisoformat(v["datum"]), date.fromisoformat(v["bis"])
    anfang = f"{WOCHENTAGE[von.weekday()]} {von:%d.%m.}" if von.year == bis.year else tag(v["datum"])
    return f"{anfang} – {tag(v['bis'])}"


def vorfristen(datum_iso, form):
    """Vorfristen aus dem Formular; leere Felder = automatisch 4 bzw. 2 Wochen vor dem Datum."""
    d = date.fromisoformat(datum_iso)
    return [iso_datum(form.get(f"vorfrist{i}")) or (d - timedelta(days=tage)).isoformat()
            for i, tage in enumerate(VORFRISTEN, 1)]


def als_naechstes(veranstaltungen, anzahl=3):
    """Nächster Termin (Vorfrist oder Veranstaltung) je Veranstaltung, bei der noch etwas offen ist."""
    tag_heute = heute()
    liste = []
    for v in veranstaltungen:
        if not v["datum"] or v["gesamt"] == v["fertig"]:
            continue  # nichts mehr zu tun -> die nächste Veranstaltung rückt nach
        termine = sorted(t for t in [(v["vorfrist1"], "1. Vorfrist"), (v["vorfrist2"], "2. Vorfrist"),
                                     (v["datum"], "Termin")] if t[0])
        termin, art = next((t for t in termine if t[0] >= tag_heute.isoformat()), (v["datum"], "Termin"))
        if termin < tag_heute.isoformat() and v["bis"] and v["bis"] >= tag_heute.isoformat():
            termin, art = v["bis"], "Läuft, Ende"
        liste.append({"v": v, "termin": termin, "art": art, "offen": v["gesamt"] - v["fertig"],
                      "dringend": termin <= (tag_heute + timedelta(days=7)).isoformat()})
    naechste = sorted(liste, key=lambda e: e["termin"])[:anzahl]
    for e in naechste:  # Zusammenfassung: offene To-Dos, bei Unterpunkten mit Stand
        e["schritte"] = [p["titel"] + (f" ({p['unter_fertig']}/{p['unter']})" if p["unter"] else "")
                         for p in db().execute(unterpunkte_sql(
                             "p.veranstaltung_id = ? AND p.eltern_id IS NULL AND p.erledigt IS NULL"), (e["v"]["id"],))]
    return naechste


# Schlüssel -> (Anzeige, Monate, Tage)
WIEDERHOLUNGEN = {
    "woche": ("wöchentlich", 0, 7),
    "2wochen": ("alle 2 Wochen", 0, 14),
    "monat": ("monatlich", 1, 0),
    "quartal": ("vierteljährlich", 3, 0),
    "halbjahr": ("halbjährlich", 6, 0),
    "jahr": ("jährlich", 12, 0),
}


def plus_monate(d, monate):
    """31.01. + 1 Monat -> 28./29.02., 29.02. + 1 Jahr -> 28.02."""
    m = d.month - 1 + monate
    jahr, monat = d.year + m // 12, m % 12 + 1
    tag_ = d.day
    while True:
        try:
            return d.replace(year=jahr, month=monat, day=tag_)
        except ValueError:  # den Tag gibt es in dem Monat nicht (31., 30., 29.)
            tag_ -= 1


def naechster_termin(datum_iso, schluessel, ab):
    """Nächster Termin der Reihe nach datum_iso, frühestens am Tag `ab`."""
    _, monate, tage = WIEDERHOLUNGEN[schluessel]
    start, n = date.fromisoformat(datum_iso), 1
    while True:
        d = plus_monate(start, monate * n) + timedelta(days=tage * n)
        if d >= ab:
            return d
        n += 1


def folgetermin_anlegen(v):
    """Legt den nächsten Termin einer regelmäßigen Veranstaltung an (gleiche To-Dos, alles offen).
    Gibt die neue ID zurück, oder None, wenn es keinen gibt bzw. schon einen gibt."""
    if v["wiederholung"] not in WIEDERHOLUNGEN or not v["datum"]:
        return None
    if db().execute("SELECT 1 FROM veranstaltung WHERE vorgaenger_id = ?", (v["id"],)).fetchone():
        return None
    alt = date.fromisoformat(v["datum"])
    neu = naechster_termin(v["datum"], v["wiederholung"], max(heute(), alt + timedelta(days=1)))
    fristen = []  # gleicher Abstand wie bisher; liegt eine Vorfrist schon in der Vergangenheit, entfällt sie
    for i, standard in enumerate(VORFRISTEN, 1):
        abstand_ = (alt - date.fromisoformat(v[f"vorfrist{i}"])).days if v[f"vorfrist{i}"] else standard
        frist = neu - timedelta(days=abstand_)
        fristen.append(frist.isoformat() if frist >= heute() else None)
    bis = (neu + (date.fromisoformat(v["bis"]) - alt)).isoformat() if v["bis"] else None  # gleiche Dauer
    cur = db().execute(
        "INSERT INTO veranstaltung (titel, notiz, angelegt, datum, bis, vorfrist1, vorfrist2, wiederholung, vorgaenger_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (v["titel"], v["notiz"], heute().isoformat(), neu.isoformat(), bis, *fristen, v["wiederholung"], v["id"]))
    punkte_anlegen(cur.lastrowid, gliederung_von(v["id"]))
    return cur.lastrowid


def reihen_fortsetzen():
    """Regelmäßige Veranstaltungen, deren Termin vorbei und bei denen alles erledigt ist:
    abschließen und den nächsten Termin anlegen (läuft täglich mit den Erinnerungen)."""
    neu = 0
    for v in db().execute(LISTE_SQL.format("", "v.datum, v.id"), ("%",)).fetchall():
        ende = v["bis"] or v["datum"]
        if v["wiederholung"] and ende and ende < heute().isoformat() and v["gesamt"] == v["fertig"]:
            db().execute("UPDATE veranstaltung SET abgeschlossen = ? WHERE id = ?", (heute().isoformat(), v["id"]))
            neu += folgetermin_anlegen(v) is not None
    db().commit()
    return neu


@app.template_filter("wiederholung")
def wiederholung_text(schluessel):
    return WIEDERHOLUNGEN.get(schluessel or "", ("",))[0]


@app.context_processor
def immer_dabei():
    return {"version": VERSION, "wiederholungen": WIEDERHOLUNGEN, "reisetage": reisetage,
            "dauer": DAUER, "wetter": WETTER, "parken": PARKEN, "kategorien": KATEGORIEN, "pause_monate": PAUSE_MONATE,
            "event_kategorien": quellen.KATEGORIEN, "zuhause_im_menue": ZUHAUSE_IM_MENUE}


# ---------------------------------------------------------------- Login

@app.before_request
def login_pflicht():
    if request.endpoint in ("login", "static", "robots", "display_json", "events_kalender") or session.get("ok"):
        return
    return redirect(url_for("login", next=request.full_path))


@app.after_request
def nicht_indexieren(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.route("/robots.txt")
def robots():
    return "User-agent: *\nDisallow: /\n", 200, {"Content-Type": "text/plain"}


@app.route("/login", methods=["GET", "POST"])
def login():
    fehler = False
    if request.method == "POST":
        if hmac.compare_digest(request.form.get("passwort", "").encode(), PASSWORT.encode()):
            session.permanent = True
            session["ok"] = True
            ziel = request.args.get("next") or "/"
            if not ziel.startswith("/") or ziel.startswith("//"):
                ziel = "/"
            return redirect(ziel)
        time.sleep(1)  # bremst Durchprobieren
        fehler = True
    return render_template("login.html", fehler=fehler)


# ---------------------------------------------------------------- Veranstaltungen

LISTE_SQL = """
SELECT v.*, COUNT(p.id) AS gesamt, COUNT(p.erledigt) AS fertig,
    (SELECT COUNT(*) FROM notiz n WHERE n.veranstaltung_id = v.id) AS notizen
FROM veranstaltung v LEFT JOIN punkt p ON p.veranstaltung_id = v.id AND p.eltern_id IS NULL
WHERE v.abgeschlossen IS {} NULL AND v.bereich LIKE ? GROUP BY v.id ORDER BY {}
"""


@app.route("/")
def index():
    offen = db().execute(LISTE_SQL.format("", "v.datum IS NULL, v.datum, v.id"), ("",)).fetchall()
    fertig = db().execute(LISTE_SQL.format("NOT", "v.datum DESC, v.id DESC"), ("",)).fetchall()
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return render_template("index.html", offen=offen, fertig=fertig, vorlagen=vorlagen,
                           naechstes=als_naechstes(offen), heute=heute().isoformat())


@app.route("/neu", methods=["POST"])
def neu():
    titel = request.form.get("titel", "").strip()
    tag_ = iso_datum(request.form.get("datum"))
    if not titel or not tag_:
        return redirect(url_for("index"))
    wdh = request.form.get("wiederholung", "") if request.form.get("wiederholung") in WIEDERHOLUNGEN else ""
    cur = db().execute(
        "INSERT INTO veranstaltung (titel, angelegt, datum, bis, vorfrist1, vorfrist2, wiederholung) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (titel, heute().isoformat(), tag_, bis_lesen(request.form, tag_), *vorfristen(tag_, {}), wdh))
    punkte_anlegen(cur.lastrowid, vorlage_punkte(request.form.get("vorlage", type=int)))
    db().commit()
    return redirect(url_for("veranstaltung", vid=cur.lastrowid))


@app.route("/v/<int:vid>")
def veranstaltung(vid):
    v = veranstaltung_oder_404(vid)
    punkte = db().execute(unterpunkte_sql("p.veranstaltung_id = ? AND p.eltern_id IS NULL"), (vid,)).fetchall()
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    naechster = naechster_termin(v["datum"], v["wiederholung"], date.fromisoformat(v["datum"]) + timedelta(days=1)) \
        if v["wiederholung"] in WIEDERHOLUNGEN and v["datum"] else None
    notizen = db().execute("SELECT * FROM notiz WHERE veranstaltung_id = ? ORDER BY id DESC", (vid,)).fetchall()
    return render_template("veranstaltung.html", v=v, punkte=punkte, vorlagen=vorlagen, naechster=naechster,
                           notizen=notizen, fertig=sum(1 for p in punkte if p["erledigt"]))


@app.route("/v/<int:vid>/punkte", methods=["POST"])
def punkte_dazu(vid):
    veranstaltung_oder_404(vid)
    # mehrere Zeilen eingefügt = mehrere To-Dos; aus einer Vorlage nur, was noch nicht auf der Liste steht
    punkte_anlegen(vid, [(t, []) for t in zeilen(request.form.get("titel"))])
    punkte_anlegen(vid, vorlage_punkte(request.form.get("vorlage", type=int)))
    db().commit()
    return redirect(url_for("veranstaltung", vid=vid) + "#neu")


@app.route("/v/<int:vid>/bearbeiten", methods=["GET", "POST"])
def veranstaltung_bearbeiten(vid):
    v = veranstaltung_oder_404(vid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM veranstaltung WHERE id = ?", (vid,))
            db().commit()
            return redirect(liste_von(v))
        titel = request.form.get("titel", "").strip() or v["titel"]
        tag_ = iso_datum(request.form.get("datum")) or v["datum"]
        vf = vorfristen(tag_, request.form) if tag_ else [None, None]
        wdh = request.form.get("wiederholung", "") if request.form.get("wiederholung") in WIEDERHOLUNGEN else ""
        db().execute("UPDATE veranstaltung SET titel = ?, notiz = ?, datum = ?, bis = ?, vorfrist1 = ?, vorfrist2 = ?,"
                     " wiederholung = ? WHERE id = ?",
                     (titel, request.form.get("notiz", "").strip(), tag_, bis_lesen(request.form, tag_), *vf, wdh, vid))
        db().commit()
        return redirect(url_for("veranstaltung", vid=vid))
    return render_template("veranstaltung_bearbeiten.html", v=v, vorfristen=VORFRISTEN)


@app.route("/v/<int:vid>/abschliessen", methods=["POST"])
def abschliessen(vid):
    v = veranstaltung_oder_404(vid)
    wert = None if v["abgeschlossen"] else heute().isoformat()
    db().execute("UPDATE veranstaltung SET abgeschlossen = ? WHERE id = ?", (wert, vid))
    if wert and v["ausflug_id"] and v["datum"] and v["datum"] <= wert:  # eingeplanter Ausflug, Termin ist vorbei
        besuch_eintragen(v["ausflug_id"], v["datum"], "über die To-Do-Liste abgeschlossen")
    folge = folgetermin_anlegen(v) if wert else None
    db().commit()
    if folge:
        return redirect(url_for("veranstaltung", vid=folge))
    return redirect(liste_von(v) if wert else url_for("veranstaltung", vid=vid))


@app.route("/v/<int:vid>/als-vorlage", methods=["POST"])
def als_vorlage(vid):
    v = veranstaltung_oder_404(vid)
    cur = db().execute("INSERT INTO vorlage (name, punkte) VALUES (?, ?)", (v["titel"], vorlagentext(gliederung_von(vid))))
    db().commit()
    return redirect(url_for("vorlage", vid=cur.lastrowid))


# ---------------------------------------------------------------- Pi-Projekte

@app.route("/pi", methods=["GET", "POST"])
def pi_projekte():
    """Projekte rund um den Raspberry Pi: wie Veranstaltungen, nur ohne Pflicht-Datum und nicht in der Übersicht."""
    if request.method == "POST":
        titel = request.form.get("titel", "").strip()
        if not titel:
            return redirect(url_for("pi_projekte"))
        cur = db().execute("INSERT INTO veranstaltung (titel, angelegt, bereich) VALUES (?, ?, 'pi')",
                           (titel, heute().isoformat()))
        db().commit()
        return redirect(url_for("veranstaltung", vid=cur.lastrowid))
    offen = db().execute(LISTE_SQL.format("", "v.id"), ("pi",)).fetchall()
    fertig = db().execute(LISTE_SQL.format("NOT", "v.abgeschlossen DESC, v.id"), ("pi",)).fetchall()
    schritte = {v["id"]: [r["titel"] for r in db().execute(
        "SELECT titel FROM punkt WHERE veranstaltung_id = ? AND eltern_id IS NULL AND erledigt IS NULL ORDER BY id LIMIT 2",
        (v["id"],))] for v in offen}
    einkauf = db().execute("""SELECT p.id, p.titel, p.notiz, v.id AS vid, v.titel AS projekt FROM punkt p
        JOIN veranstaltung v ON v.id = p.veranstaltung_id
        WHERE v.bereich = 'pi' AND v.abgeschlossen IS NULL AND p.erledigt IS NULL AND p.notiz LIKE '%http%'
        ORDER BY v.id, p.id""").fetchall()
    return render_template("pi.html", offen=offen, fertig=fertig, schritte=schritte, einkauf=einkauf)


# ---------------------------------------------------------------- To-Dos

@app.route("/p/<int:pid>/haken", methods=["POST"])
def haken(pid):
    p = punkt_oder_404(pid)
    wert = None if p["erledigt"] else heute().isoformat()
    db().execute("UPDATE punkt SET erledigt = ? WHERE id = ?", (wert, pid))
    db().commit()
    if request.headers.get("X-Leise"):
        return "", 204
    return redirect(zurueck(p))


def zurueck(p):
    """Unterpunkte gehören zur Seite ihres To-Dos, alle anderen zur Veranstaltung."""
    if p["eltern_id"]:
        return url_for("punkt", pid=p["eltern_id"])
    return url_for("veranstaltung", vid=p["veranstaltung_id"])


@app.route("/p/<int:pid>", methods=["GET", "POST"])
def punkt(pid):
    p = punkt_oder_404(pid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM punkt WHERE id = ?", (pid,))
        else:
            titel, menge, einheit = regel_lesen(request.form.get("titel", "") or p["titel"])
            if "einheit" in request.form:  # Unterpunkt: Menge aus den eigenen Feldern
                einheit = request.form["einheit"] if request.form["einheit"] in ("tag", "nacht") else None
                try:
                    menge = float(request.form.get("menge", "").replace(",", ".")) if einheit else None
                except ValueError:
                    menge = 1.0
            db().execute("UPDATE punkt SET titel = ?, notiz = ?, menge = ?, einheit = ? WHERE id = ?",
                         (titel or p["titel"], request.form.get("notiz", "").strip(), menge, einheit, pid))
        db().commit()
        return redirect(zurueck(p))
    eltern = punkt_oder_404(p["eltern_id"]) if p["eltern_id"] else None
    unter = [] if eltern else db().execute(unterpunkte_sql("p.eltern_id = ?"), (pid,)).fetchall()
    v = veranstaltung_oder_404(p["veranstaltung_id"])
    tage_auto = None if p["tage"] else reisetage(v)
    return render_template("punkt.html", p=p, v=v, tage=p["tage"] or tage_auto, tage_auto=tage_auto,
                           eltern=eltern, unter=unter, anzahl=anzahl, regel_text=regel_text,
                           mit_mengen=any(u["menge"] for u in unter))


@app.route("/p/<int:pid>/tage", methods=["POST"])
def tage_setzen(pid):
    punkt_oder_404(pid)
    tage = request.form.get("tage", type=int)
    db().execute("UPDATE punkt SET tage = ? WHERE id = ?", (tage if tage and tage > 0 else None, pid))
    db().commit()
    return redirect(url_for("punkt", pid=pid))


@app.route("/p/<int:pid>/unterpunkte", methods=["POST"])
def unterpunkte_dazu(pid):
    p = punkt_oder_404(pid)
    if p["eltern_id"]:
        abort(400)  # nur eine Ebene
    punkte_anlegen(p["veranstaltung_id"], [(t, []) for t in zeilen(request.form.get("titel"))], pid)
    db().commit()
    return redirect(url_for("punkt", pid=pid) + "#neu")


# ---------------------------------------------------------------- Notizen

@app.route("/v/<int:vid>/notizen", methods=["POST"])
def notiz_dazu(vid):
    veranstaltung_oder_404(vid)
    text = request.form.get("text", "").strip()
    if text:
        db().execute("INSERT INTO notiz (veranstaltung_id, text, angelegt) VALUES (?, ?, ?)",
                     (vid, text, heute().isoformat()))
        db().commit()
    return redirect(url_for("veranstaltung", vid=vid) + "#notizen")


@app.route("/n/<int:nid>", methods=["GET", "POST"])
def notiz(nid):
    n = db().execute("SELECT * FROM notiz WHERE id = ?", (nid,)).fetchone() or abort(404)
    if request.method == "POST":
        text = request.form.get("text", "").strip()
        if request.form.get("loeschen") or not text:
            db().execute("DELETE FROM notiz WHERE id = ?", (nid,))
        else:
            db().execute("UPDATE notiz SET text = ? WHERE id = ?", (text, nid))
        db().commit()
        return redirect(url_for("veranstaltung", vid=n["veranstaltung_id"]) + "#notizen")
    return render_template("notiz.html", n=n, v=veranstaltung_oder_404(n["veranstaltung_id"]))


# ---------------------------------------------------------------- Vorlagen

@app.route("/vorlagen", methods=["GET", "POST"])
def vorlagen():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if name:
            cur = db().execute("INSERT INTO vorlage (name) VALUES (?)", (name,))
            db().commit()
            return redirect(url_for("vorlage", vid=cur.lastrowid))
    liste = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return render_template("vorlagen.html", vorlagen=liste, gliedern=gliedern)


@app.route("/vorlagen/<int:vid>", methods=["GET", "POST"])
def vorlage(vid):
    v = db().execute("SELECT * FROM vorlage WHERE id = ?", (vid,)).fetchone() or abort(404)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM vorlage WHERE id = ?", (vid,))
        else:
            name = request.form.get("name", "").strip() or v["name"]
            db().execute("UPDATE vorlage SET name = ?, punkte = ? WHERE id = ?",
                         (name, vorlagentext(gliedern(request.form.get("punkte"))), vid))
        db().commit()
        return redirect(url_for("vorlagen"))
    return render_template("vorlage.html", v=v)


# ---------------------------------------------------------------- Sendungen aus den Mails

# Betreff einer Versandmail
VERSAND = re.compile(r"versand|versendet|verschickt|unterwegs|sendung|lieferung|zustell|zugestellt|paket|"
                     r"abhol|packstation|shipped|shipping|"
                     r"dispatched|on (its|the) way|tracking|geliefert|delivered", re.I)
# Betreff einer Zustellmail -> Sendung gilt als angekommen
ZUGESTELLT = re.compile(r"(^\W*|:\s*)(zugestellt|geliefert|delivered)\b|wurde\s+(erfolgreich\s+)?(zugestellt|geliefert)|"
                        r"ist\s+zugestellt|(has been|was) delivered|ist angekommen", re.I)
# Status aus dem Betreff – der erste Treffer zählt
STATUS = [
    ("Problem", re.compile(r"nicht\s+(zu)?gestellt|nicht\s+zustellbar|zustellversuch|verz[öo]ger|versp[äa]t|"
                           r"zurück\s+an\s+(den\s+)?absender|unable to deliver|delivery (attempt|exception)|delayed", re.I)),
    ("Zugestellt", ZUGESTELLT),
    ("Abholbereit", re.compile(r"packstation|postfiliale|filiale|paketshop|paket-?shop|abholbereit|zur abholung|"
                               r"abholstation|parcel ?locker|ready for pick ?up", re.I)),
    ("In Zustellung", re.compile(r"(kommt|kommen|wird|werden|zustellung|lieferung|liefern)\s+(\w+\s+){0,3}heute|"
                                 r"heute\s+(\w+\s+){0,2}(zugestellt|geliefert|zustellung|bei dir|bei ihnen)|"
                                 r"in zustellung|zustellfahrzeug|out for delivery|arriving today", re.I)),
    ("Angekündigt", re.compile(r"kommt morgen|morgen\s+(\w+\s+){0,2}(zugestellt|geliefert)|voraussichtlich|angekündigt|"
                               r"zeitfenster|lieferfenster|zustellzeit|arriving (tomorrow|soon)|bald da", re.I)),
    ("Versendet", re.compile(r"versandt|versendet|verschickt|unterwegs|auf dem weg|versandbestätigung|versandbenachrichtigung|"
                             r"versandmitteilung|shipped|"
                             r"dispatched|on (its|the) way", re.I)),
]


def status_aus(betreff):
    return next((name for name, muster in STATUS if muster.search(betreff)), None)
# Text eines Knopfs, hinter dem die Sendungsverfolgung steckt (auch wenn der Shop den Link verpackt)
KNOPF = re.compile(r"(sendung|paket|lieferung|bestellung|order|package|shipment|parcel)\w*\s+(jetzt\s+)?"
                   r"(verfolgen|tracken|track)|track\s+(your\s+|my\s+)?(order|package|shipment|parcel|delivery)|"
                   r"sendungsverfolgung|sendungsstatus|lieferstatus|tracking[- ]?(link|nummer|number)", re.I)
# Links der Versanddienstleister (nur mit Sendungsnummer im Link)
DIENSTLEISTER = re.compile(r"dhl\.(de|com)|deutschepost\.de|dpd\.(de|com)|myhermes\.de|hermesworld|hermes-europe|"
                           r"gls-pakete\.de|gls-group\.(eu|com)|ups\.com|fedex\.com|tnt\.com|postnl|track\.amazon|"
                           r"amazon\.\w+/.*(progress-tracker|ship-?track)|parcellab|17track|parcelsapp|aftership|"
                           r"sendungsverfolgung", re.I)
URL = re.compile(r"https?://[^\s<>\"')\]]+")
# Sendungsnummern im Text
NUMMER_UPS = re.compile(r"\b1Z[0-9A-Z]{16}\b")
NUMMER_DHL = re.compile(r"\b(00340\d{16}|JJD\d{12,24})\b")
NUMMER_MIT_WORT = re.compile(r"(?:sendungs|tracking|paket|verfolgungs)[- ]?(?:nummer|nr\.?|number|id)\s*:?\s*"
                             r"([A-Z0-9]{8,35})\b", re.I)
VERFOLGEN = {  # Dienstleister -> Link zur Sendungsverfolgung
    "dhl": "https://www.dhl.de/de/privatkunden/pakete-empfangen/verfolgen.html?piececode={}",
    "dpd": "https://tracking.dpd.de/status/de_DE/parcel/{}",
    "hermes": "https://www.myhermes.de/empfangen/sendungsverfolgung/sendungsinformation#{}",
    "gls": "https://gls-group.com/DE/de/paketverfolgung?match={}",
    "ups": "https://www.ups.com/track?loc=de_DE&tracknum={}",
}
VERFOLGEN_SONST = "https://t.17track.net/de#nums={}"


class MailHtml(HTMLParser):
    """Sammelt aus dem HTML einer Mail die Links (mit Knopftext) und den reinen Text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.text, self._href, self._knopf, self._weg = [], [], None, [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("style", "script", "head"):
            self._weg += 1
        elif tag == "a":
            self._href, self._knopf = a.get("href") or "", []
        elif tag == "img" and self._href is not None:
            self._knopf.append(" " + (a.get("alt") or ""))
        elif tag in ("br", "p", "div", "tr", "td", "li"):
            self.text.append("\n")
        else:
            self.text.append(" ")

    def handle_endtag(self, tag):
        self.text.append(" ")
        if tag in ("style", "script", "head"):
            self._weg = max(self._weg - 1, 0)
        elif tag == "a" and self._href is not None:
            self.links.append((self._href.strip(), " ".join("".join(self._knopf).split())))
            self._href = None

    def handle_data(self, data):
        if self._weg:
            return
        self.text.append(data)
        if self._href is not None:
            self._knopf.append(data)


def nummer_aus_link(link):
    """Sendungsnummer aus einem Tracking-Link: Wert bzw. Pfadteil aus 10–35 Zeichen mit mindestens 6 Ziffern."""
    teile = urlsplit(link)
    kandidaten = [w for _, w in parse_qsl(teile.query)] + unquote(teile.path).split("/") + [unquote(teile.fragment)]
    for k in kandidaten:
        for wert in re.split(r"[,;=\s#]", k):
            if re.fullmatch(r"[A-Za-z0-9]{10,35}", wert) and sum(c.isdigit() for c in wert) >= 6:
                return wert.upper()
    return None


def nummer_aus_text(text):
    """(Nummer, Link) aus dem Mailtext, oder (None, None)."""
    if m := NUMMER_UPS.search(text):
        return m[0], VERFOLGEN["ups"].format(m[0])
    if m := NUMMER_DHL.search(text):
        return m[0], VERFOLGEN["dhl"].format(m[0])
    for m in NUMMER_MIT_WORT.finditer(text):
        nummer = m[1].upper()
        if sum(c.isdigit() for c in nummer) < 6:
            continue
        klein = text.lower()
        dienst = next((d for d in VERFOLGEN if re.search(rf"\b{d}\b", klein)), None)
        return nummer, (VERFOLGEN[dienst] if dienst else VERFOLGEN_SONST).format(nummer)
    return None, None


NUMMER_DPD = re.compile(r"\b0\d{13}\b")


def alle_nummern(links, text, versand):
    """Alle Sendungsnummern einer Mail: aus Tracking-Links und, bei Versandmails, aus dem Text."""
    nummern = {nummer_aus_link(h) for h, k in links if DIENSTLEISTER.search(h) or (versand and KNOPF.search(k))}
    if versand:
        nummern |= set(NUMMER_UPS.findall(text)) | {m[0] for m in NUMMER_DHL.finditer(text)}
        nummern |= {m[1].upper() for m in NUMMER_MIT_WORT.finditer(text) if sum(c.isdigit() for c in m[1]) >= 6}
        if re.search(r"\bdpd\b", text, re.I):
            nummern |= set(NUMMER_DPD.findall(text))
    return {n.upper() for n in nummern if n}


def mailteile(msg):
    """(HTML, Text) einer Mail, ohne Anhänge."""
    html, text = [], []
    for teil in msg.walk():
        if teil.is_multipart() or teil.is_attachment():
            continue
        art = teil.get_content_type()
        if art not in ("text/html", "text/plain"):
            continue
        try:
            inhalt = teil.get_content()
        except (LookupError, ValueError):  # unbekannter Zeichensatz
            inhalt = (teil.get_payload(decode=True) or b"").decode("utf-8", "replace")
        (html if art == "text/html" else text).append(inhalt)
    return "\n".join(html), "\n".join(text)


def sendung_aus_mail(msg):
    """Versandmail -> dict mit Shop, Link, Nummer …; alle anderen Mails -> None."""
    betreff = " ".join(str(msg["subject"] or "").split())
    html, text = mailteile(msg)
    leser = MailHtml()
    if html:
        leser.feed(html)
    links = leser.links + [(u, "") for u in URL.findall(text)]
    links = [(h, k) for h, k in links if h.lower().startswith(("http://", "https://"))]
    text = text or "".join(leser.text)
    versand = bool(VERSAND.search(betreff))
    status = status_aus(betreff) if versand else None

    link = next((h for h, k in links if versand and KNOPF.search(k)), None)
    if not link:
        link = next((h for h, _ in links if DIENSTLEISTER.search(h) and nummer_aus_link(h)), None)
    nummer = nummer_aus_link(link) if link else None
    if versand and not nummer:
        nummer, link_aus_text = nummer_aus_text(text)
        link = link or link_aus_text
    nummern = alle_nummern(links, text, versand) | ({nummer} if nummer else set())
    if not link and status in (None, "Versendet"):
        return None  # ohne Link zählt nur eine Statusmail (wird dann einer bekannten Sendung zugeordnet)

    name, adresse = email.utils.parseaddr(str(msg["from"] or ""))
    try:
        zeit = email.utils.parsedate_to_datetime(str(msg["date"])).astimezone(ZoneInfo("Europe/Berlin"))
    except (TypeError, ValueError):
        zeit = datetime.now(ZoneInfo("Europe/Berlin"))
    return {"shop": titel_aus(name.strip(" \"'") or adresse.split("@")[-1] or "Unbekannt", betreff), "absender": adresse.lower(),
            "betreff": betreff, "link": link, "nummer": nummer, "datum": zeit.date().isoformat(),
            "zeit": zeit.strftime("%Y-%m-%d %H:%M"), "status": status, "nummern": nummern,
            "message_id": str(msg["message-id"] or "").strip() or None}


BESTELLNR = re.compile(r"(?:bestell|order|auftrag)\w*\s*(?:nr\.?|nummer|number|no\.?|#)?\s*:?\s*#?\s*([A-Z0-9][A-Z0-9-]{3,})", re.I)


def schluessel(betreff):
    """Woran man Mails zur selben Bestellung im Betreff erkennt: Bestellnummer, sonst der Text nach dem
    Status-Präfix ('Versendet: „Acer SD Kartenleser…“' -> 'acersdkartenleser')."""
    for m in BESTELLNR.finditer(betreff or ""):
        if any(c.isdigit() for c in m[1]):
            return "nr:" + m[1].upper()
    if m := re.match(r"^[^:„\"]{2,40}:\s*(.+)$", betreff or ""):
        rest = re.sub(r"\W+", "", m[1].lower())
        if len(rest) >= 8:
            return "text:" + rest
    return None


def nachfolger_von(absender, betreff, nummer, vor_id=None):
    """Sendung, zu der eine Statusmail (kommt heute, zugestellt …) ohne passende Nummer gehört:
    1. die einzige Sendung vom selben Absender mit derselben Bestellnummer bzw. demselben Artikel im Betreff,
    2. sonst die einzige offene Sendung vom selben Absender."""
    if "@" not in (absender or ""):
        return None
    # gleiche Domain reicht: Amazon schickt z. B. „Versendet“ und „In Zustellung“ von verschiedenen Adressen
    seit = (heute() - timedelta(days=60)).isoformat()
    sql, werte = "SELECT * FROM sendung WHERE absender LIKE ? AND datum >= ?", ["%@" + absender.split("@")[-1], seit]
    if vor_id:
        sql, werte = sql + " AND id < ?", werte + [vor_id]
    alle = db().execute(sql, werte).fetchall()
    if k := schluessel(betreff):
        treffer = [a for a in alle if k in {schluessel(b["betreff"]) for b in db().execute(
            "SELECT betreff FROM sendung_mail WHERE sendung_id = ? UNION SELECT ?", (a["id"], a["betreff"]))}]
        if len(treffer) == 1:
            return treffer[0]
        if treffer:
            return None  # mehrdeutig
    offen = [a for a in alle if not a["angekommen"] and (nummer is None or a["nummer"] is None)]
    return offen[0] if len(offen) == 1 else None


PAKETDIENST = re.compile(r"^\W*(dhl|dpd|hermes|gls|ups|fedex|deutsche post|post|go!|paket)\b", re.I)
VERSENDER = [  # Wer verschickt? aus dem Betreff, z. B. bei Mails vom Paketdienst
    re.compile(r"\bIhre?\s+(.{2,40}?)\s+Sendung\s+(ist|kommt|wird|wurde|liegt)", re.I),
    re.compile(r"\b(?:Sendung|Paket|Lieferung)\s+von\s+(.{2,40}?)(?:\s+(?:ist|kommt|wird|wurde|liegt)\b|\s*[:–-]|$)", re.I),
    re.compile(r"\bBestellung\s+\S+\s+von\s+(.{2,40}?)\s*:", re.I),
]


def titel_aus(shop, betreff):
    """Überschrift einer Sendung: der Versender aus dem Betreff (z. B. 'Ihre BerryBase GmbH Sendung ist unterwegs'),
    sonst der Absendername ohne Sonderzeichen. Selbst eingetragene Überschriften bleiben (titel_fest)."""
    for muster in VERSENDER:
        if (m := muster.search(betreff or "")) and not PAKETDIENST.match(m[1]):
            return m[1].strip(" .,„“\"'")
    return re.sub(r"[^\w\s.&,+'()-]", "", shop or "").strip() or shop or "Sendung"


def sendung_finden(s):
    """Bekannte Sendung zu einer Mail: gleiche Sendungsnummer oder gleicher Link, bei Statusmails sonst nachfolger_von()."""
    alt = db().execute("SELECT * FROM sendung WHERE (nummer = ? AND nummer IS NOT NULL) OR (link = ? AND link IS NOT NULL)",
                       (s["nummer"], s["link"])).fetchone()
    for n in sorted(s.get("nummern") or ()):
        alt = alt or db().execute("SELECT s.* FROM sendung s WHERE s.nummer = ? OR s.id IN "
                                  "(SELECT sendung_id FROM sendung_nummer WHERE nummer = ?) ORDER BY s.id", (n, n)).fetchone()
    if alt or s["status"] in (None, "Versendet"):
        return alt
    return nachfolger_von(s["absender"], s["betreff"], s["nummer"])


def status_uebernehmen(alt, nummer, status, zeit):
    """Nummer/Status einer zugeordneten Mail in die Sendung übernehmen (neuerer Status gewinnt, Zugestellt bleibt)."""
    if nummer and not alt["nummer"]:
        db().execute("UPDATE sendung SET nummer = ? WHERE id = ?", (nummer, alt["id"]))
    if status and alt["status"] != "Zugestellt" and zeit >= (alt["status_zeit"] or ""):
        db().execute("UPDATE sendung SET status = ?, status_zeit = ? WHERE id = ?", (status, zeit, alt["id"]))
    if status == "Zugestellt" and not alt["angekommen"]:
        db().execute("UPDATE sendung SET angekommen = ? WHERE id = ?", (zeit[:10], alt["id"]))


def sendung_speichern(s):
    """Mail einer bekannten Sendung zuordnen (Verlauf + Status) oder neue Sendung anlegen.
    Gibt True zurück, wenn eine neue Sendung dazugekommen ist."""
    if s["datum"] < MAIL_AB.isoformat():
        return False
    if db().execute("SELECT 1 FROM absender_ignoriert WHERE adresse = ?", (s["absender"],)).fetchone():
        return False
    alt = sendung_finden(s)
    if alt:
        sid, neu = alt["id"], False
        status_uebernehmen(alt, s["nummer"], s["status"], s["zeit"])
    else:
        if not s["link"] or s["status"] == "Zugestellt":
            return False  # Statusmail zu einer Sendung, die wir nicht kennen
        cur = db().execute(
            "INSERT OR IGNORE INTO sendung (shop, absender, betreff, link, nummer, datum, message_id, status, status_zeit)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (s["shop"], s["absender"], s["betreff"], s["link"], s["nummer"], s["datum"], s["message_id"],
             s["status"] or "Versendet", s["zeit"]))
        if not cur.rowcount:
            return False
        sid, neu = cur.lastrowid, True
    mail_anhaengen(sid, s)
    return neu


def mail_anhaengen(sid, s):
    """Mail in den Verlauf der Sendung, ihre Nummern merken."""
    db().execute("INSERT OR IGNORE INTO sendung_mail (sendung_id, zeit, status, betreff, message_id) VALUES (?, ?, ?, ?, ?)",
                 (sid, s["zeit"], s["status"], s["betreff"], s["message_id"]))
    for n in s.get("nummern") or ():
        db().execute("INSERT OR IGNORE INTO sendung_nummer (sendung_id, nummer) VALUES (?, ?)", (sid, n))


def sendung_zu_mail(message_id):
    """Die Sendung, in der diese Mail schon steckt."""
    if not message_id:
        return None
    return db().execute("SELECT * FROM sendung WHERE message_id = ? OR id IN "
                        "(SELECT sendung_id FROM sendung_mail WHERE message_id = ?)", (message_id, message_id)).fetchone()


def sendungen_zusammenfuehren():
    """Einträge, die aus einer Statusmail entstanden sind (z. B. 'In Zustellung: …'), in die passende ältere
    Sendung verschieben – räumt auch Doppelte auf, die vor dieser Zuordnung entstanden sind. Gibt die Anzahl zurück."""
    anzahl = 0
    for t in db().execute("SELECT id, shop, betreff FROM sendung WHERE titel_fest = 0").fetchall():
        if (neu := titel_aus(t["shop"], t["betreff"])) != t["shop"]:
            db().execute("UPDATE sendung SET shop = ? WHERE id = ?", (neu, t["id"]))
    for b in db().execute("SELECT * FROM sendung WHERE message_id IS NOT NULL ORDER BY id DESC").fetchall():
        if status_aus(b["betreff"]) in (None, "Versendet"):
            continue
        ziel = nachfolger_von(b["absender"], b["betreff"], b["nummer"], vor_id=b["id"])
        if ziel:
            zusammenlegen(b, ziel)
            anzahl += 1
    # gleiche Sendungsnummer in zwei Einträgen (z. B. Shop-Mail und Mail vom Paketdienst) -> in den älteren
    while paar := db().execute(
            "SELECT a.sendung_id ziel, b.sendung_id weg FROM sendung_nummer a JOIN sendung_nummer b "
            "ON a.nummer = b.nummer AND a.sendung_id < b.sendung_id LIMIT 1").fetchone():
        zusammenlegen(db().execute("SELECT * FROM sendung WHERE id = ?", (paar["weg"],)).fetchone(),
                      db().execute("SELECT * FROM sendung WHERE id = ?", (paar["ziel"],)).fetchone())
        anzahl += 1
    return anzahl


def zusammenlegen(b, ziel):
    """Sendung b in ziel aufgehen lassen (Verlauf, Nummern, Status, Tracking-Link des Paketdienstes)."""
    db().execute("UPDATE sendung_mail SET sendung_id = ? WHERE sendung_id = ?", (ziel["id"], b["id"]))
    db().execute("UPDATE OR IGNORE sendung_nummer SET sendung_id = ? WHERE sendung_id = ?", (ziel["id"], b["id"]))
    status_uebernehmen(ziel, b["nummer"], b["status"], b["status_zeit"] or "")
    if b["angekommen"] and not ziel["angekommen"]:
        db().execute("UPDATE sendung SET angekommen = ? WHERE id = ?", (b["angekommen"], ziel["id"]))
    if b["titel_fest"] and not ziel["titel_fest"] or \
            not ziel["titel_fest"] and PAKETDIENST.match(ziel["shop"]) and not PAKETDIENST.match(b["shop"]):
        db().execute("UPDATE sendung SET shop = ?, titel_fest = ? WHERE id = ?", (b["shop"], b["titel_fest"], ziel["id"]))
    if DIENSTLEISTER.search(b["link"] or "") and not DIENSTLEISTER.search(ziel["link"] or ""):
        db().execute("UPDATE sendung SET link = ? WHERE id = ?", (b["link"], ziel["id"]))
    db().execute("DELETE FROM sendung WHERE id = ?", (b["id"],))


def stand_lesen(schluessel):
    r = db().execute("SELECT wert FROM stand WHERE schluessel = ?", (schluessel,)).fetchone()
    return r["wert"] if r else None


def stand_setzen(schluessel, wert):
    db().execute("INSERT INTO stand (schluessel, wert) VALUES (?, ?) ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert",
                 (schluessel, wert))


MONATE_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def mails_abrufen(zeitlimit=None):
    """Liest neue Mails im Posteingang (nur lesen, nichts wird als gelesen markiert) und speichert Sendungen.
    Gibt die Zahl neuer Sendungen zurück; Fehler landen in stand.mail_fehler."""
    if not MAIL_USER or not MAIL_PASSWORT:
        raise RuntimeError("MAIL_USER/MAIL_PASSWORT fehlen")
    neu = 0
    try:
        with imaplib.IMAP4_SSL(MAIL_SERVER, 993, timeout=30) as imap:
            imap.login(MAIL_USER, MAIL_PASSWORT)
            # Sendungen aus Mails vor MAIL_AB (z. B. vom ersten Abruf mit altem Zeitraum) weg
            db().execute("DELETE FROM sendung WHERE message_id IS NOT NULL AND datum < ?", (MAIL_AB.isoformat(),))
            imap.select("INBOX", readonly=True)
            gueltig = (imap.response("UIDVALIDITY")[1][0] or b"").decode()
            letzte = int(stand_lesen("mail_uid") or 0) if stand_lesen("mail_uidvalidity") == gueltig else 0
            if letzte:
                _, daten = imap.uid("SEARCH", None, f"UID {letzte + 1}:*")
            else:  # erster Abruf: alles ab MAIL_AB (dann ist nichts nachzuholen)
                stand_setzen("nummern_nachgeholt", "1")
                d = MAIL_AB
                _, daten = imap.uid("SEARCH", None, f"SINCE {d.day:02d}-{MONATE_EN[d.month - 1]}-{d.year}")
            uids = sorted(int(u) for u in (daten[0] or b"").split() if int(u) > letzte)
            if letzte and stand_lesen("nummern_nachgeholt") != "1":
                d = MAIL_AB
                _, alt = imap.uid("SEARCH", None, f"SINCE {d.day:02d}-{MONATE_EN[d.month - 1]}-{d.year}")
                ab = int(stand_lesen("nachhol_uid") or 0)
                start, fertig = time.monotonic(), True
                for uid in sorted(int(u) for u in (alt[0] or b"").split() if ab < int(u) <= letzte):
                    if zeitlimit and time.monotonic() - start > zeitlimit:
                        fertig = False  # Rest beim nächsten Abruf
                        break
                    _, teile = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
                    roh = next((t[1] for t in teile if isinstance(t, tuple)), None)
                    try:
                        s = roh and sendung_aus_mail(email.message_from_bytes(roh, policy=email.policy.default))
                        if s and (vorhanden := sendung_zu_mail(s["message_id"])):
                            status_uebernehmen(vorhanden, s["nummer"], s["status"], s["zeit"])
                            mail_anhaengen(vorhanden["id"], s)
                    except Exception as fehler:
                        print(f"Mail {uid} übersprungen: {fehler}")
                    stand_setzen("nachhol_uid", str(uid))
                    db().commit()
                stand_setzen("nummern_nachgeholt", "1" if fertig else "")
                db().commit()
            for uid in uids:
                _, teile = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
                roh = next((t[1] for t in teile if isinstance(t, tuple)), None)
                if roh:
                    try:
                        s = sendung_aus_mail(email.message_from_bytes(roh, policy=email.policy.default))
                        neu += bool(s and sendung_speichern(s))
                    except Exception as fehler:  # eine kaputte Mail soll den Rest nicht aufhalten
                        print(f"Mail {uid} übersprungen: {fehler}")
                stand_setzen("mail_uid", str(uid))
                db().commit()
            stand_setzen("mail_uidvalidity", gueltig)
        stand_setzen("mail_zusammengefuehrt", str(sendungen_zusammenfuehren()))
        stand_setzen("mail_fehler", "")
    except (imaplib.IMAP4.error, OSError) as fehler:
        stand_setzen("mail_fehler", str(fehler) or fehler.__class__.__name__)
        raise
    finally:
        stand_setzen("mail_abruf", datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M"))
        db().commit()
    return neu


def sendung_oder_404(sid):
    return db().execute("SELECT * FROM sendung WHERE id = ?", (sid,)).fetchone() or abort(404)


@app.route("/sendungen", methods=["GET", "POST"])
def sendungen():
    if request.method == "POST":  # von Hand eintragen
        link = request.form.get("link", "").strip()
        if link.lower().startswith(("http://", "https://")):
            db().execute("INSERT INTO sendung (shop, link, nummer, datum, titel_fest) VALUES (?, ?, ?, ?, 1)",
                         (request.form.get("shop", "").strip() or urlsplit(link).hostname or "Sendung", link,
                          nummer_aus_link(link), heute().isoformat()))
            db().commit()
        return redirect(url_for("sendungen"))
    offen = db().execute("SELECT * FROM sendung WHERE angekommen IS NULL ORDER BY datum DESC, id DESC").fetchall()
    da = db().execute("SELECT * FROM sendung WHERE angekommen IS NOT NULL ORDER BY angekommen DESC, id DESC LIMIT 50").fetchall()
    return render_template("sendungen.html", offen=offen, da=da, eingerichtet=bool(MAIL_USER and MAIL_PASSWORT),
                           abruf=stand_lesen("mail_abruf"), fehler=stand_lesen("mail_fehler"),
                           meldung=request.args.get("meldung"))


@app.route("/sendungen/abrufen", methods=["POST"])
def sendungen_abrufen():
    try:
        neu = mails_abrufen(zeitlimit=40)
        zusammen = int(stand_lesen("mail_zusammengefuehrt") or 0)
        meldung = f"Abgerufen: {neu} neue Sendung{'en' if neu != 1 else ''}" + \
            (f", {zusammen} doppelte zusammengeführt." if zusammen else ".") + \
            (" Ältere Mails werden noch nachgelesen – gleich nochmal tippen." if stand_lesen("nummern_nachgeholt") != "1" else "")
    except Exception as fehler:
        meldung = f"Abruf fehlgeschlagen: {fehler}"
    return redirect(url_for("sendungen", meldung=meldung))


@app.route("/s/<int:sid>/haken", methods=["POST"])
def sendung_haken(sid):
    s = sendung_oder_404(sid)
    db().execute("UPDATE sendung SET angekommen = ? WHERE id = ?", (None if s["angekommen"] else heute().isoformat(), sid))
    db().commit()
    if request.headers.get("X-Leise"):
        return "", 204
    return redirect(url_for("sendungen"))


@app.route("/s/<int:sid>", methods=["GET", "POST"])
def sendung(sid):
    s = sendung_oder_404(sid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM sendung WHERE id = ?", (sid,))
        elif request.form.get("ignorieren") and s["absender"]:
            db().execute("INSERT OR IGNORE INTO absender_ignoriert (adresse) VALUES (?)", (s["absender"],))
            db().execute("DELETE FROM sendung WHERE absender = ?", (s["absender"],))
        else:
            link = request.form.get("link", "").strip()
            titel = request.form.get("shop", "").strip() or s["shop"]
            db().execute("UPDATE sendung SET shop = ?, titel_fest = ?, link = ? WHERE id = ?",
                         (titel, 1 if titel != s["shop"] else s["titel_fest"],
                          link if link.lower().startswith(("http://", "https://")) else s["link"], sid))
        db().commit()
        return redirect(url_for("sendungen"))
    mails = db().execute("SELECT * FROM sendung_mail WHERE sendung_id = ? ORDER BY zeit DESC, id DESC", (sid,)).fetchall()
    return render_template("sendung.html", s=s, mails=mails)


# ---------------------------------------------------------------- Ausflüge

PAUSE_MONATE = 3        # nach einem Besuch so lange nicht vorschlagen
ANZAHL_VORSCHLAEGE = 5
KATEGORIEN = ["Tiere", "Natur & Draußen", "Spielen", "Café & Kuchen", "Museum & Entdecken", "Einkaufen", "Baden",
              "Freizeitpark", "Saisonal"]
DAUER = {"kurz": "1–2 Std.", "halb": "halber Tag", "tag": "ganzer Tag"}
WETTER = {"draussen": "draußen", "drinnen": "drinnen", "beides": "drinnen & draußen"}
PARKEN = {"direkt": "direkt dran", "kurz": "kurzer Fußweg", "weit": "weiter Fußweg", "?": "?"}
JA_NEIN = ("ja", "nein", "?")
MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember"]
AUSFLUG_FELDER = ("name", "kategorie", "ort", "adresse", "fahrzeit", "dauer", "wetter", "hund", "karte", "parken",
                  "parken_info", "kosten", "saison", "link", "notiz")
AUSFLUG_SQL = """SELECT a.*, (SELECT MAX(b.datum) FROM besuch b WHERE b.ausflug_id = a.id) AS letzter,
    (SELECT COUNT(*) FROM besuch b WHERE b.ausflug_id = a.id) AS besuche FROM ausflug a"""
SAISON = re.compile(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*")


def in_saison(saison, monat):
    """'4-10' = April bis Oktober, '11-2' über den Jahreswechsel, leer = ganzjährig."""
    m = SAISON.fullmatch(saison or "")
    if not m:
        return True
    von, bis = int(m[1]), int(m[2])
    return von <= monat <= bis if von <= bis else (monat >= von or monat <= bis)


@app.template_filter("saison")
def saison_text(saison):
    m = SAISON.fullmatch(saison or "")
    if m and 1 <= int(m[1]) <= 12 and 1 <= int(m[2]) <= 12:
        return f"{MONATE[int(m[1]) - 1]} bis {MONATE[int(m[2]) - 1]}"
    return (saison or "").strip() or "ganzjährig"


def wieder_ab(letzter):
    """Ab wann ein besuchtes Ziel wieder vorgeschlagen wird."""
    return plus_monate(date.fromisoformat(letzter), PAUSE_MONATE) if letzter else None


def ausflug_status(a, tag=None):
    """'' = wird vorgeschlagen, sonst 'aus', 'pause' (kürzlich da gewesen) oder 'saison' (gerade zu)."""
    tag = tag or heute()
    if a["aus"]:
        return "aus"
    ab = wieder_ab(a["letzter"])
    if ab and ab > tag:
        return "pause"
    return "" if in_saison(a["saison"], tag.month) else "saison"


def ausflug_filter(args):
    return {"hund": bool(args.get("hund")), "drinnen": bool(args.get("drinnen")),
            "dauer": args.get("dauer") if args.get("dauer") in DAUER else "",
            "fahrzeit": args.get("fahrzeit", type=int) or 0}


def vorschlaege(alle, f, runde):
    """Bis zu fünf passende Ziele, möglichst aus verschiedenen Kategorien. Am selben Tag mit denselben Filtern
    bleibt die Auswahl gleich; 'Andere Vorschläge' blättert weiter."""
    tag = heute()
    passend = [a for a in alle if not ausflug_status(a, tag)
               and not (f["hund"] and a["hund"] == "nein")
               and not (f["drinnen"] and a["wetter"] == "draussen")
               and not (f["dauer"] and a["dauer"] != f["dauer"])
               and not (f["fahrzeit"] and (a["fahrzeit"] or 999) > f["fahrzeit"])]
    random.Random(tag.toordinal()).shuffle(passend)
    erste, rest, gesehen = [], [], set()
    for a in passend:
        (rest if a["kategorie"] in gesehen else erste).append(a)
        gesehen.add(a["kategorie"])
    reihe = erste + rest
    if len(reihe) <= ANZAHL_VORSCHLAEGE:
        return reihe, len(reihe)
    start = runde * ANZAHL_VORSCHLAEGE % len(reihe)  # jede Runde die nächsten fünf, am Ende von vorn
    return (reihe + reihe)[start:start + ANZAHL_VORSCHLAEGE], len(reihe)


def ausflug_oder_404(aid):
    return db().execute(AUSFLUG_SQL + " WHERE a.id = ?", (aid,)).fetchone() or abort(404)


def besuch_eintragen(aid, tag_, notiz=""):
    """Besuch speichern – pro Ziel und Tag nur einmal."""
    if db().execute("SELECT 1 FROM ausflug WHERE id = ?", (aid,)).fetchone() and not db().execute(
            "SELECT 1 FROM besuch WHERE ausflug_id = ? AND datum = ?", (aid, tag_)).fetchone():
        db().execute("INSERT INTO besuch (ausflug_id, datum, notiz) VALUES (?, ?, ?)", (aid, tag_, notiz))
        db().execute("UPDATE ausflug SET gemerkt = 0 WHERE id = ?", (aid,))  # waren wir -> von der Merkliste


def ausflug_notiz(a):
    """Das Wichtigste für unterwegs, als Notiz der eingeplanten Veranstaltung."""
    teile = [a["adresse"] or a["ort"],
             f"Parken: {PARKEN.get(a['parken'], '?')}" + (f" – {a['parken_info']}" if a["parken_info"] else ""),
             f"Kartenzahlung: {a['karte']}" + ("" if a["karte"] == "ja" else " – Bargeld mitnehmen"),
             f"Hund: {a['hund']}", a["kosten"], a["link"]]
    return "\n".join(t for t in teile if t)


@app.route("/ausfluege")
def ausfluege():
    f = ausflug_filter(request.args)
    runde = request.args.get("runde", 0, type=int)
    alle = db().execute(AUSFLUG_SQL).fetchall()
    liste, passend = vorschlaege(alle, f, runde)
    weiter = {k: v for k, v in request.args.items() if k != "runde"}
    merkliste = sorted((a for a in alle if a["gemerkt"]), key=lambda a: a["name"].casefold())
    return render_template("ausfluege.html", liste=liste, passend=passend, f=f, runde=runde, weiter=weiter,
                           merkliste=merkliste, status=ausflug_status,
                           gesamt=len(alle), pausiert=sum(1 for a in alle if ausflug_status(a) == "pause"))


@app.route("/ausfluege/alle", methods=["GET", "POST"])
def ausfluege_alle():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if name:
            cur = db().execute("INSERT INTO ausflug (name, angelegt) VALUES (?, ?)", (name, heute().isoformat()))
            db().commit()
            return redirect(url_for("ausflug", aid=cur.lastrowid, neu=1))
        return redirect(url_for("ausfluege_alle"))
    gruppen = {}
    for a in db().execute(AUSFLUG_SQL + " ORDER BY a.name COLLATE NOCASE").fetchall():
        gruppen.setdefault(a["kategorie"] or "Sonstiges", []).append(a)
    reihenfolge = sorted(gruppen, key=lambda k: (KATEGORIEN.index(k) if k in KATEGORIEN else 99, k))
    return render_template("ausfluege_alle.html", gruppen=gruppen, reihenfolge=reihenfolge, status=ausflug_status,
                           wieder_ab=wieder_ab)


@app.route("/a/<int:aid>", methods=["GET", "POST"])
def ausflug(aid):
    a = ausflug_oder_404(aid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM ausflug WHERE id = ?", (aid,))
            db().commit()
            return redirect(url_for("ausfluege_alle"))
        w = {feld: request.form.get(feld, "").strip() for feld in AUSFLUG_FELDER}
        w["name"] = w["name"] or a["name"]
        w["fahrzeit"] = int(w["fahrzeit"]) if w["fahrzeit"].isdigit() else None
        for feld, erlaubt in (("dauer", ("", *DAUER)), ("wetter", ("", *WETTER)), ("hund", JA_NEIN),
                              ("karte", JA_NEIN), ("parken", tuple(PARKEN))):
            if w[feld] not in erlaubt:
                w[feld] = a[feld]
        if w["link"] and not w["link"].lower().startswith(("http://", "https://")):
            w["link"] = "https://" + w["link"]
        db().execute(f"UPDATE ausflug SET {', '.join(feld + ' = ?' for feld in AUSFLUG_FELDER)} WHERE id = ?",
                     (*[w[feld] for feld in AUSFLUG_FELDER], aid))
        db().commit()
        return redirect(url_for("ausflug", aid=aid))
    besuche = db().execute("SELECT * FROM besuch WHERE ausflug_id = ? ORDER BY datum DESC, id DESC", (aid,)).fetchall()
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return render_template("ausflug.html", a=a, besuche=besuche, vorlagen=vorlagen, status=ausflug_status(a),
                           wieder=wieder_ab(a["letzter"]), heute=heute().isoformat(),
                           besucht=request.args.get("besucht"), neu=request.args.get("neu"))


@app.route("/a/<int:aid>/besuch", methods=["POST"])
def besuch_dazu(aid):
    ausflug_oder_404(aid)
    tag_ = iso_datum(request.form.get("datum")) or heute().isoformat()
    besuch_eintragen(aid, min(tag_, heute().isoformat()), request.form.get("notiz", "").strip())
    db().commit()
    return redirect(url_for("ausflug", aid=aid, besucht=1))


@app.route("/b/<int:bid>/loeschen", methods=["POST"])
def besuch_loeschen(bid):
    b = db().execute("SELECT * FROM besuch WHERE id = ?", (bid,)).fetchone() or abort(404)
    db().execute("DELETE FROM besuch WHERE id = ?", (bid,))
    db().commit()
    return redirect(url_for("ausflug", aid=b["ausflug_id"]) + "#besuche")


@app.route("/a/<int:aid>/merken", methods=["POST"])
def ausflug_merken(aid):
    a = ausflug_oder_404(aid)
    db().execute("UPDATE ausflug SET gemerkt = ? WHERE id = ?", (0 if a["gemerkt"] else 1, aid))
    db().commit()
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/") and not ziel.startswith("//") else url_for("ausflug", aid=aid))


@app.route("/a/<int:aid>/aus", methods=["POST"])
def ausflug_aus(aid):
    a = ausflug_oder_404(aid)
    db().execute("UPDATE ausflug SET aus = ? WHERE id = ?", (0 if a["aus"] else 1, aid))
    db().commit()
    return redirect(url_for("ausflug", aid=aid))


@app.route("/a/<int:aid>/einplanen", methods=["POST"])
def einplanen(aid):
    """Legt eine Veranstaltung an; wird sie nach dem Termin abgeschlossen, zählt das als Besuch."""
    a = ausflug_oder_404(aid)
    tag_ = iso_datum(request.form.get("datum"))
    if not tag_:
        return redirect(url_for("ausflug", aid=aid))
    cur = db().execute("INSERT INTO veranstaltung (titel, notiz, angelegt, datum, ausflug_id) VALUES (?, ?, ?, ?, ?)",
                       (f"Ausflug: {a['name']}", ausflug_notiz(a), heute().isoformat(), tag_, aid))
    punkte_anlegen(cur.lastrowid, vorlage_punkte(request.form.get("vorlage", type=int)))
    if a["karte"] != "ja":
        punkte_anlegen(cur.lastrowid, [("Bargeld einstecken", [])])
    db().commit()
    return redirect(url_for("veranstaltung", vid=cur.lastrowid))


# ---------------------------------------------------------------- Events (Termine aus dem Umkreis)

EVENT_FELDER = ("titel", "datum", "bis", "zeit", "ort", "plz", "adresse", "minuten", "kategorie", "link", "text")
DAUERLAEUFER = 14          # Tage: was länger geht, steht am Ende der Seite und nicht in der Wochenübersicht
SEITE_GUELTIG = 7          # Tage, die eine Detailseite zwischengespeichert wird
EVENT_ZEITRAUM = {"we": "dieses Wochenende", "4w": "nächste 4 Wochen", "": "alle"}
SPERRE = 6 * 60            # Sekunden ohne Lebenszeichen, nach denen ein abgebrochener Abruf nicht mehr blockiert


class Seitenspeicher:
    """Zwischenspeicher für Detailseiten in der Datenbank (gleichmäßig verteilt abgelaufen)."""

    def lesen(self, url):
        z = db().execute("SELECT * FROM event_seite WHERE url = ?", (url,)).fetchone()
        if not z or (heute() - date.fromisoformat(z["geholt"])).days >= SEITE_GUELTIG:
            return None
        return json.loads(z["daten"])

    def schreiben(self, url, daten):
        # Beim allerersten Abruf Alter verteilen, damit nicht jede Woche alle Seiten am selben Tag fällig sind
        neu = not db().execute("SELECT 1 FROM event_seite WHERE url = ?", (url,)).fetchone()
        tag_ = heute() - timedelta(days=random.randrange(SEITE_GUELTIG) if neu else 0)
        db().execute("INSERT OR REPLACE INTO event_seite (url, geholt, daten) VALUES (?, ?, ?)",
                     (url, tag_.isoformat(), json.dumps(daten, ensure_ascii=False)))
        lebenszeichen()
        db().commit()


def events_status():
    return json.loads(stand_lesen("events_status") or "{}")


def events_laeuft():
    """Läuft gerade ein Abruf? Gemerkt sind letztes Lebenszeichen und Prozessnummer."""
    seit, _, pid = (stand_lesen("events_laeuft") or "0").partition(" ")
    if not float(seit) or time.time() - float(seit) >= SPERRE:
        return False
    try:
        os.kill(int(pid or 0), 0)  # Signal 0 fragt nur, ob es den Prozess noch gibt (z. B. nach einem Update nicht mehr)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def lebenszeichen():
    stand_setzen("events_laeuft", f"{time.time()} {os.getpid()}")


def events_speichern(name, liste):
    """Termine einer Quelle abgleichen: neue dazu, bekannte aktualisieren, verschwundene (abgesagte) weg –
    außer sie sind gemerkt oder eingeplant. Was eine andere Quelle schon hat, kommt nicht doppelt."""
    andere = [dict(r) for r in db().execute("SELECT * FROM event WHERE quelle != ?", (name,))]
    bekannt = [dict(r) for r in db().execute("SELECT * FROM event WHERE quelle = ?", (name,))]
    da = {e["schluessel"] for e in bekannt}

    def stelle(e):
        return quellen.worte(e["titel"]), quellen.norm(e["ort"]), quellen.worte(e["adresse"] or "")
    gesehen, genommen, neu = set(), [], 0
    for t in liste:
        schluessel = "|".join((quellen.worte(t["titel"]), t["datum"], quellen.norm(t["ort"]), quellen.worte(t["adresse"])))
        if schluessel not in da and any(quellen.gleiche(t, a) for a in andere):
            continue
        if any(t["datum"] == a["datum"] and t["zeit"] == a["zeit"] and quellen.gleiche(t, a) and (
                not t["adresse"] or not a["adresse"] or t["adresse"] == a["adresse"]) for a in genommen):
            continue  # derselbe Termin steht zweimal im Kalender, nur anders betitelt
        genommen.append(t)
        # Läuft schon: Viele Kalender nennen dann heute als Beginn. Der bekannte Eintrag zieht mit um, samt „Gemerkt“.
        alt = [e for e in bekannt if e["schluessel"] != schluessel and e["datum"] < t["datum"] <= (e["bis"] or e["datum"])
               and stelle(e) == stelle(t)]
        for e in alt:
            bekannt.remove(e)
            if schluessel in da:
                db().execute("UPDATE event SET gemerkt = MAX(gemerkt, ?), aus = MAX(aus, ?) WHERE quelle = ? AND schluessel = ?",
                             (e["gemerkt"], e["aus"], name, schluessel))
                if not e["veranstaltung_id"]:
                    db().execute("DELETE FROM event WHERE id = ?", (e["id"],))
            else:
                db().execute("UPDATE event SET schluessel = ? WHERE id = ?", (schluessel, e["id"]))
                da.add(schluessel)
            da.discard(e["schluessel"])
        gesehen.add(schluessel)
        neu += schluessel not in da
        db().execute(f"INSERT INTO event (quelle, schluessel, entdeckt, {', '.join(EVENT_FELDER)}) "
                     f"VALUES (?, ?, ?, {', '.join('?' * len(EVENT_FELDER))}) ON CONFLICT(quelle, schluessel) DO UPDATE SET "
                     + ", ".join(f"{f} = excluded.{f}" for f in EVENT_FELDER),
                     (name, schluessel, heute().isoformat(), *[t[f] for f in EVENT_FELDER]))
    for weg in da - gesehen:
        db().execute("DELETE FROM event WHERE quelle = ? AND schluessel = ? AND gemerkt = 0 AND aus = 0"
                     " AND veranstaltung_id IS NULL AND datum > ?", (name, weg, heute().isoformat()))
    db().commit()
    return neu


def events_faellig():
    """Einmal pro Woche, donnerstags vor der Wochenübersicht; fiel der Donnerstag aus, am nächsten Tag."""
    donnerstag = heute() - timedelta(days=(heute().weekday() - 3) % 7)
    return (stand_lesen("events_abruf") or "") < donnerstag.isoformat()


def events_holen():
    """Alle Quellen nacheinander; fällt eine aus, bleiben ihre bisherigen Termine stehen."""
    if events_laeuft():
        print("Ein Abruf läuft schon.")
        return
    lebenszeichen()
    db().commit()
    try:
        holen = quellen.Holer(Seitenspeicher())
        for name in quellen.QUELLEN:
            lebenszeichen()
            db().commit()
            eintrag = {"wann": datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M")}
            try:
                liste = quellen.einsammeln(name, holen, heute())
                eintrag["neu"], eintrag["anzahl"] = events_speichern(name, liste), len(liste)
            except Exception as fehler:  # eine geänderte Seite darf die anderen Quellen nicht aufhalten
                db().rollback()
                eintrag["fehler"] = f"{type(fehler).__name__}: {fehler}"[:300]
            print(f"{name}: {eintrag}")
            stand_setzen("events_status", json.dumps({**events_status(), name: eintrag}, ensure_ascii=False))
            db().commit()
        staedte_holen()
        events_urteile_anwenden()
        stand_setzen("events_abruf", heute().isoformat())
        db().execute("DELETE FROM event WHERE COALESCE(bis, datum) < ?", ((heute() - timedelta(days=7)).isoformat(),))
        db().execute("DELETE FROM event_seite WHERE geholt < ?", ((heute() - timedelta(days=60)).isoformat(),))
    finally:
        stand_setzen("events_laeuft", "0")
        db().commit()


def staedte_holen():
    """Kalender aller Städte im Umkreis, mehrere Städte gleichzeitig (je Seite trotzdem mit Pause)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    stand = json.loads(stand_lesen("staedte_status") or "{}")
    stand = {n: a for n, a in stand.items() if n in staedte.STAEDTE}
    tag_ = heute()

    def lesen(name):
        try:
            return staedte.stadt_lesen(name, staedte.STAEDTE[name], tag_, stand.get(name, {}).get("seite") or None)
        except Exception as fehler:
            return None, {"fehler": f"{type(fehler).__name__}: {fehler}"[:160]}

    with ThreadPoolExecutor(6) as gleichzeitig:
        auftraege = {gleichzeitig.submit(lesen, n): n for n in staedte.STAEDTE}
        for a in as_completed(auftraege):
            name, (liste, angaben) = auftraege[a], a.result()
            alt = stand.get(name, {})
            if not angaben.get("seite") and alt.get("seite"):
                angaben["seite"] = alt["seite"]
            # nichts gelesen, obwohl es früher ging: wohl eine Störung – bisherige Termine stehen lassen
            if liste or (liste is not None and not angaben.get("fehler")):
                events_speichern(f"Stadt {name}", liste)
            stand[name] = angaben
            stand_setzen("staedte_status", json.dumps(stand, ensure_ascii=False))
            lebenszeichen()
            db().commit()
    print(f"Städte: {sum(1 for a in stand.values() if not a.get('fehler'))} von {len(stand)} gelesen")


def events_ki(alle_neu=False):
    """Neue Titel von Claude Haiku durchsehen lassen (ki.py), jeden nur einmal. Eigene Entscheidungen gehen immer vor."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return "kein Schlüssel hinterlegt"
    from concurrent.futures import ThreadPoolExecutor, as_completed
    offen = [dict(e) for e in db().execute(
        "SELECT titel, ort, zeit, kategorie FROM event e WHERE COALESCE(bis, datum) >= ? AND gemerkt = 0 AND veranstaltung_id IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM event_urteil u WHERE u.titel = e.titel AND u.ort = e.ort AND (u.hand = 1 OR ? = 0))"
        " GROUP BY titel, ort ORDER BY MIN(datum)", (heute().isoformat(), int(alle_neu)))]
    if not offen:
        return "nichts Neues"

    def titel(sql):
        return [r["titel"] for r in db().execute(sql)]
    beispiele = {
        "Das hat die Familie selbst ausgeblendet; Ähnliches passt nicht:":
            titel("SELECT titel FROM event_urteil WHERE hand = 1 AND passt = 0 ORDER BY wann DESC LIMIT 60"),
        "Das hat die Familie gemerkt, eingeplant oder zurückgeholt; Ähnliches passt:":
            titel("SELECT titel FROM event_urteil WHERE hand = 1 AND passt = 1 ORDER BY wann DESC LIMIT 60")}
    fehler, geprueft, raus = "", 0, 0
    with ThreadPoolExecutor(4) as gleichzeitig:
        auftraege = [gleichzeitig.submit(ki.pruefen, offen[i:i + ki.PAKET], quellen.KATEGORIEN, beispiele)
                     for i in range(0, len(offen), ki.PAKET)]
        for a in as_completed(auftraege):
            try:
                urteile = a.result()
            except Exception as f:  # der Rest wird trotzdem gespeichert, das Fehlende kommt beim nächsten Lauf dran
                fehler = f"{type(f).__name__}: {f}"
                continue
            for t, passt, art, grund in urteile:
                db().execute("INSERT INTO event_urteil (titel, ort, passt, art, grund, wann) VALUES (?, ?, ?, ?, ?, ?)"
                             " ON CONFLICT(titel, ort) DO UPDATE SET passt = excluded.passt, art = excluded.art,"
                             " grund = excluded.grund, wann = excluded.wann WHERE event_urteil.hand = 0",
                             (t["titel"], t["ort"], int(passt), art, grund, heute().isoformat()))
                geprueft, raus = geprueft + 1, raus + (not passt)
            db().commit()
    events_urteile_anwenden()
    stand_setzen("events_ki", json.dumps({"wann": datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M"),
                                          "geprueft": geprueft, "raus": raus, "fehler": fehler[:300]}, ensure_ascii=False))
    db().commit()
    if fehler:
        raise RuntimeError(fehler)
    return f"{geprueft} Titel geprüft, {raus} aussortiert"


def events_urteile_anwenden():
    """Nach jedem Abruf: Ausgeblendetes gilt auch für neue Tage desselben Termins, und die Art kommt von der KI."""
    db().execute("UPDATE event SET aus = 1 WHERE aus = 0 AND gemerkt = 0 AND veranstaltung_id IS NULL AND EXISTS (SELECT 1 FROM"
                 " event_urteil u WHERE u.titel = event.titel AND u.ort = event.ort AND u.hand = 1 AND u.passt = 0)")
    db().execute("UPDATE event SET kategorie = (SELECT art FROM event_urteil u WHERE u.titel = event.titel AND u.ort = event.ort)"
                 " WHERE EXISTS (SELECT 1 FROM event_urteil u WHERE u.titel = event.titel AND u.ort = event.ort AND u.passt = 1"
                 f" AND u.art IN ({', '.join('?' * len(quellen.KATEGORIEN))}))", tuple(quellen.KATEGORIEN))
    db().commit()


def urteil_setzen(e, passt):
    """Eigene Entscheidung zu einem Titel festhalten; sie gilt auf Dauer und dient der KI als Beispiel."""
    db().execute("INSERT INTO event_urteil (titel, ort, passt, hand, wann) VALUES (?, ?, ?, 1, ?) ON CONFLICT(titel, ort)"
                 " DO UPDATE SET passt = excluded.passt, hand = 1, grund = '', wann = excluded.wann",
                 (e["titel"], e["ort"], int(passt), heute().isoformat()))


def dauerlaeufer(e):
    return bool(e["bis"]) and (date.fromisoformat(e["bis"]) - date.fromisoformat(e["datum"])).days >= DAUERLAEUFER


def wochenende():
    """Freitag und Sonntag dieser Woche (am Wochenende selbst: das laufende)."""
    freitag = heute() + timedelta(days=4 - heute().weekday())
    return freitag, freitag + timedelta(days=2)


# von der KI aussortiert – Gemerktes und Eingeplantes bleibt immer stehen
KI_RAUS = ("(gemerkt = 0 AND veranstaltung_id IS NULL AND EXISTS (SELECT 1 FROM event_urteil u WHERE u.titel = event.titel"
           " AND u.ort = event.ort AND u.hand = 0 AND u.passt = 0))")


def events_liste(von, bis=None, kategorie="", minuten=0):
    """Nicht ausgeblendete Events, die den Zeitraum berühren."""
    return db().execute(
        f"SELECT * FROM event WHERE aus = 0 AND NOT {KI_RAUS} AND COALESCE(bis, datum) >= ? AND datum <= ? AND kategorie LIKE ? AND minuten <= ?"
        " ORDER BY datum, minuten, titel",
        (von.isoformat(), bis.isoformat() if bis else "9999", kategorie or "%", minuten or 999)).fetchall()


def event_oder_404(eid):
    return db().execute("SELECT * FROM event WHERE id = ?", (eid,)).fetchone() or abort(404)


def zurueck_zu(standard):
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/") and not ziel.startswith(("//", "/\\")) else standard)


# ---- Wetter: Open-Meteo, kostenlos und ohne Anmeldung; Vorhersage für Gernsheim, gilt grob für den ganzen Umkreis
WETTER_URL = ("https://api.open-meteo.com/v1/forecast?latitude=49.75&longitude=8.49&timezone=Europe%2FBerlin&forecast_days=14"
              "&daily=weather_code,temperature_2m_max,precipitation_probability_max")
WETTER_CODES = ((0, "sonnig"), (2, "heiter"), (3, "bedeckt"), (48, "Nebel"), (57, "Niesel"), (67, "Regen"), (77, "Schnee"),
                (82, "Schauer"), (86, "Schneeschauer"), (99, "Gewitter"))


def wetter():
    """{Tag: '8°, Schauer (40 %)'} für zwei Wochen; höchstens alle drei Stunden neu geholt. Ohne Antwort: zuletzt bekanntes."""
    stand = json.loads(stand_lesen("wetter") or "{}")
    if time.time() - stand.get("versucht", 0) > 3 * 3600:
        stand["versucht"] = time.time()
        try:
            with urllib.request.urlopen(WETTER_URL, timeout=4) as antwort:
                d = json.load(antwort)["daily"]
            tage = {}
            for tag_, code, grad, regen in zip(d["time"], d["weather_code"], d["temperature_2m_max"], d["precipitation_probability_max"]):
                if code is None or grad is None:
                    continue
                art = next((t for bis_, t in WETTER_CODES if code <= bis_), "")
                tage[tag_] = f"{round(grad)}°, {art}" + (f" ({regen} %)" if regen and regen >= 20 else "")
            stand["tage"] = tage
        except (OSError, ValueError, KeyError, TypeError) as fehler:
            print(f"Wetter nicht erreichbar: {fehler}")
        stand_setzen("wetter", json.dumps(stand, ensure_ascii=False))
        db().commit()
    return {t: w for t, w in stand.get("tage", {}).items() if t >= heute().isoformat()}


# ---- Gemerkte Events im Handykalender: Abo-Adresse mit geheimem Schlüssel, weil Kalender-Apps sich nicht anmelden können

def kalender_adresse():
    schluessel_ = stand_lesen("kalender_schluessel")
    if not schluessel_:
        schluessel_ = secrets.token_urlsafe(24)
        stand_setzen("kalender_schluessel", schluessel_)
        db().commit()
    return (BASE_URL or request.host_url.rstrip("/")) + url_for("events_kalender", schluessel=schluessel_)


@app.route("/kalender/<schluessel>.ics")
def events_kalender(schluessel):
    soll = stand_lesen("kalender_schluessel") or ""
    if not soll or not hmac.compare_digest(schluessel.encode(), soll.encode()):
        abort(404)

    def klar(t):
        return (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    aus_ = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//kartengriese//To-Do Events//DE", "CALSCALE:GREGORIAN",
            "X-WR-CALNAME:Gemerkte Events", "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]
    berlin = ZoneInfo("Europe/Berlin")
    for e in db().execute("SELECT * FROM event WHERE gemerkt = 1 AND aus = 0 ORDER BY datum"):
        tag_, bis_ = date.fromisoformat(e["datum"]), date.fromisoformat(e["bis"] or e["datum"])
        uhr = re.search(r"(\d{1,2})(?::(\d\d))?(?:–(\d{1,2})(?::(\d\d))?)? Uhr", e["zeit"] or "")
        aus_ += ["BEGIN:VEVENT", f"UID:event-{e['id']}@todo", f"DTSTAMP:{e['entdeckt'].replace('-', '')}T000000Z"]
        if uhr and not e["bis"] and int(uhr[1]) < 24 and int(uhr[3] or 0) < 24:
            von_ = datetime(tag_.year, tag_.month, tag_.day, int(uhr[1]), int(uhr[2] or 0), tzinfo=berlin)
            ende = von_.replace(hour=int(uhr[3]), minute=int(uhr[4] or 0)) if uhr[3] else von_ + timedelta(hours=2)
            if ende <= von_:
                ende += timedelta(days=1)
            aus_ += [f"DT{k}:{z.astimezone(ZoneInfo('UTC')):%Y%m%dT%H%M%SZ}" for k, z in (("START", von_), ("END", ende))]
        else:
            aus_ += [f"DTSTART;VALUE=DATE:{tag_:%Y%m%d}", f"DTEND;VALUE=DATE:{bis_ + timedelta(days=1):%Y%m%d}"]
        aus_ += ["SUMMARY:" + klar(e["titel"]), "LOCATION:" + klar(", ".join(x for x in (e["adresse"], f"{e['plz']} {e['ort']}".strip()) if x)),
                 "DESCRIPTION:" + klar("\n".join(x for x in (e["zeit"], f"{e['minuten']} Min. Fahrt", e["link"]) if x)), "END:VEVENT"]
    aus_.append("END:VCALENDAR")
    gefaltet = []
    for z in aus_:  # Zeilen dürfen höchstens 75 Bytes lang sein, der Rest kommt eingerückt darunter
        stueck = ""
        for c in z:
            if len((stueck + c).encode()) > 74:
                gefaltet.append(stueck)
                stueck = " "
            stueck += c
        gefaltet.append(stueck)
    return "\r\n".join(gefaltet) + "\r\n", 200, {"Content-Type": "text/calendar; charset=utf-8", "Cache-Control": "private, max-age=900"}


TIPP_UMKREIS = 10     # km Luftlinie zwischen Event und Ausflugsziel


def ausflug_tipps(e, anzahl_=3):
    """Ausflugsziele in der Nähe eines Events, die an dem Tag gerade offen sind; die nächsten zuerst."""
    hier = quellen.lage(e["plz"], e["ort"])
    if not hier:
        return []
    tag_, treffer = date.fromisoformat(max(e["datum"], heute().isoformat())), []
    for a in db().execute(AUSFLUG_SQL).fetchall():
        m = re.search(r"\b\d{5}\b", a["adresse"] or "")
        dort = quellen.lage(m[0] if m else "", a["ort"])
        km = quellen.entfernung(hier, dort) if dort else 999
        if km <= TIPP_UMKREIS and not ausflug_status(a, tag_):
            treffer.append((round(km), a["name"], a))
    return [(km, a) for km, _, a in sorted(treffer, key=lambda t: t[:2])[:anzahl_]]


ERINNERN_TAGE = 3     # so viele Tage vor einem gemerkten Event kommt die Nachricht


def events_erinnern():
    """Gemerkte Events: eine Nachricht ein paar Tage vorher, jede nur einmal. Eingeplante haben ihre eigenen Erinnerungen."""
    gesendet = 0
    for e in db().execute("SELECT * FROM event WHERE gemerkt = 1 AND aus = 0 AND erinnert IS NULL AND veranstaltung_id IS NULL"
                          " AND datum BETWEEN ? AND ? ORDER BY datum",
                          (heute().isoformat(), (heute() + timedelta(days=ERINNERN_TAGE)).isoformat())).fetchall():
        text = "\n".join(t for t in (f"{zeitraum(e)} ({abstand(e['datum'])})" + (f", {e['zeit']}" if e["zeit"] else ""),
                                     f"{', '.join(x for x in (e['adresse'], e['ort']) if x)} – {e['minuten']} Min. Fahrt",
                                     f"Wetter: {wetter()[e['datum']]}" if e["datum"] in wetter() else "") if t)
        if push(f"Gemerkt: {e['titel']}", text, f"{BASE_URL}/e/{e['id']}" if BASE_URL else None):
            db().execute("UPDATE event SET erinnert = ? WHERE id = ?", (heute().isoformat(), e["id"]))
            db().commit()
            gesendet += 1
    return gesendet


@app.route("/events")
def events():
    f = {"zeit": request.args.get("zeit", "4w"), "kat": [k for k in quellen.KATEGORIEN if k in request.args.getlist("kat")],
         "fahrzeit": request.args.get("fahrzeit", 0, type=int), "kurz": request.args.get("kurz") == "1",
         "wo": request.args.get("wo") if request.args.get("wo") in WETTER else ""}
    f["zeit"] = f["zeit"] if f["zeit"] in EVENT_ZEITRAUM else "4w"

    session["events_filter"] = request.query_string.decode()[:300]  # damit „‹ Events“ zur gefilterten Liste zurückführt

    def filter_url(**neu):
        """Adresse mit einem geänderten Filter; die anderen bleiben, wie sie sind."""
        g = {**f, **neu}
        return url_for("events", zeit=g["zeit"], fahrzeit=g["fahrzeit"] or None, wo=g["wo"] or None, kat=g["kat"] or None,
                       kurz=1 if g["kurz"] else None)

    von, bis = heute(), None
    if f["zeit"] == "we":
        freitag, bis = wochenende()
        von = max(von, freitag)
    elif f["zeit"] == "4w":
        bis = von + timedelta(days=28)
    alle = events_liste(von, bis, "", f["fahrzeit"])
    if f["wo"]:
        alle = [e for e in alle if quellen.drinnen(e) == f["wo"]]
    kurze = [e for e in alle if quellen.lohnt_nicht(e) and not e["gemerkt"]]
    if not f["kurz"]:
        alle = [e for e in alle if e not in kurze]
    je_art = {k: sum(e["kategorie"] == k for e in alle) for k in quellen.KATEGORIEN}
    if f["kat"]:
        alle, kurze = ([e for e in liste if e["kategorie"] in f["kat"]] for liste in (alle, kurze))
    tage = {}
    for e in alle:
        if not dauerlaeufer(e):
            tage.setdefault(max(e["datum"], von.isoformat()), []).append(e)
    status = events_status()
    return render_template("events.html", f=f, zeitraeume=EVENT_ZEITRAUM, filter_url=filter_url, je_art=je_art,
                           wetter_tage=wetter(), kalender=kalender_adresse(), tage=sorted(tage.items()),
                           lange=[e for e in alle if dauerlaeufer(e)], anzahl=len(alle), kurze=len(kurze),
                           gemerkt=[e for e in events_liste(heute()) if e["gemerkt"]],
                           ki=json.loads(stand_lesen("events_ki") or "{}"), aussortiert=db().execute(
                               f"SELECT COUNT(DISTINCT titel || ort) FROM event WHERE (aus = 1 OR {KI_RAUS}) AND COALESCE(bis, datum) >= ?",
                               (heute().isoformat(),)).fetchone()[0],
                           status=status, fehler=[n for n, s in status.items() if s.get("fehler")],
                           zuletzt=max((s["wann"] for s in status.values()), default=""), laeuft=events_laeuft())


@app.route("/events/staedte")
def events_staedte():
    stand = json.loads(stand_lesen("staedte_status") or "{}")
    zahl = {r["quelle"]: r["n"] for r in db().execute("SELECT quelle, COUNT(*) AS n FROM event GROUP BY quelle")}
    zeilen_ = sorted(((n, stand.get(n, {}), zahl.get(f"Stadt {n}", 0)) for n in staedte.STAEDTE),
                     key=lambda z: (bool(z[1].get("fehler")), z[0]))
    return render_template("events_staedte.html", zeilen=zeilen_, gut=sum(1 for z in zeilen_ if z[1] and not z[1].get("fehler")))


@app.route("/events/aussortiert")
def events_aussortiert():
    """Was die KI aussortiert oder man selbst ausgeblendet hat, je Titel und Ort einmal."""
    zeilen_ = db().execute(
        "SELECT e.id, e.titel, e.ort, e.kategorie, e.minuten, MIN(e.datum) AS datum, NULL AS bis, COUNT(*) AS tage, u.hand, u.grund"
        " FROM event e JOIN event_urteil u ON u.titel = e.titel AND u.ort = e.ort WHERE u.passt = 0 AND e.gemerkt = 0"
        " AND e.veranstaltung_id IS NULL AND COALESCE(e.bis, e.datum) >= ? GROUP BY e.titel, e.ort ORDER BY MIN(e.datum), e.titel",
        (heute().isoformat(),)).fetchall()
    return render_template("events_aussortiert.html", ki=[z for z in zeilen_ if not z["hand"]], hand=[z for z in zeilen_ if z["hand"]],
                           stand=json.loads(stand_lesen("events_ki") or "{}"), aktiv=bool(os.environ.get("ANTHROPIC_API_KEY")))


@app.route("/events/abrufen", methods=["POST"])
def events_abrufen():
    """Startet den Abruf im Hintergrund – beim ersten Mal dauert er mehrere Minuten."""
    if not events_laeuft():
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "events"], stdin=subprocess.DEVNULL,
                         cwd=os.path.dirname(os.path.abspath(__file__)), start_new_session=True)
        time.sleep(1.5)  # damit die Seite gleich „läuft“ zeigt
    return redirect(url_for("events"))


@app.route("/e/<int:eid>")
def event(eid):
    e = event_oder_404(eid)
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    zurueck_ = url_for("events") + ("?" + session["events_filter"] if session.get("events_filter") else "")
    return render_template("event.html", e=e, zurueck_=zurueck_, vorlagen=vorlagen, tipps=ausflug_tipps(e), ki_raus=ki_urteil(e), wetter_tage=wetter(), wo=quellen.drinnen(e),
                           tag_vorschlag=max(e["datum"], heute().isoformat()))


@app.route("/e/<int:eid>/merken", methods=["POST"])
def event_merken(eid):
    e = event_oder_404(eid)
    db().execute("UPDATE event SET gemerkt = ? WHERE id = ?", (0 if e["gemerkt"] else 1, eid))
    if not e["gemerkt"]:
        urteil_setzen(e, True)
    db().commit()
    return zurueck_zu(url_for("event", eid=eid))


def ki_urteil(e):
    """Grund, falls die KI den Termin aussortiert hat, sonst None."""
    return db().execute(f"SELECT u.grund FROM event JOIN event_urteil u ON u.titel = event.titel AND u.ort = event.ort"
                        f" WHERE event.id = ? AND {KI_RAUS}", (e["id"],)).fetchone()


@app.route("/e/<int:eid>/aus", methods=["POST"])
def event_aus(eid):
    """Ausblenden oder zurückholen – gilt für alle Termine mit demselben Titel am selben Ort, auch für künftige."""
    e = event_oder_404(eid)
    zeigen = bool(e["aus"] or ki_urteil(e))
    db().execute("UPDATE event SET aus = ?, gemerkt = 0 WHERE titel = ? AND ort = ?", (0 if zeigen else 1, e["titel"], e["ort"]))
    urteil_setzen(e, zeigen)
    db().commit()
    return zurueck_zu(url_for("event", eid=eid) if zeigen else url_for("events") + "?" + session.get("events_filter", ""))


@app.route("/e/<int:eid>/einplanen", methods=["POST"])
def event_einplanen(eid):
    e = event_oder_404(eid)
    if e["veranstaltung_id"]:
        return redirect(url_for("veranstaltung", vid=e["veranstaltung_id"]))
    tag_ = iso_datum(request.form.get("datum")) or e["datum"]
    notiz_ = "\n".join(t for t in (e["zeit"], ", ".join(x for x in (e["adresse"], f"{e['plz']} {e['ort']}".strip()) if x),
                                   f"{e['minuten']} Min. Fahrt", e["link"]) if t)
    cur = db().execute("INSERT INTO veranstaltung (titel, notiz, angelegt, datum) VALUES (?, ?, ?, ?)",
                       (e["titel"], notiz_, heute().isoformat(), tag_))
    punkte_anlegen(cur.lastrowid, vorlage_punkte(request.form.get("vorlage", type=int)))
    db().execute("UPDATE event SET veranstaltung_id = ? WHERE id = ?", (cur.lastrowid, eid))
    urteil_setzen(e, True)
    db().commit()
    return redirect(url_for("veranstaltung", vid=cur.lastrowid))


VORMERKEN = ("burg", "boerse", "street", "licht", "gaming", "fahrzeug", "tiere", "offen", "saison", "zirkus", "kunst", "spiele", "wein", "wissen", "lauf")  # dafür plant man auch länger im Voraus


def events_wochenuebersicht():
    """Donnerstags (oder am Freitag nachgeholt) eine Nachricht: das Wochenende und neu entdeckte Termine zum Vormerken."""
    woche = "-".join(map(str, heute().isocalendar()[:2]))
    if heute().weekday() not in (3, 4) or stand_lesen("events_gemeldet") == woche:
        return False
    freitag, sonntag = wochenende()
    we = [e for e in events_liste(freitag, sonntag) if not dauerlaeufer(e) and not quellen.lohnt_nicht(e)]
    teile = []
    for kat, name in quellen.KATEGORIEN.items():
        passend, titel = [], set()
        for e in we:
            if e["kategorie"] == kat and (e["titel"], e["ort"]) not in titel:
                titel.add((e["titel"], e["ort"]))
                passend.append(e)
        if passend:
            zeilen_ = [f"– {WOCHENTAGE[date.fromisoformat(max(e['datum'], freitag.isoformat())).weekday()]} "
                       f"{e['titel'][:70]}, {e['ort']} ({e['minuten']} Min.)" for e in passend[:3]]
            mehr = f"\n  + {len(passend) - 3} weitere" if len(passend) > 3 else ""
            teile.append(f"{name}:\n" + "\n".join(zeilen_) + mehr)
    seit = (heute() - timedelta(days=7)).isoformat()
    vormerken = [e for e in events_liste(sonntag + timedelta(days=1), heute() + timedelta(days=70))
                 if e["datum"] > sonntag.isoformat() and e["entdeckt"] >= seit and e["kategorie"] in VORMERKEN and not quellen.lohnt_nicht(e)]
    if vormerken:
        teile.append("Neu zum Vormerken:\n" + "\n".join(
            f"– {date.fromisoformat(e['datum']):%d.%m.} {e['titel'][:70]}, {e['ort']}" for e in vormerken[:5]))
    if not teile:
        return False
    vorhersage = [f"{WOCHENTAGE[t.weekday()]} {wetter()[t.isoformat()]}" for t in (freitag, freitag + timedelta(days=1), sonntag)
                  if t.isoformat() in wetter()]
    if vorhersage:
        teile.insert(0, "Wetter: " + " · ".join(vorhersage))
    text = "\n\n".join(teile)
    while len(text.encode()) > 3800:  # ntfy macht aus Nachrichten über 4096 Bytes einen Dateianhang
        text = text[:-60].rsplit("\n", 1)[0] + "\n…"
    if push(f"Wochenende {freitag:%d.%m.}–{sonntag:%d.%m.}", text,
            f"{BASE_URL}/events?zeit=we" if BASE_URL else None):
        stand_setzen("events_gemeldet", woche)
        db().commit()
        return True
    return False


# ---------------------------------------------------------------- Vorlagen fürs HTML

# ---------------------------------------------------------------- Schreibtisch-Display

# Die Kartenapp (app.kartengriese.de/display) holt sich hier die Daten für ihr Display, mit dem Kopf X-Display-Key.
# Der Schlüssel steht nicht im Repo: das Deploy-Skript der Kartenapp erzeugt ihn auf dem Server und trägt ihn
# als DISPLAY_SCHLUESSEL in /etc/todo.env ein. Ohne Schlüssel gibt es keinen Zugriff.
def display_schluessel_ok():
    soll = os.environ.get("DISPLAY_SCHLUESSEL", "")
    ist = request.headers.get("X-Display-Key", "")
    return bool(soll) and hmac.compare_digest(ist.encode(), soll.encode())


def tagesstand():
    """(heute laufende Veranstaltungen, fällige Termine, die nächsten vier danach) – für Display und „Zuhause“."""
    tag = heute().isoformat()
    offen = db().execute(LISTE_SQL.format("", "v.datum IS NULL, v.datum, v.id"), ("",)).fetchall()
    # heute: Veranstaltungen mit Termin heute oder die gerade laufen (von–bis)
    laufend = [v for v in offen if v["datum"] and (v["datum"] == tag or (v["datum"] <= tag <= (v["bis"] or "")))]
    naechste = als_naechstes(offen, 50)
    faellig = [e for e in naechste if e["termin"] <= tag]
    return laufend, faellig, [e for e in naechste if e["termin"] > tag][:4]


# ---------------------------------------------------------------- Zuhause (gesammelte Seite, siehe zuhause.py)

ZUHAUSE_IM_MENUE = False  # Grundgerüst: erst nur unter /zuhause; auf True setzen, wenn es losgeht


@app.route("/zuhause")
def zuhause():
    laufend, faellig, danach = tagesstand()
    tag = heute().isoformat()
    sendungen = db().execute("SELECT id, shop, status FROM sendung WHERE angekommen IS NULL ORDER BY datum DESC, id DESC").fetchall()
    return render_template("zuhause.html", tag=tag, wetter_heute=wetter().get(tag), laufend=laufend, faellig=faellig,
                           danach=danach, sendungen=sendungen, froster=haus.froster(tag))


@app.route("/display.json")
def display_json():
    if not display_schluessel_ok():
        return {"fehler": "kein Zugriff"}, 403
    from werkzeug.datastructures import MultiDict
    laufend, faellig, danach = tagesstand()
    sendungen = db().execute("SELECT shop, status FROM sendung WHERE angekommen IS NULL ORDER BY datum DESC, id DESC LIMIT 6").fetchall()
    tipps, _ = vorschlaege(db().execute(AUSFLUG_SQL).fetchall(), ausflug_filter(MultiDict()), 0)
    t = tipps[0] if tipps else None
    eintrag = lambda e: {"titel": e["v"]["titel"], "wann": abstand(e["termin"]), "art": e["art"], "offen": e["offen"],
                         "dringend": bool(e["dringend"]), "schritte": e["schritte"][:4]}
    return {
        "heute": [v["titel"] for v in laufend],
        "faellig": [eintrag(e) for e in faellig],
        "naechstes": [eintrag(e) for e in danach],
        "sendungen": [{"shop": r["shop"], "status": r["status"] or ""} for r in sendungen],
        "tipp": {"name": t["name"], "ort": t["ort"], "fahrzeit": t["fahrzeit"]} if t else None,
    }


TEMPLATES = {
"base.html": """<!doctype html>
<html lang="de"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<link rel="icon" href="{{ url_for('static', filename='icon.svg') }}" type="image/svg+xml">
<link rel="icon" href="{{ url_for('static', filename='favicon-32.png') }}" type="image/png" sizes="32x32">
<link rel="apple-touch-icon" href="{{ url_for('static', filename='apple-touch-icon.png') }}">
<meta name="apple-mobile-web-app-title" content="To-Do">
<title>{% block titel %}To-Do{% endblock %}</title>
<style>
:root{--bg:#f4f4f1;--karte:#fff;--text:#1f2622;--grau:#6e7771;--akzent:#3d6b52;--warn:#b5542d;--linie:#e0e2dd}
*{box-sizing:border-box}
body{margin:0;font:16px/1.45 system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;flex-wrap:wrap;gap:.3rem 1rem;align-items:baseline;padding:.8rem 1rem;background:var(--akzent);color:#fff}
header a{color:#fff;text-decoration:none}
header strong{margin-right:auto}
main{max-width:640px;margin:0 auto;padding:1rem}
.karte{background:var(--karte);border:1px solid var(--linie);border-radius:8px;padding:1rem;margin-bottom:1rem}
input,select,textarea,button,.knopf{font:inherit;width:100%;padding:.6rem;border:1px solid var(--linie);border-radius:6px;background:#fff;color:inherit}
textarea{min-height:6rem;resize:vertical}
label{display:block;margin:.6rem 0 .2rem;color:var(--grau);font-size:.9rem}
button,.knopf{display:block;text-align:center;text-decoration:none;background:var(--akzent);color:#fff;border:0;margin-top:.7rem;cursor:pointer}
.knopf.zweit,button.zweit{background:#fff;color:var(--akzent);border:1px solid var(--akzent)}
button.warn{background:transparent;color:var(--warn);border:1px solid var(--warn)}
.zeile{display:flex;gap:.5rem;align-items:flex-end}
.zeile>*{flex:1;min-width:0}
.zeile button{margin:0;flex:none;width:auto;padding:.6rem 1rem}
ul.liste{list-style:none;margin:0;padding:0}
ul.liste li{border-bottom:1px solid var(--linie);display:flex;gap:.7rem;align-items:center;padding:.55rem 0}
ul.liste li:last-child{border:0}
ul.liste a.text{flex:1;min-width:0;color:inherit;text-decoration:none}
.klein{display:block;color:var(--grau);font-size:.85rem;white-space:pre-line}
.meta{color:var(--grau);font-size:.85rem;white-space:nowrap;font-variant-numeric:tabular-nums}
a.kauf{font-size:.85rem;color:var(--akzent);white-space:nowrap;text-decoration:none}
.kaeufe{display:flex;flex-direction:column;align-items:flex-end;gap:.15rem}
.balken{height:4px;background:var(--linie);border-radius:2px;margin-top:.35rem;overflow:hidden}
.balken i{display:block;height:100%;background:var(--akzent)}
form.haken{margin:0;flex:none}
form.haken button{width:1.6rem;height:1.6rem;margin:0;padding:0;border:2px solid var(--grau);border-radius:5px;background:#fff;position:relative}
li.erledigt form.haken button{background:var(--akzent);border-color:var(--akzent)}
li.erledigt form.haken button::after{content:"";position:absolute;left:.45rem;top:.18rem;width:.35rem;height:.7rem;border:solid #fff;border-width:0 2px 2px 0;transform:rotate(45deg)}
li.erledigt a.text{color:var(--grau)}
li.erledigt a.text .t{text-decoration:line-through}
.notizpunkt{color:var(--grau);font-size:.8rem;margin-left:.3rem}
.notiztext{white-space:pre-line;overflow-wrap:anywhere}
details summary{cursor:pointer;color:var(--grau);padding:.2rem 0}
.kopf{display:flex;gap:.8rem;align-items:baseline}
.kopf h2{margin:0;flex:1}
.kopf a{color:var(--akzent);font-size:.9rem;text-decoration:none}
.notiz{white-space:pre-line;color:var(--grau);margin:.4rem 0 0}
.leer{color:var(--grau)}
.dringend{color:var(--warn)}
.schritte{color:var(--text);margin-top:.15rem}
input[type=date]{min-height:2.75rem}
.aktionen{display:flex;gap:.5rem;flex-wrap:wrap}
.aktionen form{flex:1;min-width:10rem;margin:0}
.aktionen button{margin-top:0}
.version{color:var(--grau);font-size:.75rem;text-align:center;margin:1.5rem 0 .5rem}
h1{font-size:1rem;color:var(--grau);font-weight:normal;margin:.2rem 0 .8rem}
h2{margin:0 0 .3rem;font-size:1.15rem}
p{margin:.3rem 0}
.chips{display:flex;flex-wrap:wrap;gap:.3rem;margin:.45rem 0 .2rem}
.chip{font-size:.8rem;padding:.12rem .5rem;border-radius:999px;background:#eef0ec;color:var(--text);white-space:nowrap}
.filter{margin-top:.6rem}
.filter .chips{margin:.2rem 0 0;gap:.4rem}
.filter .chip{font-size:.9rem;padding:.35rem .75rem;text-decoration:none}
.filter .chip.an{background:var(--akzent);color:#fff}
.chip.gut{background:#e1efe6;color:#2d5a41}
.chip.schlecht{background:#f6e3da;color:#8a3d1d}
.chip.offen{background:#f1f1ee;color:var(--grau)}
label.check{display:inline-flex;align-items:center;gap:.4rem;margin:.2rem 1.2rem .4rem 0;color:var(--text);font-size:1rem}
label.check input{width:auto;margin:0}
.aktionen .knopf{flex:1;min-width:8rem;margin-top:0}
.hinweis{border-color:var(--akzent);background:#eef5f0}
button.mini{width:auto;margin:0;padding:.2rem .7rem;font-size:.85rem;display:inline-block}
</style>
</head><body>
{% block header %}<header><strong>To-Do</strong>
{% if zuhause_im_menue %}<a href="{{ url_for('zuhause') }}">Zuhause</a>{% endif %}<a href="{{ url_for('index') }}">Übersicht</a><a href="{{ url_for('sendungen') }}">Sendungen</a><a href="{{ url_for('ausfluege') }}">Ausflüge</a><a href="{{ url_for('events') }}">Events</a><a href="{{ url_for('pi_projekte') }}">Pi</a><a href="{{ url_for('vorlagen') }}">Vorlagen</a></header>{% endblock %}
<main>{% block inhalt %}{% endblock %}
<p class="version">{{ version }}</p></main>
<script>
// Abhaken ohne Neuladen; ohne JavaScript funktioniert das Formular ganz normal
document.addEventListener("submit", async e => {
  const f = e.target;
  if (f.classList.contains("haken")) {
    e.preventDefault();
    const r = await fetch(f.action, {method: "POST", headers: {"X-Leise": "1"}});
    if (!r.ok) return f.submit();
    f.closest("li").classList.toggle("erledigt");
    document.querySelectorAll("[data-zaehler]").forEach(z => {
      const ul = document.getElementById(z.dataset.zaehler);
      z.textContent = ul.querySelectorAll("li.erledigt").length + "/" + ul.children.length;
    });
  } else if (f.dataset.frage && !confirm(f.dataset.frage)) {
    e.preventDefault();
  }
});
</script>
</body></html>""",

"login.html": """{% extends "base.html" %}
{% block header %}{% endblock %}
{% block inhalt %}
<form class="karte" method="post" style="margin-top:20vh">
  <h2>To-Do</h2>
  <input name="passwort" type="password" placeholder="Passwort" autofocus>
  {% if fehler %}<p style="color:var(--warn)">Falsches Passwort.</p>{% endif %}
  <button>Anmelden</button>
</form>
{% endblock %}""",

"index.html": """{% extends "base.html" %}
{% block inhalt %}
{% if naechstes %}
<div class="karte">
  <h2>Als Nächstes</h2>
  <ul class="liste">
  {% for n in naechstes %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=n.v.id) }}">{{ n.v.titel }}
      <span class="klein"><span class="{{ 'dringend' if n.dringend }}">{{ n.art }} {{ n.termin|abstand }}</span> · {{ n.offen }} offen</span>
      <span class="klein schritte">{{ n.schritte|join(', ') }}</span></a>
      <span class="meta">{{ n.termin|tag }}</span></li>
  {% endfor %}
  </ul>
</div>
{% endif %}

<div class="karte">
  {% if offen %}
  <ul class="liste">
  {% for v in offen %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}
      <span class="klein {{ 'dringend' if v.datum and (v.bis or v.datum) < heute }}">{{ v|zeitraum if v.datum else 'noch kein Datum' }}{% if v.wiederholung %} · {{ v.wiederholung|wiederholung }}{% endif %}{% if v.notizen %} · {{ v.notizen }} {{ 'Notiz' if v.notizen == 1 else 'Notizen' }}{% endif %}</span>
      {% if v.gesamt %}<div class="balken"><i style="width:{{ (100 * v.fertig / v.gesamt)|round|int }}%"></i></div>{% endif %}</a>
      {% if v.gesamt %}<span class="meta">{{ v.fertig }}/{{ v.gesamt }}</span>{% endif %}</li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Keine offenen Veranstaltungen.</p>{% endif %}
</div>

<form class="karte" method="post" action="{{ url_for('neu') }}">
  <label for="titel" style="margin-top:0">Neue Veranstaltung</label>
  <input id="titel" name="titel" placeholder="z. B. Hochzeit Anna & Tim" required>
  <div class="zeile">
    <div><label for="neu-von">Von</label><input id="neu-von" type="date" name="datum" required></div>
    <div><label for="neu-bis">Bis (optional)</label><input id="neu-bis" type="date" name="bis"></div>
  </div>
  <div class="zeile" style="margin-top:.5rem">
    {% if vorlagen %}
    <select name="vorlage" aria-label="Vorlage">
      <option value="">ohne Vorlage</option>
      {% for t in vorlagen %}<option value="{{ t.id }}">{{ t.name }}</option>{% endfor %}
    </select>
    {% endif %}
    <select name="wiederholung" aria-label="Wiederholung">
      <option value="">einmalig</option>
      {% for k, w in wiederholungen.items() %}<option value="{{ k }}">{{ w[0] }}</option>{% endfor %}
    </select>
  </div>
  <p class="klein">Vorfristen werden automatisch 4 und 2 Wochen vor dem Start gesetzt.</p>
  <button>Anlegen</button>
</form>
<script>
// "Bis" kann nicht vor "Von" liegen und springt beim ersten Mal auf den Starttag
document.getElementById("neu-von").addEventListener("change", e => {
  const bis = document.getElementById("neu-bis");
  bis.min = e.target.value;
  if (bis.value && bis.value < e.target.value) bis.value = "";
});
</script>

{% if fertig %}
<details class="karte">
  <summary>Abgeschlossen ({{ fertig|length }})</summary>
  <ul class="liste">
  {% for v in fertig %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}</a>
      <span class="meta">{{ v.datum|datum }}</span></li>
  {% endfor %}
  </ul>
</details>
{% endif %}
{% endblock %}""",

"zuhause.html": """{% extends "base.html" %}
{% block titel %}Zuhause{% endblock %}
{% block inhalt %}
<h1>{{ tag|tag }}{% if wetter_heute %} · {{ wetter_heute }}{% endif %}</h1>

<div class="karte">
  <div class="kopf"><h2>To-Do</h2><a href="{{ url_for('index') }}">Alle ›</a></div>
  {% if laufend or faellig or danach %}
  <ul class="liste">
  {% for v in laufend %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}<span class="klein">heute</span></a></li>
  {% endfor %}
  {% for n in faellig + danach if n.v.id not in laufend|map(attribute='id')|list %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=n.v.id) }}">{{ n.v.titel }}
      <span class="klein"><span class="{{ 'dringend' if n.dringend }}">{{ n.art }} {{ n.termin|abstand }}</span> · {{ n.offen }} offen</span></a>
      <span class="meta">{{ n.termin|tag }}</span></li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Nichts offen.</p>{% endif %}
</div>

{% if sendungen %}
<div class="karte">
  <div class="kopf"><h2>Pakete</h2><a href="{{ url_for('sendungen') }}">Alle ›</a></div>
  <ul class="liste">
  {% for s in sendungen[:4] %}
    <li><a class="text" href="{{ url_for('sendung', sid=s.id) }}">{{ s.shop }}</a><span class="meta">{{ s.status or 'unterwegs' }}</span></li>
  {% endfor %}
  </ul>
  {% if sendungen|length > 4 %}<p class="klein">und {{ sendungen|length - 4 }} weitere</p>{% endif %}
</div>
{% endif %}

<div class="karte">
  <div class="kopf"><h2>Essen und Truhe</h2><a href="{{ froster.url }}">Froster ›</a></div>
  {% set f = froster.daten %}
  {% if f %}
  {% if not froster.aktuell %}<p class="klein dringend">Froster antwortet gerade nicht – letzter bekannter Stand.</p>{% endif %}
  {% if f.essen %}
  <ul class="liste">
  {% for e in f.essen[:3] %}
    <li><a class="text" href="{{ froster.url }}/kochen">{{ e.titel }}{% if e.beilage %}<span class="klein">{{ e.beilage }}</span>{% endif %}</a>
      <span class="meta">{{ 'heute' if e.datum == tag else e.datum|tag }}</span></li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Kein Essen geplant. <a href="{{ froster.url }}/woche" style="color:var(--akzent)">Woche planen ›</a></p>{% endif %}
  <div class="chips">
    <a class="chip" style="text-decoration:none" href="{{ froster.url }}/einkauf">Einkauf: {{ f.einkauf_offen }} offen</a>
    <span class="chip">{{ f.anzahl }} in der Truhe</span>
    {% if f.alt %}<span class="chip schlecht">{{ f.alt }} bald aufbrauchen</span>{% endif %}
  </div>
  {% if f.nachkaufen %}<p class="klein">Nachkaufen: {{ f.nachkaufen|join(', ') }}</p>{% endif %}
  {% else %}<p class="leer">Froster ist gerade nicht erreichbar.</p>{% endif %}
</div>

<div class="karte">
  <h2>Haus</h2>
  <p class="leer">Noch nichts angebunden. Hier kommen Licht, Heizung und Pool hin.</p>
</div>
{% endblock %}""",

"veranstaltung.html": """{% extends "base.html" %}
{% block titel %}{{ v.titel }}{% endblock %}
{% block inhalt %}
{% if v.bereich == 'pi' %}<h1><a href="{{ url_for('pi_projekte') }}" style="color:inherit">‹ Pi-Projekte</a></h1>{% endif %}
<div class="karte">
  <div class="kopf"><h2>{{ v.titel }}</h2><a href="{{ url_for('veranstaltung_bearbeiten', vid=v.id) }}">Bearbeiten</a></div>
  {% if v.datum %}
  <p><strong>{{ v|zeitraum }}</strong> <span class="meta">{{ v.datum|abstand }}{% if v.bis %} · {{ reisetage(v) }} Tage{% endif %}</span></p>
  <p class="meta">Vorfristen: {{ (v.vorfrist1|datum) or '–' }} und {{ (v.vorfrist2|datum) or '–' }}</p>
  {% if naechster and not v.abgeschlossen %}{% set w = v.wiederholung|wiederholung %}<p class="klein" style="margin:.3rem 0">{{ w[:1]|upper }}{{ w[1:] }} – beim Abschließen wird der nächste Termin ({{ naechster.isoformat()|tag }}) mit denselben To-Dos angelegt. Ist alles erledigt, passiert das nach dem Termin automatisch.</p>{% endif %}
  {% elif v.bereich != 'pi' %}<p class="dringend">Noch kein Datum – bitte unter „Bearbeiten“ eintragen.</p>{% endif %}
  {% if v.abgeschlossen %}<p class="meta">Abgeschlossen am {{ v.abgeschlossen|datum }}</p>{% endif %}
  {% if v.notiz %}<p class="notiz">{{ v.notiz|verlinkt }}</p>{% endif %}
  {% if v.ausflug_id %}<p class="klein" style="margin-top:.4rem"><a href="{{ url_for('ausflug', aid=v.ausflug_id) }}" style="color:var(--akzent)">Zum Ausflugsziel ›</a> Nach dem Termin abschließen = Besuch wird eingetragen.</p>{% endif %}
</div>

<div class="karte">
  {% if punkte %}
  <ul class="liste">
  {% for p in punkte %}
    <li class="{{ 'erledigt' if p.erledigt }}" id="p{{ p.id }}">
      <form class="haken" method="post" action="{{ url_for('haken', pid=p.id) }}"><button aria-label="abhaken"></button></form>
      <a class="text" href="{{ url_for('punkt', pid=p.id) }}"><span class="t">{{ p.titel }}</span>{% if p.notiz|ohne_links %}<span class="klein">{{ p.notiz|ohne_links }}</span>{% endif %}</a>
      {% if p.notiz|links %}<span class="kaeufe">{% for l in p.notiz|links %}<a class="kauf" href="{{ l }}" target="_blank" rel="noopener">{{ l|domain }} ›</a>{% endfor %}</span>{% endif %}
      {% if p.unter %}<span class="meta">{{ p.unter_fertig }}/{{ p.unter }} ›</span>{% endif %}
    </li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Noch keine To-Dos.</p>{% endif %}

  <form method="post" action="{{ url_for('punkte_dazu', vid=v.id) }}" id="neu" style="margin-top:.8rem">
    <div class="zeile"><input name="titel" placeholder="Neues To-Do" autocomplete="off" {{ 'autofocus' if not punkte }}><button>+</button></div>
  </form>
  {% if vorlagen %}
  <form method="post" action="{{ url_for('punkte_dazu', vid=v.id) }}" style="margin-top:.5rem">
    <div class="zeile"><select name="vorlage" required>
      <option value="">Punkte aus Vorlage übernehmen …</option>
      {% for t in vorlagen %}<option value="{{ t.id }}">{{ t.name }}</option>{% endfor %}
    </select><button class="zweit">Übernehmen</button></div>
  </form>
  {% endif %}
</div>

<div class="karte" id="notizen">
  <h2>Notizen</h2>
  {% if notizen %}
  <ul class="liste">
  {% for n in notizen %}
    <li><a class="text" href="{{ url_for('notiz', nid=n.id) }}"><span class="notiztext">{{ n.text }}</span>
      <span class="klein">{{ n.angelegt|datum }}</span></a></li>
  {% endfor %}
  </ul>
  {% endif %}
  <form method="post" action="{{ url_for('notiz_dazu', vid=v.id) }}" style="margin-top:.6rem">
    <textarea name="text" aria-label="Neue Notiz" placeholder="z. B. Geschenkidee, etwas, das sie erwähnt hat …" required style="min-height:4rem"></textarea>
    <button class="zweit">Notiz speichern</button>
  </form>
</div>

<div class="aktionen">
  <form method="post" action="{{ url_for('abschliessen', vid=v.id) }}">
    {% if v.abgeschlossen %}<button class="zweit">Wieder öffnen</button>
    {% else %}<button>Abschließen</button>{% endif %}
  </form>
  {% if punkte %}
  <form method="post" action="{{ url_for('als_vorlage', vid=v.id) }}"><button class="zweit">Als Vorlage speichern</button></form>
  {% endif %}
</div>
{% endblock %}""",

"veranstaltung_bearbeiten.html": """{% extends "base.html" %}
{% block inhalt %}
<form class="karte" method="post">
  <label for="titel" style="margin-top:0">{{ 'Projekt' if v.bereich == 'pi' else 'Veranstaltung' }}</label>
  <input id="titel" name="titel" value="{{ v.titel }}" required>
  <div class="zeile">
    <div><label for="datum">{{ 'Termin (optional)' if v.bereich == 'pi' else 'Von' }}</label><input id="datum" type="date" name="datum" value="{{ v.datum or '' }}" {{ '' if v.bereich == 'pi' else 'required' }}></div>
    <div><label for="bis">Bis (optional)</label><input id="bis" type="date" name="bis" value="{{ v.bis or '' }}" min="{{ v.datum or '' }}"></div>
  </div>
  <div class="zeile">
    <div><label for="vorfrist1">1. Vorfrist</label><input id="vorfrist1" type="date" name="vorfrist1" value="{{ v.vorfrist1 or '' }}"></div>
    <div><label for="vorfrist2">2. Vorfrist</label><input id="vorfrist2" type="date" name="vorfrist2" value="{{ v.vorfrist2 or '' }}"></div>
  </div>
  <p class="klein">Beim Ändern des Datums werden die Vorfristen wieder auf 4 und 2 Wochen vorher gesetzt.</p>
  <label for="wiederholung">Wiederholung</label>
  <select id="wiederholung" name="wiederholung">
    <option value="">einmalig</option>
    {% for k, w in wiederholungen.items() %}<option value="{{ k }}" {{ 'selected' if v.wiederholung == k }}>{{ w[0] }}</option>{% endfor %}
  </select>
  <label for="notiz">Notiz</label>
  <textarea id="notiz" name="notiz" placeholder="Ort, Uhrzeit, wer kommt mit …">{{ v.notiz }}</textarea>
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ url_for('veranstaltung', vid=v.id) }}">Abbrechen</a>
</form>
<script>
document.getElementById("datum").addEventListener("change", e => {
  if (!e.target.value) return;
  const bis = document.getElementById("bis");
  bis.min = e.target.value;
  if (bis.value && bis.value < e.target.value) bis.value = "";
  for (const [id, tage] of [["vorfrist1", {{ vorfristen[0] }}], ["vorfrist2", {{ vorfristen[1] }}]]) {
    const d = new Date(e.target.value + "T12:00:00");
    d.setDate(d.getDate() - tage);
    document.getElementById(id).value = d.toISOString().slice(0, 10);
  }
});
</script>
<form method="post" data-frage="{{ 'Projekt' if v.bereich == 'pi' else 'Veranstaltung' }} „{{ v.titel }}“ mit allen To-Dos löschen?">
  <button class="warn" name="loeschen" value="1">{{ 'Projekt' if v.bereich == 'pi' else 'Veranstaltung' }} löschen</button>
</form>
{% endblock %}""",

"punkt.html": """{% extends "base.html" %}
{% macro bearbeiten() %}
<form class="karte" method="post">
  <label for="titel" style="margin-top:0">{{ 'Unterpunkt' if eltern else 'To-Do' }}</label>
  <input id="titel" name="titel" value="{{ p.titel }}" required>
  {% if eltern %}
  <div class="zeile">
    <div><label for="menge">Menge</label>
      <input id="menge" name="menge" type="number" step="0.5" min="0" inputmode="decimal" value="{{ '%g'|format(p.menge) if p.menge else 1 }}"></div>
    <div><label for="einheit">Mitnehmen</label>
      <select id="einheit" name="einheit">
        <option value="">fest, nicht rechnen</option>
        <option value="tag" {{ 'selected' if p.einheit == 'tag' }}>pro Tag</option>
        <option value="nacht" {{ 'selected' if p.einheit == 'nacht' }}>pro Nacht</option>
      </select></div>
  </div>
  {% endif %}
  <label for="notiz">Notiz</label>
  <textarea id="notiz" name="notiz" placeholder="Links, Preise, Bestellnummer …">{{ p.notiz }}</textarea>
  {% if p.notiz|links %}<p class="klein">{% for l in p.notiz|links %}<a class="kauf" href="{{ l }}" target="_blank" rel="noopener">{{ l|domain }} öffnen ›</a>{% if not loop.last %} · {% endif %}{% endfor %}</p>{% endif %}
  {% if p.erledigt %}<p class="meta">Erledigt am {{ p.erledigt|datum }}</p>{% endif %}
  <button>Speichern</button>
</form>
{% endmacro %}
{% macro unterpunkte() %}
<div class="karte">
  {% if unter %}
  <div class="kopf"><h2>{{ p.titel }}</h2><span class="meta" data-zaehler="unterliste">{{ unter|selectattr('erledigt')|list|length }}/{{ unter|length }}</span></div>
  {% if mit_mengen %}
  <form method="post" action="{{ url_for('tage_setzen', pid=p.id) }}" style="margin:.2rem 0">
    <label for="tage">Reisetage</label>
    <div class="zeile"><input id="tage" type="number" name="tage" min="1" inputmode="numeric" value="{{ tage or '' }}"
      placeholder="Wie viele Tage?" aria-label="Tage"><button class="zweit">Berechnen</button></div>
    {% if tage %}<p class="klein">{{ tage }} {{ 'Tag' if tage == 1 else 'Tage' }}, {{ tage - 1 }} {{ 'Nacht' if tage == 2 else 'Nächte' }}{{ ' – aus dem Zeitraum der Veranstaltung' if tage_auto }}</p>{% endif %}
  </form>
  {% endif %}
  <ul class="liste" id="unterliste" style="margin-top:.4rem">
  {% for u in unter %}{% set n = anzahl(u, tage) %}
    <li class="{{ 'erledigt' if u.erledigt }}" id="p{{ u.id }}">
      <form class="haken" method="post" action="{{ url_for('haken', pid=u.id) }}"><button aria-label="abhaken"></button></form>
      <a class="text" href="{{ url_for('punkt', pid=u.id) }}"><span class="t">{% if n is not none %}<strong>{{ n }}×</strong> {% endif %}{{ u.titel }}</span>
        {% if u.menge and n is none %}<span class="klein">{{ regel_text(u.menge, u.einheit) }}</span>{% endif %}
        {% if u.notiz|ohne_links %}<span class="klein">{{ u.notiz|ohne_links }}</span>{% endif %}</a>
      {% if u.notiz|links %}<span class="kaeufe">{% for l in u.notiz|links %}<a class="kauf" href="{{ l }}" target="_blank" rel="noopener">{{ l|domain }} ›</a>{% endfor %}</span>{% endif %}
    </li>
  {% endfor %}
  </ul>
  {% else %}<label style="margin-top:0">Unterpunkte, z. B. was in den Koffer kommt</label>{% endif %}
  <form method="post" action="{{ url_for('unterpunkte_dazu', pid=p.id) }}" id="neu" style="margin-top:.6rem">
    <div class="zeile"><input name="titel" placeholder="z. B. Socken 1 pro Tag" autocomplete="off"><button>+</button></div>
  </form>
</div>
{% endmacro %}
{% block inhalt %}
<h1><a href="{{ url_for('punkt', pid=eltern.id) if eltern else url_for('veranstaltung', vid=v.id) }}" style="color:inherit">‹ {{ eltern.titel if eltern else v.titel }}</a></h1>
{% if eltern %}{{ bearbeiten() }}
{% elif unter %}{{ unterpunkte() }}{{ bearbeiten() }}
{% else %}{{ bearbeiten() }}{{ unterpunkte() }}{% endif %}
<form method="post" data-frage="{{ 'Unterpunkt' if eltern else 'To-Do' }} „{{ p.titel }}“{{ ' mit allen Unterpunkten' if unter }} löschen?">
  <button class="warn" name="loeschen" value="1">{{ 'Unterpunkt' if eltern else 'To-Do' }} löschen</button>
</form>
{% endblock %}""",

"notiz.html": """{% extends "base.html" %}
{% block inhalt %}
<h1><a href="{{ url_for('veranstaltung', vid=v.id) }}#notizen" style="color:inherit">‹ {{ v.titel }}</a></h1>
<form class="karte" method="post">
  <label for="text" style="margin-top:0">Notiz vom {{ n.angelegt|datum }}</label>
  <textarea id="text" name="text" required>{{ n.text }}</textarea>
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ url_for('veranstaltung', vid=v.id) }}#notizen">Abbrechen</a>
</form>
<form method="post" data-frage="Notiz löschen?">
  <button class="warn" name="loeschen" value="1">Notiz löschen</button>
</form>
{% endblock %}""",

"sendungen.html": """{% extends "base.html" %}
{% block titel %}Sendungen{% endblock %}
{% block inhalt %}
<div class="karte">
  <div class="kopf"><h2>Unterwegs</h2>
    {% if eingerichtet %}<form method="post" action="{{ url_for('sendungen_abrufen') }}" style="margin:0"
      onsubmit="const b=this.querySelector('button');b.disabled=true;b.textContent='Wird abgerufen …'">
      <button class="zweit" style="margin:0;width:auto;padding:.3rem .8rem;font-size:.9rem">Mails abrufen</button></form>{% endif %}</div>
  {% if meldung %}<p class="hinweis" style="border:1px solid var(--akzent);border-radius:8px;padding:.5rem .7rem">{{ meldung }}</p>{% endif %}
  {% if not eingerichtet %}<p class="dringend">Mailabruf noch nicht eingerichtet – auf dem Server <code>bash /opt/todo/deploy/install.sh --mail</code> ausführen.</p>
  {% elif fehler %}<p class="dringend">Letzter Abruf fehlgeschlagen: {{ fehler }}</p>{% endif %}
  {% if offen %}
  <ul class="liste" style="margin-top:.4rem">
  {% for s in offen %}
    <li class="{{ 'erledigt' if s.angekommen }}">
      <form class="haken" method="post" action="{{ url_for('sendung_haken', sid=s.id) }}"><button aria-label="angekommen"></button></form>
      <a class="text" href="{{ s.link }}" target="_blank" rel="noopener noreferrer"><span class="t">{{ s.shop }}</span>
        <span class="klein">{% if s.status %}<span class="{{ 'dringend' if s.status == 'Problem' }}" style="font-weight:600">{{ s.status }}</span>{% if s.status_zeit %} {{ s.status_zeit|kurzzeit }}{% endif %}{% if s.betreff %} · {% endif %}{% endif %}{{ s.betreff }}</span></a>
      <a class="meta" href="{{ url_for('sendung', sid=s.id) }}" style="text-decoration:none">{{ s.datum|datum }} ›</a>
    </li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Gerade nichts unterwegs.</p>{% endif %}
  {% if abruf %}<p class="klein" style="margin-top:.6rem">Antippen öffnet die Sendungsverfolgung, Haken = angekommen. Zuletzt abgerufen: {{ abruf }}</p>{% endif %}
</div>

<form class="karte" method="post">
  <label for="link" style="margin-top:0">Sendung von Hand eintragen</label>
  <input id="link" name="link" type="url" placeholder="Tracking-Link" required>
  <div class="zeile" style="margin-top:.5rem"><input name="shop" placeholder="Shop / was ist es?" aria-label="Shop"><button>+</button></div>
</form>

{% if da %}
<details class="karte">
  <summary>Angekommen ({{ da|length }})</summary>
  <ul class="liste">
  {% for s in da %}
    <li class="erledigt">
      <form class="haken" method="post" action="{{ url_for('sendung_haken', sid=s.id) }}"><button aria-label="doch nicht angekommen"></button></form>
      <a class="text" href="{{ s.link }}" target="_blank" rel="noopener noreferrer"><span class="t">{{ s.shop }}</span>
        {% if s.betreff %}<span class="klein">{{ s.betreff }}</span>{% endif %}</a>
      <a class="meta" href="{{ url_for('sendung', sid=s.id) }}" style="text-decoration:none">{{ s.angekommen|datum }} ›</a>
    </li>
  {% endfor %}
  </ul>
</details>
{% endif %}
{% endblock %}""",

"sendung.html": """{% extends "base.html" %}
{% block inhalt %}
<h1><a href="{{ url_for('sendungen') }}" style="color:inherit">‹ Sendungen</a></h1>
<form class="karte" method="post">
  <label for="shop" style="margin-top:0">Überschrift{% if not s.titel_fest %} <span class="klein">(automatisch – einfach überschreiben)</span>{% endif %}</label>
  <input id="shop" name="shop" value="{{ s.shop }}" required>
  <label for="link">Tracking-Link</label>
  <input id="link" name="link" type="url" value="{{ s.link }}" required>
  {% if s.betreff %}<p class="klein" style="margin-top:.6rem">Mail vom {{ s.datum|datum }}: {{ s.betreff }}{% if s.absender %} ({{ s.absender }}){% endif %}</p>{% endif %}
  {% if s.nummer %}<p class="klein">Sendungsnummer: {{ s.nummer }}</p>{% endif %}
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ s.link }}" target="_blank" rel="noopener noreferrer">Sendungsverfolgung öffnen</a>
</form>
{% if mails %}
<div class="karte">
  <h2 style="margin-top:0">Verlauf</h2>
  <ul class="liste">
  {% for m in mails %}
    <li><span class="text"><span class="t">{{ m.status or 'Mail' }}</span><span class="klein">{{ m.betreff }}</span></span>
      <span class="meta">{{ m.zeit|kurzzeit }}</span></li>
  {% endfor %}
  </ul>
</div>
{% endif %}
<div class="aktionen">
  <form method="post" data-frage="Sendung löschen?"><button class="warn" name="loeschen" value="1">Löschen</button></form>
  {% if s.absender %}
  <form method="post" data-frage="Mails von {{ s.absender }} künftig ignorieren und alle Sendungen davon löschen?">
    <button class="warn" name="ignorieren" value="1">Absender ignorieren</button></form>
  {% endif %}
</div>
{% endblock %}""",

"ausflug_chips.html": """{% macro ampel(w) %}{{ {'ja': 'gut', 'nein': 'schlecht'}.get(w, 'offen') }}{% endmacro %}
{% macro chips(a) %}
<div class="chips">
  <span class="chip {{ '' if a.fahrzeit else 'offen' }}">{{ a.fahrzeit ~ ' Min.' if a.fahrzeit else 'Fahrzeit ?' }}</span>
  {% if a.dauer %}<span class="chip">{{ dauer[a.dauer] }}</span>{% endif %}
  {% if a.wetter %}<span class="chip">{{ wetter[a.wetter] }}</span>{% endif %}
  <span class="chip {{ ampel(a.karte) }}">Karte: {{ a.karte }}</span>
  <span class="chip {{ {'direkt': 'gut', 'kurz': 'gut', 'weit': 'schlecht'}.get(a.parken, 'offen') }}">Parken: {{ parken.get(a.parken, '?') }}</span>
  <span class="chip {{ ampel(a.hund) }}">Hund: {{ a.hund }}</span>
</div>
{% endmacro %}
{% macro merken(a, zurueck) %}<form method="post" action="{{ url_for('ausflug_merken', aid=a.id) }}" style="margin:0;flex:none">
  <input type="hidden" name="zurueck" value="{{ zurueck }}"><button class="mini {{ '' if a.gemerkt else 'zweit' }}">{{ 'Gemerkt' if a.gemerkt else 'Merken' }}</button></form>{% endmacro %}
{% macro ziel(a) %}{{ (a.name ~ ', ' ~ (a.adresse or a.ort))|urlencode }}{% endmacro %}
{% macro google(a) %}https://www.google.com/maps/search/?api=1&query={{ ziel(a) }}{% endmacro %}
{% macro route(a) %}https://www.google.com/maps/dir/?api=1&destination={{ ziel(a) }}{% endmacro %}""",

"ausfluege.html": """{% extends "base.html" %}
{% from "ausflug_chips.html" import chips, route, google, merken with context %}
{% block titel %}Ausflüge{% endblock %}
{% block inhalt %}
<form class="karte" method="get">
  <div class="kopf"><h2>Ausflüge</h2><a href="{{ url_for('ausfluege_alle') }}">Alle Ziele ({{ gesamt }}) ›</a></div>
  <div style="margin-top:.4rem">
    <label class="check"><input type="checkbox" name="hund" value="1" {{ 'checked' if f.hund }} onchange="this.form.submit()"> Hund kommt mit</label>
    <label class="check"><input type="checkbox" name="drinnen" value="1" {{ 'checked' if f.drinnen }} onchange="this.form.submit()"> Schlechtwetter</label>
  </div>
  <div class="zeile">
    <select name="dauer" aria-label="Dauer" onchange="this.form.submit()">
      <option value="">jede Dauer</option>
      {% for k, t in dauer.items() %}<option value="{{ k }}" {{ 'selected' if f.dauer == k }}>{{ t }}</option>{% endfor %}
    </select>
    <select name="fahrzeit" aria-label="Fahrzeit" onchange="this.form.submit()">
      <option value="">bis 1 Std. Fahrt</option>
      {% for m in (15, 30, 45) %}<option value="{{ m }}" {{ 'selected' if f.fahrzeit == m }}>bis {{ m }} Min.</option>{% endfor %}
    </select>
  </div>
  <noscript><button>Filtern</button></noscript>
</form>

{% if merkliste %}
<div class="karte">
  <h2>Merkliste</h2>
  <ul class="liste">
  {% for a in merkliste %}{% set st = status(a) %}
    <li><a class="text" href="{{ url_for('ausflug', aid=a.id) }}"><span class="t">{{ a.name }}</span>
      <span class="klein">{{ a.ort }}{% if a.fahrzeit %} · {{ a.fahrzeit }} Min.{% endif %} · Karte {{ a.karte }} · Hund {{ a.hund }}
        {%- if st == 'saison' %} · gerade keine Saison{% elif st == 'pause' %} · kürzlich da gewesen{% endif %}</span></a>
      {{ merken(a, request.full_path) }}</li>
  {% endfor %}
  </ul>
</div>
{% endif %}

{% for a in liste %}
<div class="karte">
  <div class="kopf"><h2><a href="{{ url_for('ausflug', aid=a.id) }}" style="color:inherit;text-decoration:none">{{ a.name }}</a></h2>{{ merken(a, request.full_path) }}</div>
  <p class="meta" style="white-space:normal">{{ a.kategorie }} · {{ a.ort }} · {{ 'zuletzt ' ~ (a.letzter|datum) if a.letzter else 'noch nie da gewesen' }} · <a href="{{ google(a) }}" target="_blank" rel="noopener noreferrer" style="color:var(--akzent)">Google-Eintrag</a></p>
  {{ chips(a) }}
  {% if a.parken_info %}<p class="klein">Parken: {{ a.parken_info }}</p>{% endif %}
  {% if a.notiz %}<p class="notiz">{{ a.notiz }}</p>{% endif %}
  <div class="aktionen" style="margin-top:.7rem">
    <a class="knopf zweit" href="{{ route(a) }}" target="_blank" rel="noopener noreferrer">Route</a>
    <form method="post" action="{{ url_for('besuch_dazu', aid=a.id) }}" data-frage="Heute bei „{{ a.name }}“ gewesen? Dann wird es {{ pause_monate }} Monate nicht vorgeschlagen.">
      <button>Waren wir heute</button></form>
  </div>
</div>
{% else %}
<div class="karte"><p class="leer">Nichts passt gerade zu den Filtern{% if pausiert %} ({{ pausiert }} Ziele pausieren nach einem Besuch){% endif %}.</p></div>
{% endfor %}
{% if passend > liste|length %}<a class="knopf zweit" href="{{ url_for('ausfluege', runde=runde + 1, **weiter) }}">Andere Vorschläge</a>{% endif %}
<p class="klein" style="margin-top:.8rem">{{ passend }} von {{ gesamt }} Zielen passen gerade{% if pausiert %}, {{ pausiert }} pausieren nach einem Besuch{% endif %}. Fahrzeiten ab Gernsheim, geschätzt. „?“ = noch nicht bekannt – nach dem Besuch eintragen.</p>
{% endblock %}""",

"ausfluege_alle.html": """{% extends "base.html" %}
{% block titel %}Alle Ausflugsziele{% endblock %}
{% block inhalt %}
<h1><a href="{{ url_for('ausfluege') }}" style="color:inherit">‹ Vorschläge</a></h1>
<form class="karte" method="post">
  <label for="name" style="margin-top:0">Neues Ausflugsziel</label>
  <div class="zeile"><input id="name" name="name" placeholder="z. B. Eiscafé am Rhein" required><button>Anlegen</button></div>
</form>
{% for k in reihenfolge %}
<div class="karte">
  <h2>{{ k }}</h2>
  <ul class="liste">
  {% for a in gruppen[k] %}{% set st = status(a) %}
    <li><a class="text" href="{{ url_for('ausflug', aid=a.id) }}"><span class="t" style="{{ 'color:var(--grau)' if st }}">{{ a.name }}</span>
      <span class="klein">{{ a.ort }}{% if a.fahrzeit %} · {{ a.fahrzeit }} Min.{% endif %} · Karte {{ a.karte }} · Parken {{ parken.get(a.parken, '?') }} · Hund {{ a.hund }}{% if a.gemerkt %} · gemerkt{% endif %}
        {%- if st == 'pause' %} · Pause bis {{ wieder_ab(a.letzter).isoformat()|datum }}{% elif st == 'saison' %} · {{ a.saison|saison }}{% elif st == 'aus' %} · wird nicht vorgeschlagen{% endif %}</span></a>
      {% if a.letzter %}<span class="meta">{{ a.letzter|datum }}</span>{% endif %}</li>
  {% endfor %}
  </ul>
</div>
{% endfor %}
{% endblock %}""",

"ausflug.html": """{% extends "base.html" %}
{% from "ausflug_chips.html" import chips, route, google, merken with context %}
{% block titel %}{{ a.name }}{% endblock %}
{% block inhalt %}
<h1><a href="{{ url_for('ausfluege') }}" style="color:inherit">‹ Ausflüge</a></h1>
{% if besucht and wieder %}<div class="karte hinweis"><p>Besuch eingetragen – {{ a.name }} wird bis {{ wieder.isoformat()|tag }} nicht vorgeschlagen.</p>
  <p class="klein">Wenn ihr gerade dran denkt: Kartenzahlung und Parken unten unter „Angaben bearbeiten“ korrigieren.</p></div>{% endif %}
<div class="karte">
  <div class="kopf"><h2>{{ a.name }}</h2>{{ merken(a, request.path) }}</div>
  <p class="meta" style="white-space:normal">{{ a.kategorie }} · {{ a.adresse or a.ort }}</p>
  {{ chips(a) }}
  {% if a.parken_info %}<p class="klein">Parken: {{ a.parken_info }}</p>{% endif %}
  {% if a.kosten %}<p class="klein">Kosten: {{ a.kosten }}</p>{% endif %}
  {% if a.saison %}<p class="klein">Saison: {{ a.saison|saison }}</p>{% endif %}
  {% if a.notiz %}<p class="notiz">{{ a.notiz }}</p>{% endif %}
  {% if status == 'pause' %}<p class="meta" style="margin-top:.4rem">Wird erst ab {{ wieder.isoformat()|tag }} wieder vorgeschlagen.</p>
  {% elif status == 'saison' %}<p class="meta" style="margin-top:.4rem">Gerade keine Saison – wird wieder vorgeschlagen, wenn offen.</p>
  {% elif status == 'aus' %}<p class="dringend" style="margin-top:.4rem">Wird nicht mehr vorgeschlagen.</p>{% endif %}
  <div class="aktionen" style="margin-top:.7rem">
    <a class="knopf zweit" href="{{ route(a) }}" target="_blank" rel="noopener noreferrer">Route</a>
    <a class="knopf zweit" href="{{ google(a) }}" target="_blank" rel="noopener noreferrer">Google</a>
    {% if a.link %}<a class="knopf zweit" href="{{ a.link }}" target="_blank" rel="noopener noreferrer">Website</a>{% endif %}
  </div>
</div>

<div class="karte" id="besuche">
  <h2>Besuche</h2>
  {% if besuche %}
  <ul class="liste">
  {% for b in besuche %}
    <li><span class="text"><span class="t">{{ b.datum|tag }}</span>{% if b.notiz %}<span class="klein">{{ b.notiz }}</span>{% endif %}</span>
      <form method="post" action="{{ url_for('besuch_loeschen', bid=b.id) }}" data-frage="Besuch vom {{ b.datum|datum }} löschen?" style="margin:0">
        <button class="warn" style="margin:0;width:auto;padding:.2rem .7rem" aria-label="Besuch löschen">×</button></form></li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Noch nicht da gewesen.</p>{% endif %}
  <form method="post" action="{{ url_for('besuch_dazu', aid=a.id) }}" style="margin-top:.6rem">
    <label for="b-datum">Waren wir am</label>
    <input id="b-datum" type="date" name="datum" value="{{ heute }}" max="{{ heute }}">
    <input name="notiz" placeholder="Wie war's? (optional)" aria-label="Notiz zum Besuch" style="margin-top:.5rem">
    <button>Besuch eintragen</button>
  </form>
</div>

<form class="karte" method="post" action="{{ url_for('einplanen', aid=a.id) }}">
  <label for="e-datum" style="margin-top:0">Einplanen – legt eine Veranstaltung mit Adresse, Parken und Kartenzahlung an</label>
  <div class="zeile">
    <input id="e-datum" type="date" name="datum" min="{{ heute }}" required>
    <select name="vorlage" aria-label="Vorlage">
      <option value="">ohne Vorlage</option>
      {% for t in vorlagen %}<option value="{{ t.id }}" {{ 'selected' if t.name == 'Ausflug' }}>{{ t.name }}</option>{% endfor %}
    </select>
  </div>
  <p class="klein">{{ '„Bargeld einstecken“ kommt automatisch dazu. ' if a.karte != 'ja' }}Nach dem Termin abschließen = Besuch wird eingetragen.</p>
  <button class="zweit">Einplanen</button>
</form>

<details class="karte" {{ 'open' if neu }}>
  <summary>Angaben bearbeiten</summary>
  <form method="post">
    <label for="f-name">Name</label><input id="f-name" name="name" value="{{ a.name }}" required>
    <div class="zeile">
      <div><label for="f-kat">Art</label><select id="f-kat" name="kategorie">
        {% for k in kategorien %}<option {{ 'selected' if a.kategorie == k }}>{{ k }}</option>{% endfor %}
        {% if a.kategorie and a.kategorie not in kategorien %}<option selected>{{ a.kategorie }}</option>{% endif %}
      </select></div>
      <div><label for="f-ort">Ort</label><input id="f-ort" name="ort" value="{{ a.ort }}"></div>
    </div>
    <label for="f-adresse">Adresse (für die Route)</label><input id="f-adresse" name="adresse" value="{{ a.adresse }}">
    <div class="zeile">
      <div><label for="f-fahrzeit">Fahrzeit (Min.)</label><input id="f-fahrzeit" name="fahrzeit" type="number" min="0" inputmode="numeric" value="{{ a.fahrzeit or '' }}"></div>
      <div><label for="f-dauer">Dauer</label><select id="f-dauer" name="dauer"><option value="">?</option>
        {% for k, t in dauer.items() %}<option value="{{ k }}" {{ 'selected' if a.dauer == k }}>{{ t }}</option>{% endfor %}</select></div>
    </div>
    <div class="zeile">
      <div><label for="f-karte">Kartenzahlung</label><select id="f-karte" name="karte">
        {% for k in ('ja', 'nein', '?') %}<option value="{{ k }}" {{ 'selected' if a.karte == k }}>{{ k }}</option>{% endfor %}</select></div>
      <div><label for="f-hund">Hund erlaubt</label><select id="f-hund" name="hund">
        {% for k in ('ja', 'nein', '?') %}<option value="{{ k }}" {{ 'selected' if a.hund == k }}>{{ k }}</option>{% endfor %}</select></div>
    </div>
    <div class="zeile">
      <div><label for="f-parken">Parken</label><select id="f-parken" name="parken">
        {% for k, t in parken.items() %}<option value="{{ k }}" {{ 'selected' if a.parken == k }}>{{ t }}</option>{% endfor %}</select></div>
      <div><label for="f-wetter">Drinnen/draußen</label><select id="f-wetter" name="wetter"><option value="">?</option>
        {% for k, t in wetter.items() %}<option value="{{ k }}" {{ 'selected' if a.wetter == k }}>{{ t }}</option>{% endfor %}</select></div>
    </div>
    <label for="f-parken-info">Parken – Details</label><input id="f-parken-info" name="parken_info" value="{{ a.parken_info }}" placeholder="z. B. Parkhaus, kostenlos, Automat nur Münzen">
    <label for="f-kosten">Kosten</label><input id="f-kosten" name="kosten" value="{{ a.kosten }}" placeholder="z. B. Erw. 10 €, Kind frei">
    <label for="f-saison">Saison (Monate, leer = ganzjährig)</label><input id="f-saison" name="saison" value="{{ a.saison }}" placeholder="z. B. 4-10 für April bis Oktober">
    <label for="f-link">Website</label><input id="f-link" name="link" value="{{ a.link }}" inputmode="url" autocomplete="off">
    <label for="f-notiz">Notiz</label><textarea id="f-notiz" name="notiz">{{ a.notiz }}</textarea>
    <button>Speichern</button>
  </form>
</details>

<div class="aktionen">
  <form method="post" action="{{ url_for('ausflug_aus', aid=a.id) }}"><button class="zweit">{{ 'Wieder vorschlagen' if a.aus else 'Nicht mehr vorschlagen' }}</button></form>
  <form method="post" data-frage="„{{ a.name }}“ mit allen Besuchen löschen?"><button class="warn" name="loeschen" value="1">Löschen</button></form>
</div>
{% endblock %}""",

"events.html": """{% extends "base.html" %}
{% block titel %}Events{% endblock %}
{% macro zeile(e, mit_datum=False) %}
    <li><a class="text" href="{{ url_for('event', eid=e.id) }}"><span class="t">{{ e.titel }}</span>
      <span class="klein">{% if mit_datum %}{{ e|zeitraum }} · {% endif %}{{ e.ort }} · {{ e.minuten }} Min.{% if e.zeit %} · {{ e.zeit }}{% endif %} · {{ event_kategorien[e.kategorie] }}
        {%- if e.bis and not mit_datum %} · bis {{ e.bis|tag }}{% endif %}{% if e.veranstaltung_id %} · eingeplant{% endif %}</span></a>
      <form method="post" action="{{ url_for('event_merken', eid=e.id) }}" style="margin:0;flex:none"><input type="hidden" name="zurueck" value="{{ request.full_path }}"><button class="mini {{ '' if e.gemerkt else 'zweit' }}">{{ 'Gemerkt' if e.gemerkt else 'Merken' }}</button></form></li>
{% endmacro %}
{% block inhalt %}
<div class="karte">
  <div class="kopf"><h2>Events</h2>
    <form method="post" action="{{ url_for('events_abrufen') }}" style="margin:0"><button class="mini zweit" {{ 'disabled' if laeuft }}>{{ 'Wird abgerufen …' if laeuft else 'Aktualisieren' }}</button></form></div>
  {% macro wahl(text, ziel, an) %}<a class="chip {{ 'an' if an }}" href="{{ ziel }}" {{ 'aria-current=true' if an }}>{{ text }}</a>{% endmacro %}
  <div class="filter"><span class="klein">Wann</span><div class="chips">
    {% for k, t in zeitraeume.items() %}{{ wahl(t, filter_url(zeit=k), f.zeit == k) }}{% endfor %}</div></div>
  <div class="filter"><span class="klein">Entfernung</span><div class="chips">
    {% for m in (15, 30, 45, 0) %}{{ wahl('bis ' ~ (m or 60) ~ ' Min.', filter_url(fahrzeit=m), f.fahrzeit == m) }}{% endfor %}</div></div>
  <div class="filter"><span class="klein">Wo</span><div class="chips">
    {% for k, t in (('', 'egal'), ('drinnen', 'drinnen'), ('draussen', 'draußen')) %}{{ wahl(t, filter_url(wo=k), f.wo == k) }}{% endfor %}</div></div>
  <div class="filter"><span class="klein">Art (mehrere möglich)</span><div class="chips">
    {{ wahl('alle', filter_url(kat=[]), not f.kat) }}
    {% for k, t in event_kategorien.items() %}{% set an = k in f.kat %}{% if an or je_art[k] %}{{ wahl(t ~ ' ' ~ je_art[k], filter_url(kat=(f.kat|reject('equalto', k)|list) if an else f.kat + [k]), an) }}{% endif %}{% endfor %}</div></div>
  <p class="klein" style="margin:.5rem 0 0">{{ anzahl }} {{ 'Termin' if anzahl == 1 else 'Termine' }}
    {%- if kurze %} · {{ kurze }} {{ 'mit' if f.kurz else 'ausgeblendet:' }} höchstens 3 Std. bei über 30 Min. Fahrt · <a href="{{ filter_url(kurz=not f.kurz) }}">{{ 'ausblenden' if f.kurz else 'anzeigen' }}</a>{% endif %}</p>
  {% if laeuft %}<p class="klein" style="margin-top:.5rem">Der erste Abruf dauert etwa 15 Minuten, danach geht es schneller. Seite später neu laden.</p>{% endif %}
  {% if aussortiert %}<p class="klein" style="margin:.3rem 0 0"><a href="{{ url_for('events_aussortiert') }}">{{ aussortiert }} aussortiert – ansehen</a></p>{% endif %}
  {% if ki.fehler %}<p class="dringend">KI-Durchsicht zuletzt unvollständig ({{ ki.wann|kurzzeit }}), die Stichwörter gelten weiter.</p>{% endif %}
  {% if fehler %}<p class="dringend">Zuletzt nicht lesbar: {{ fehler|join(', ') }} – die bisherigen Termine bleiben stehen.</p>{% endif %}
</div>

{% if gemerkt %}
<div class="karte"><h2>Gemerkt</h2><ul class="liste">{% for e in gemerkt %}{{ zeile(e, True) }}{% endfor %}</ul>
  <p class="klein" style="margin-top:.5rem">Drei Tage vorher kommt eine Erinnerung aufs Handy.</p></div>
{% endif %}

{% for tag_, liste in tage %}
<div class="karte"><h2>{{ tag_|tag }} <span class="meta" style="font-weight:normal">{{ tag_|abstand }}{% if tag_ in wetter_tage %} · {{ wetter_tage[tag_] }}{% endif %}</span></h2>
  <ul class="liste">{% for e in liste %}{{ zeile(e) }}{% endfor %}</ul></div>
{% else %}
{% if not lange %}<div class="karte"><p class="leer">{{ 'Nichts gefunden – andere Filter probieren.' if zuletzt else 'Noch nichts abgerufen – „Aktualisieren“ antippen.' }}</p></div>{% endif %}
{% endfor %}

{% if lange %}
<details class="karte" {{ 'open' if not tage }}><summary>Läuft länger ({{ lange|length }})</summary>
  <ul class="liste">{% for e in lange %}{{ zeile(e, True) }}{% endfor %}</ul></details>
{% endif %}

{% if status %}
<details class="karte"><summary>Quellen (Stand {{ zuletzt|kurzzeit }})</summary>
  <ul class="liste">
  {% for n, s in status.items() %}<li><span class="text" style="flex:1;min-width:0">{{ n }}<span class="klein {{ 'dringend' if s.fehler }}">{{ s.fehler or (s.anzahl ~ ' Termine, ' ~ s.neu ~ ' neu') }}</span></span><span class="meta">{{ s.wann|kurzzeit }}</span></li>{% endfor %}
  <li><a class="text" href="{{ url_for('events_staedte') }}">Stadtkalender im Umkreis ›</a></li>
  </ul></details>
{% endif %}
<details class="karte"><summary>Gemerkte Events im Handykalender</summary>
  <p class="klein">Einmal abonnieren, danach erscheinen gemerkte Events von selbst im Kalender. Bis eine Änderung ankommt, können je nach Kalender-App einige Stunden vergehen.</p>
  <div class="aktionen"><a class="knopf" href="{{ kalender|replace('https://', 'webcal://') }}">Am iPhone oder Mac abonnieren</a></div>
  <p class="klein">Google Kalender (geht nur am PC): „Weitere Kalender“ › „Per URL“ und diese Adresse einfügen. Nicht weitergeben, wer sie kennt, sieht deine gemerkten Events:</p>
  <input readonly value="{{ kalender }}" onclick="this.select()" aria-label="Kalender-Adresse">
</details>
<p class="klein">„drinnen“ und „draußen“ sind aus Titel und Veranstaltungsort geschätzt; was unklar ist, erscheint nur unter „egal“. Wetter für Gernsheim von <a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Open-Meteo</a>.</p>
<p class="klein">Fahrzeiten ab Gernsheim ohne Stau. Wird donnerstags um 8 Uhr aktualisiert, danach kommt die Wochenübersicht. Vor dem Losfahren kurz beim Veranstalter prüfen.</p>
{% endblock %}""",

"events_aussortiert.html": """{% extends "base.html" %}
{% block titel %}Aussortiert{% endblock %}
{% macro liste(zeilen) %}<ul class="liste">{% for e in zeilen %}
  <li><a class="text" href="{{ url_for('event', eid=e.id) }}"><span class="t">{{ e.titel }}</span>
    <span class="klein">{% if e.grund %}{{ e.grund }} · {% endif %}{{ e.datum|tag }}{% if e.tage > 1 %} und {{ e.tage - 1 }} weitere{% endif %} · {{ e.ort }} · {{ e.minuten }} Min.</span></a>
    <form method="post" action="{{ url_for('event_aus', eid=e.id) }}" style="margin:0;flex:none"><input type="hidden" name="zurueck" value="{{ request.path }}"><button class="mini zweit">Zurückholen</button></form></li>
{% endfor %}</ul>{% endmacro %}
{% block inhalt %}
<h1><a href="{{ url_for('events') }}" style="color:inherit">‹ Events</a></h1>
<div class="karte"><h2>Von der KI aussortiert</h2>
  <p class="klein">{% if not aktiv %}Noch nicht eingerichtet, es gelten nur die Stichwörter.{% else %}Neue Titel sieht Claude Haiku einmal durch. Was du zurückholst, ausblendest oder merkst, dient beim nächsten Mal als Beispiel.{% endif %}
  {% if stand.wann %}Zuletzt {{ stand.wann|kurzzeit }}: {{ stand.geprueft }} geprüft, {{ stand.raus }} aussortiert.{% endif %}</p>
  {% if stand.fehler %}<p class="dringend">{{ stand.fehler }}</p>{% endif %}
  {% if ki %}{{ liste(ki) }}{% else %}<p class="leer">Nichts aussortiert.</p>{% endif %}</div>
{% if hand %}<div class="karte"><h2>Von dir ausgeblendet</h2>{{ liste(hand) }}</div>{% endif %}
{% endblock %}""",

"events_staedte.html": """{% extends "base.html" %}
{% block titel %}Stadtkalender{% endblock %}
{% block inhalt %}
<h1><a href="{{ url_for('events') }}" style="color:inherit">‹ Events</a></h1>
<div class="karte"><h2>Stadtkalender</h2>
  <p class="klein">{{ gut }} von {{ zeilen|length }} Stadtkalendern sind lesbar. Die Zahl rechts sind die Termine, die daraus übernommen wurden; doppelte aus anderen Quellen zählen nicht mit. Kalender mit 0 haben gerade nichts Passendes.</p>
  <ul class="liste">
  {% for n, a, zahl in zeilen %}
    <li><span class="text" style="flex:1;min-width:0">{{ n }}<span class="klein {{ 'dringend' if a.fehler }}">{{ a.fehler or (a.weg or 'noch nicht abgerufen') }}{% if a.passend is defined and not a.fehler %} · {{ a.passend }} passend{% endif %}</span></span>
      <span class="meta">{{ zahl }}</span>
      {% if a.seite %}<a class="kauf" href="{{ a.seite }}" target="_blank" rel="noopener noreferrer">Kalender ›</a>{% endif %}</li>
  {% endfor %}
  </ul></div>
{% endblock %}""",

"event.html": """{% extends "base.html" %}
{% block titel %}{{ e.titel }}{% endblock %}
{% block inhalt %}
<h1><a href="{{ zurueck_ }}" style="color:inherit">‹ Events</a></h1>
<div class="karte">
  <h2>{{ e.titel }}</h2>
  <p><strong>{{ e|zeitraum }}</strong>{% if e.zeit %} · {{ e.zeit }}{% endif %}</p>
  <p>{% if e.adresse %}{{ e.adresse }}, {% endif %}{{ e.plz }} {{ e.ort }}</p>
  <div class="chips"><span class="chip">{{ event_kategorien[e.kategorie] }}</span><span class="chip">{{ e.minuten }} Min.</span>{% if wo %}<span class="chip">wohl {{ wetter[wo] }}</span>{% endif %}</div>
  {% if e.datum in wetter_tage %}<p>Wetter: {{ wetter_tage[e.datum] }}</p>{% endif %}
  {% if e.text %}<p class="notiz">{{ e.text }}{{ ' …' if e.text|length == 600 }}</p>{% endif %}
  <p class="klein">Quelle: {{ e.quelle }}</p>
  {% if ki_raus %}<p class="klein">Von der KI aussortiert{% if ki_raus.grund %}: {{ ki_raus.grund }}{% endif %}</p>{% endif %}
  <div class="aktionen" style="margin-top:.7rem">
    {% if e.link %}<a class="knopf" href="{{ e.link }}" target="_blank" rel="noopener noreferrer">Zur Seite</a>{% endif %}
    <a class="knopf zweit" href="https://www.google.com/maps/dir/?api=1&destination={{ (e.adresse ~ ', ' ~ e.plz ~ ' ' ~ e.ort)|urlencode }}" target="_blank" rel="noopener noreferrer">Route</a>
  </div>
</div>

{% if e.veranstaltung_id %}
<div class="karte hinweis"><a href="{{ url_for('veranstaltung', vid=e.veranstaltung_id) }}" style="color:var(--akzent)">Eingeplant – zur Veranstaltung ›</a></div>
{% else %}
<form class="karte" method="post" action="{{ url_for('event_einplanen', eid=e.id) }}">
  <h2>Einplanen</h2>
  <div class="zeile">
    <input type="date" name="datum" value="{{ tag_vorschlag }}" min="{{ tag_vorschlag }}" {% if e.bis %}max="{{ e.bis }}"{% endif %} required aria-label="Tag">
    <select name="vorlage" aria-label="Vorlage"><option value="">ohne Vorlage</option>
      {% for t in vorlagen %}<option value="{{ t.id }}" {{ 'selected' if t.name == 'Ausflug' }}>{{ t.name }}</option>{% endfor %}</select>
  </div>
  <button>Als Veranstaltung übernehmen</button>
</form>
{% endif %}

{% if tipps %}
<div class="karte"><h2>In der Nähe</h2>
  <p class="klein">Aus deinen Ausflügen, falls ihr es verbinden wollt:</p>
  <ul class="liste">{% for km, a in tipps %}<li><a class="text" href="{{ url_for('ausflug', aid=a.id) }}">{{ a.name }}
    <span class="klein">{{ a.kategorie }} · {{ a.ort }} · {{ 'im selben Ort' if km < 2 else 'ca. ' ~ km ~ ' km' }}{% if a.wetter %} · {{ wetter[a.wetter] }}{% endif %}</span></a></li>{% endfor %}</ul></div>
{% endif %}

<div class="aktionen">
  <form method="post" action="{{ url_for('event_merken', eid=e.id) }}"><button class="zweit">{{ 'Nicht mehr merken' if e.gemerkt else 'Merken' }}</button></form>
  <form method="post" action="{{ url_for('event_aus', eid=e.id) }}"><button class="{{ 'zweit' if e.aus or ki_raus else 'warn' }}">{{ 'Zurückholen' if e.aus or ki_raus else 'Ausblenden' }}</button></form>
</div>
{% endblock %}""",

"pi.html": """{% extends "base.html" %}
{% block titel %}Pi-Projekte{% endblock %}
{% block inhalt %}
<div class="karte">
  {% if offen %}
  <ul class="liste">
  {% for v in offen %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}
      <span class="klein">{{ v.notiz.split('\n')[0]|truncate(110) if v.notiz else '' }}{% if v.notizen %} · {{ v.notizen }} {{ 'Notiz' if v.notizen == 1 else 'Notizen' }}{% endif %}</span>
      {% if schritte[v.id] %}<span class="klein schritte">Als Nächstes: {{ schritte[v.id]|join(', ') }}</span>{% endif %}
      {% if v.gesamt %}<div class="balken"><i style="width:{{ (100 * v.fertig / v.gesamt)|round|int }}%"></i></div>{% endif %}</a>
      {% if v.gesamt %}<span class="meta">{{ v.fertig }}/{{ v.gesamt }}</span>{% endif %}</li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Keine offenen Pi-Projekte.</p>{% endif %}
</div>

{% if einkauf %}
<details class="karte" id="einkauf">
  <summary>Einkaufsliste ({{ einkauf|length }} offen)</summary>
  {% for projekt, punkte in einkauf|groupby('vid') %}
  <h2 style="margin-top:.8rem">{{ punkte[0].projekt }}</h2>
  <ul class="liste">
  {% for p in punkte %}
    <li><a class="text" href="{{ url_for('punkt', pid=p.id) }}"><span class="t">{{ p.titel }}</span><span class="klein">{{ p.notiz|ohne_links }}</span></a>
      <span class="kaeufe">{% for l in p.notiz|links %}<a class="kauf" href="{{ l }}" target="_blank" rel="noopener">{{ l|domain }} ›</a>{% endfor %}</span></li>
  {% endfor %}
  </ul>
  {% endfor %}
  <p class="klein">Gekauft? Im Projekt abhaken, dann verschwindet es hier. Preise: Stand 20.12.2026.</p>
</details>
{% endif %}

<form class="karte" method="post">
  <label for="titel" style="margin-top:0">Neues Pi-Projekt</label>
  <div class="zeile"><input id="titel" name="titel" placeholder="z. B. Wetterstation im Garten" required><button>Anlegen</button></div>
</form>

{% if fertig %}
<details class="karte">
  <summary>Abgeschlossen ({{ fertig|length }})</summary>
  <ul class="liste">
  {% for v in fertig %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}</a>
      <span class="meta">{{ v.abgeschlossen|datum }}</span></li>
  {% endfor %}
  </ul>
</details>
{% endif %}
{% endblock %}""",

"vorlagen.html": """{% extends "base.html" %}
{% block inhalt %}
<div class="karte">
  {% if vorlagen %}
  <ul class="liste">
  {% for t in vorlagen %}
    <li><a class="text" href="{{ url_for('vorlage', vid=t.id) }}">{{ t.name }}
      <span class="klein">{% for titel, unter in gliedern(t.punkte) %}{{ titel }}{% if unter %} ({{ unter|length }}){% endif %}{{ ', ' if not loop.last }}{% else %}noch leer{% endfor %}</span></a></li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Noch keine Vorlagen.</p>{% endif %}
</div>
<form class="karte" method="post">
  <label for="name" style="margin-top:0">Neue Vorlage</label>
  <div class="zeile"><input id="name" name="name" placeholder="z. B. Dienstreise" required><button>Anlegen</button></div>
</form>
{% endblock %}""",

"vorlage.html": """{% extends "base.html" %}
{% block inhalt %}
<form class="karte" method="post">
  <label for="name" style="margin-top:0">Vorlage</label>
  <input id="name" name="name" value="{{ v.name }}" required>
  <label for="punkte">Ein To-Do pro Zeile, Unterpunkte mit „-“ davor, Mengen z. B. „- Socken 1 pro Tag“</label>
  <textarea id="punkte" name="punkte" rows="14" placeholder="Koffer packen&#10;- Socken 1 pro Tag&#10;- Schlafshirt pro Nacht&#10;- Ladekabel" {{ 'autofocus' if not v.punkte }}>{{ v.punkte }}</textarea>
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ url_for('vorlagen') }}">Abbrechen</a>
</form>
<form method="post" data-frage="Vorlage „{{ v.name }}“ löschen?">
  <button class="warn" name="loeschen" value="1">Vorlage löschen</button>
</form>
{% endblock %}""",
}

app.jinja_loader = DictLoader(TEMPLATES)

# ---------------------------------------------------------------- Erinnerungen per ntfy

NACHHOLEN = 2  # Tage: war der Server am Fristtag aus, wird die Erinnerung so lange nachgeholt


def push(titel, text, link=None, wichtig=False):
    if not NTFY_THEMA:
        print("NTFY_THEMA fehlt – keine Nachricht gesendet.")
        return False
    nachricht = {"topic": NTFY_THEMA, "title": titel, "message": text, "priority": 4 if wichtig else 3,
                 "tags": ["date"]}
    if link:
        nachricht["click"] = link
    anfrage = urllib.request.Request(NTFY_SERVER + "/", data=json.dumps(nachricht).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(anfrage, timeout=15) as antwort:
            return antwort.status == 200
    except OSError as fehler:
        print(f"ntfy nicht erreichbar: {fehler}")
        return False


def erinnern():
    """Eine Nachricht je fälliger Vorfrist bzw. Termin – nur bei offenen To-Dos und jede nur einmal."""
    tag_heute = heute()
    von = (tag_heute - timedelta(days=NACHHOLEN)).isoformat()
    offen = db().execute(LISTE_SQL.format("", "v.datum, v.id"), ("%",)).fetchall()
    gesendet = 0
    for v in offen:
        if not v["datum"] or v["gesamt"] == v["fertig"]:
            continue
        for art, termin in (("1. Vorfrist", v["vorfrist1"]), ("2. Vorfrist", v["vorfrist2"]), ("Termin", v["datum"])):
            if not termin or not (von <= termin <= tag_heute.isoformat()):
                continue
            if db().execute("SELECT 1 FROM erinnert WHERE veranstaltung_id = ? AND art = ? AND termin = ?",
                            (v["id"], art, termin)).fetchone():
                continue
            punkte = [r["titel"] for r in db().execute(
                "SELECT titel FROM punkt WHERE veranstaltung_id = ? AND eltern_id IS NULL AND erledigt IS NULL ORDER BY id",
                (v["id"],))]
            liste = "\n".join(f"– {t}" for t in punkte[:8]) + (f"\n+ {len(punkte) - 8} weitere" if len(punkte) > 8 else "")
            if art == "Termin":
                if termin == tag_heute.isoformat():
                    titel = f"Heute: {v['titel']}"
                elif v["bis"] and v["bis"] >= tag_heute.isoformat():
                    titel = f"Läuft: {v['titel']}"
                else:
                    titel = f"Termin war: {v['titel']}"
            else:
                titel = f"{art}: {v['titel']}"
            text = f"{zeitraum(v)} ({abstand(v['datum'])}) – {len(punkte)} offen:\n{liste}"
            link = f"{BASE_URL}/v/{v['id']}" if BASE_URL else None
            if push(titel, text, link, wichtig=(art == "Termin")):
                db().execute("INSERT INTO erinnert (veranstaltung_id, art, termin) VALUES (?, ?, ?)",
                             (v["id"], art, termin))
                db().commit()
                gesendet += 1
    print(f"{gesendet} Erinnerung(en) gesendet.")


def taeglich():
    """Alles, was der Timer um 8 Uhr erledigt. Ein Fehler hält die übrigen Schritte nicht auf und wird per ntfy gemeldet."""
    fehler = []
    for name, schritt in (("Folgetermine", reihen_fortsetzen), ("Erinnerungen", erinnern), ("Event-Erinnerungen", events_erinnern),
                          ("Event-Abruf", lambda: events_holen() if events_faellig() else "nicht fällig"),
                          ("KI-Durchsicht", events_ki), ("Wochenübersicht", events_wochenuebersicht)):
        try:
            print(f"{name}: {schritt()}")
        except Exception as f:
            traceback.print_exc()
            db().rollback()
            fehler.append(f"– {name}: {type(f).__name__}: {f}"[:300])
    if fehler:
        push("To-Do: Fehler im täglichen Lauf", "\n".join(fehler))
    return not fehler


# Datenbank anlegen bzw. ergänzen – erst hier, wenn alle Konstanten bekannt sind
with app.app_context():
    einrichten(db())
    # Termine aus Arten, die es nicht mehr gibt (z. B. Fastnacht); schon eingeplante bleiben unter „Feste & Märkte“
    arten = f"({', '.join('?' * len(quellen.KATEGORIEN))})"
    db().execute(f"DELETE FROM event WHERE veranstaltung_id IS NULL AND kategorie NOT IN {arten}", tuple(quellen.KATEGORIEN))
    db().execute(f"UPDATE event SET kategorie = 'feste' WHERE kategorie NOT IN {arten}", tuple(quellen.KATEGORIEN))
    db().commit()


if __name__ == "__main__":
    befehl = sys.argv[1] if len(sys.argv) > 1 else ""
    if befehl == "erinnern":
        with app.app_context():
            sys.exit(0 if taeglich() else 1)
    elif befehl == "events":
        with app.app_context():
            events_holen()
            print(f"KI-Durchsicht: {events_ki()}")
    elif befehl == "ki":  # „ki alles“ prüft auch schon Beurteiltes neu
        with app.app_context():
            print(events_ki(sys.argv[2:] == ["alles"]))
    elif befehl == "mails":
        with app.app_context():
            print(f"{mails_abrufen()} neue Sendung(en).")
    elif befehl == "testpush":
        sys.exit(0 if push("To-Do", "Testnachricht – Erinnerungen kommen hier an.", BASE_URL or None) else 1)
    else:
        app.run(debug=True, port=int(os.environ.get("PORT", 5070)))
