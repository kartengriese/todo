"""Zuhause – die gesammelte Seite (/zuhause): holt den Stand anderer Apps.

Neue App anbinden: Sie bekommt eine JSON-Adresse, die nur mit dem Kopf X-Display-Key antwortet (Vorbild: /stand.json in
Froster), hier eine Funktion wie froster() und in zuhause.html eine Karte.
Hausautomatisierung: läuft im Heimnetz, der Server kommt dort nicht hin – die Werte müssen von zu Hause geschickt werden.
"""
import json
import os
import time
import urllib.request

FROSTER_URL = os.environ.get("FROSTER_URL", "https://froster.kartengriese.de").rstrip("/")
FRISCH = 60  # Sekunden, so lange gilt eine Antwort (auch ein Fehler, damit die Seite dann nicht jedes Mal wartet)

_stand = {}  # Adresse -> {"zeit": wann gefragt, "daten": letzte gute Antwort, "ok": letzter Versuch geklappt}


def holen(adresse):
    """(Daten oder None, aktuell?) – klappt es nicht, kommt die letzte gute Antwort mit aktuell = False."""
    s = _stand.setdefault(adresse, {"zeit": 0, "daten": None, "ok": False})
    if time.time() - s["zeit"] > FRISCH:
        s["zeit"] = time.time()
        try:
            anfrage = urllib.request.Request(adresse, headers={"X-Display-Key": os.environ.get("DISPLAY_SCHLUESSEL", "")})
            with urllib.request.urlopen(anfrage, timeout=3) as antwort:
                s["daten"], s["ok"] = json.load(antwort), True
        except (OSError, ValueError) as fehler:
            s["ok"] = False
            print(f"Zuhause: {adresse} nicht erreichbar: {fehler}")
    return s["daten"], s["ok"]


def froster(heute):
    """Stand der Gefriertruhe; vergangene Essen fallen auch aus einer älteren Antwort raus."""
    daten, aktuell = holen(FROSTER_URL + "/stand.json")
    if daten:
        daten = daten | {"essen": [e for e in daten.get("essen", []) if e["datum"] >= heute]}
    return {"url": FROSTER_URL, "daten": daten, "aktuell": aktuell}
