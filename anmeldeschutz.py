"""Schutz der Anmeldung (gleiche Datei in Finanzen, To-Do, Froster und Vereinsapp).

- Sperre: nach MAX Fehlversuchen je Internetadresse FENSTER Sekunden Pause (im Speicher, je gunicorn-Worker).
- sicheres_ziel(): Weiterleitung nach dem Login nur auf die eigene Seite.
- einrichten(app): Schutz-Kopfzeilen; ändernde Anfragen von fremden Seiten -> 403. Die anderen *.kartengriese.de-Apps
  zählen hier als fremd, SameSite-Cookies allein lassen sie durch.
"""
import ipaddress
import re
import threading
import time

from flask import request

MAX, FENSTER = 8, 15 * 60
MELDUNG = "Zu viele Fehlversuche. Bitte in 15 Minuten noch einmal."
_versuche, _lock = {}, threading.Lock()


def _adresse():
    """Adresse des Besuchers: letzter Eintrag in X-Forwarded-For (den setzt nginx, frühere kann jeder erfinden)."""
    roh = (request.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or request.remote_addr or "")
    try:
        ip = ipaddress.ip_address(roh)
    except ValueError:
        return roh
    return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)   # IPv6: ganzer Anschluss


def _aktuelle(adresse):
    grenze = time.monotonic() - FENSTER
    return [t for t in _versuche.get(adresse, ()) if t > grenze]


def gesperrt():
    with _lock:
        return len(_aktuelle(_adresse())) >= MAX


def fehlversuch():
    with _lock:
        a = _adresse()
        _versuche[a] = _aktuelle(a) + [time.monotonic()]
        if len(_versuche) > 5000:   # Abgelaufene wegwerfen, damit der Speicher nicht wächst
            for k in [k for k in _versuche if not _aktuelle(k)]:
                del _versuche[k]


def erfolg():
    with _lock:
        _versuche.pop(_adresse(), None)


def sicheres_ziel(ziel, sonst="/"):
    """Nur Pfade dieser Seite: kein //fremd, kein Backslash, keine Steuerzeichen (Browser machen aus /<Tab>/x ein //x)."""
    return ziel if re.fullmatch(r"/(?!/)[^\\\x00-\x20\x7f]*", ziel or "") else sonst


def einrichten(app):
    @app.before_request
    def _fremde_anfrage():
        if request.method not in ("GET", "HEAD", "OPTIONS") \
                and request.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            return "Anfrage von einer fremden Seite abgelehnt.", 403

    @app.after_request
    def _kopfzeilen(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'; base-uri 'self'")
        return resp
