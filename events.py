"""Veranstaltungen aus dem Umkreis einsammeln – Seiten holen und auslesen.

Hier steht nur das Auslesen, ohne Datenbank: jede Quelle ist eine Funktion, die eine Liste von Terminen liefert.
Speichern, Anzeigen und Melden macht todo.py. Eine neue Quelle = neue Funktion + Eintrag in QUELLEN.

Regeln beim Abruf: robots.txt wird beachtet, zwischen zwei Anfragen liegt eine Pause, Detailseiten werden
eine Woche lang zwischengespeichert.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import date, timedelta
from urllib.parse import urljoin, urlsplit

AGENT = "TodoEvents/1.0 (privater Terminkalender; info@kartengriese.de)"
PAUSE = 0.7           # Sekunden zwischen zwei Anfragen
MAX_MINUTEN = 60      # Umkreis: Fahrzeit mit dem Auto ab Gernsheim
MAX_TERMINE = 8       # je Veranstaltung höchstens so viele einzelne Termine
MAX_ALTER = 5         # Kindertheater „(7+)“ erst ab mehr als diesem Alter weglassen

KATEGORIEN = {"feste": "Feste & Märkte", "burg": "Burg & Mittelalter", "familie": "Familie & Kinder",
              "boerse": "Börsen & Messen", "floh": "Flohmarkt"}


# ---------------------------------------------------------------- Holen

class Holer:
    """Holt Seiten höflich: robots.txt, Pause, klare Kennung."""

    def __init__(self, seiten=None):
        self.robots, self.letzte = {}, 0
        self.seiten = seiten  # Zwischenspeicher für Detailseiten: hat lesen(url) und schreiben(url, daten)

    def _laden(self, url):
        warten = self.letzte + PAUSE - time.monotonic()
        if warten > 0:
            time.sleep(warten)
        anfrage = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "de"})
        try:
            with urllib.request.urlopen(anfrage, timeout=30) as antwort:
                return antwort.read(8_000_000).decode(antwort.headers.get_content_charset() or "utf-8", "replace")
        finally:
            self.letzte = time.monotonic()

    def erlaubt(self, url):
        teile = urlsplit(url)
        if teile.netloc not in self.robots:
            regeln = urllib.robotparser.RobotFileParser()
            try:
                regeln.parse(self._laden(f"{teile.scheme}://{teile.netloc}/robots.txt").splitlines())
            except urllib.error.HTTPError as fehler:
                if fehler.code in (401, 403) or fehler.code >= 500:
                    raise
                regeln.allow_all = True  # keine robots.txt = keine Einschränkung
            self.robots[teile.netloc] = regeln
        return self.robots[teile.netloc].can_fetch(AGENT, url)

    def __call__(self, url):
        if not self.erlaubt(url):
            raise PermissionError(f"robots.txt verbietet {url}")
        try:
            return self._laden(url)
        except TimeoutError:  # langsame Stadtseiten: ein zweiter Versuch
            return self._laden(url)


def suppe(html):
    from bs4 import BeautifulSoup  # erst hier: die App läuft auch, wenn das Paket (noch) fehlt
    return BeautifulSoup(html, "html.parser")


def sauber(text):
    return re.sub(r"\s+", " ", (text or "").replace("\u00ad", "")).strip()


def text_aus(knoten):
    return sauber(knoten.get_text(" ")) if knoten else ""


def ld_json(s):
    """Alle schema.org-Angaben einer Seite als flache Liste."""
    liste = []
    for skript in s.find_all("script", type="application/ld+json"):
        try:
            daten = json.loads(skript.string or "", strict=False)
        except ValueError:
            continue
        liste += daten if isinstance(daten, list) else [daten]
    return [d for d in liste if isinstance(d, dict)]


# ---------------------------------------------------------------- Ort und Fahrzeit

def norm(name):
    """'Bad Homburg v.d.H.' und 'Bad Homburg vor der Höhe' -> 'bad homburg'"""
    n = sauber(name).casefold()
    n = re.sub(r"\(.*?\)", " ", n)
    n = re.sub(r"\s+(am|an der|an den|a\.|vor der|v\.\s?d\.|v\.|im|in der|i\.|bei|ob der)\s*\S*.*$", "", n)
    return worte(n)


def worte(text):
    """Nur Buchstaben und Ziffern, klein, ohne Umlaute – zum Vergleichen von Titeln."""
    n = sauber(text).casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        n = n.replace(a, b)
    return re.sub(r"[^a-z0-9]+", " ", n).strip()


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "orte.json"), encoding="utf-8") as _f:
    ORTE = json.load(_f)


def fahrzeit(plz, ort, titel="", nur_hessen=False):
    """Minuten ab Gernsheim, oder None = außerhalb bzw. Ort unbekannt.
    nur_hessen: 'Neustadt' ohne PLZ meint dann nicht das an der Weinstraße."""
    plz = (plz or "").strip()
    if plz in ORTE["plz"]:
        return ORTE["plz"][plz]
    if ort:
        n = norm(ort)
        if nur_hessen:
            n = next((h for h in HESSEN if h == n or len(n) >= 5 and h.startswith(n + " ")), "-")
        if n in ORTE["orte"]:
            # bekannte, aber andere PLZ (gleichnamiger Ort weit weg): nur gelten lassen, wenn die Region passt
            return ORTE["orte"][n] if not re.fullmatch(r"\d{5}", plz) or plz[:2] in REGIONEN else None
        for name, minuten in ORTE["orte"].items():  # 'Ginsheim' -> 'Ginsheim-Gustavsburg'
            if len(n) >= 5 and name.startswith(n + " ") and not re.fullmatch(r"\d{5}", plz):
                return minuten
        return None
    if not plz:
        gefunden = ort_im_titel(titel)
        return ORTE["orte"][gefunden] if gefunden else None
    return None


HESSEN = sorted(ORTE["hessen"], key=len)
REGIONEN = {p[:2] for p in ORTE["plz"]}


def ort_im_titel(titel):
    """'Heidelberger Weihnachtsmarkt' -> 'heidelberg' (nur wenn die Quelle keine Adresse nennt)"""
    t = f" {worte(titel)} "
    treffer = [n for n in ORTE["orte"] if len(n) >= 5 and re.search(rf" {re.escape(n)}(er)? ", t)]
    return max(treffer, key=len) if treffer else ""


# ---------------------------------------------------------------- Einordnen

_NIE = re.compile(r"wochenmarkt|abgesagt|verlegt:|vorverkauf|tribute|jugendtreff|gamingclub|ü ?30|ue30|ü ?50|disco\b|"
                  r"gottesdienst|gedenk|krimidinner|mordsdinner|braukurs|tauschregal|jobbörse|berufsmesse|ausbildungsmesse|blutspende|"
                  r"lebensmittelmarkt|weihnachtspause|trennung|senior|freizeit\b|yoga|kinderbetreuung|kinderkirche|christmette|"
                  r"(?<!kinder)(?<!kinder- und jugend)(?<!jugend)sitzung(?!.*kinder)|(sammel|sammeln|sammlung).{0,40}(baum|bäume)|"
                  r"(baum|bäume).{0,3}\s?(sammel|sammlung|abhol)|jugendfeuerwehr|brunch|dinner|menü|selbsthilfe|"
                  r"(h-moll|kfd|heilige|hl\.|latein\w*|krönungs|abend)[- ]?messe|kommunion|kreuzweg|segnung|segen\b|hochamt|kurs\b|"
                  r"mitgliederversammlung|babymassage|krabbelgruppe|spielkreis", re.I)
_KULTUR = re.compile(r"konzert|kabarett|comedy|lesung|vortrag|weinprobe|verkostung|tasting|vernissage|führung|"
                     r"rundgang|spaziergang|stadtrundfahrt|ausstellung|sinfonie|orchester|oratorium|big[- ]band|party\b|"
                     r"stammtisch|workshop|seminar|walk\b|turnier|fußballcamp|gesundheitstag", re.I)
_BOERSE = re.compile(r"(?<!bier)(?<!wein)börse|\bmesse\b|modellbahn|modellauto|spielzeugmarkt|schallplatten|sammlermarkt|"
                     r"tauschtag|card ?show|sammelkarten|pok[eé]mon|\btcg\b|comic|convention", re.I)
_FLOH = re.compile(r"floh|trödel|antikmarkt|antik-|\bbasar|kindersachen|hofflohm", re.I)
_BURG = re.compile(r"mittelalter|ritter|burg- und|burgfest|burgweihnacht|burgmarkt|schlossfest|schlossweihnacht|schlossmarkt|"
                   r"historisch\w* (markt|fest|spektakel|weihnachtsmarkt)|spectaculum|spektakulum|gaukler|wikinger", re.I)
_BURG_ORT = re.compile(r"\b(Burg|Burgruine|Schloss|Schloß|Schlosshof|Schlosspark|Veste|Festung)\b(?!-)")
_KINDER = re.compile(r"\bkind(er|s|ern)?\b|kinder\w+|famili|puppen|kasper|märchen|mitmach|bastel|fahrtag|laternenumzug|weihnachtsmann|"
                     r"nikolaus|osterhase|ostereier|tabaluga|pumuckl|bilderbuch|\d\+ monate", re.I)
_FEST = re.compile(r"markt\b|märkte?\b|\w*fest\b|\w*feste\b|festival|kerb\b|kerwe|kirmes|kirchweih|jahrmarkt|umzug|"
                   r"fastnacht|fasching|fassenacht|rosenmontag|weihnacht|advent|winzer|hoftag|tag der offenen|"
                   r"lichter|in flammen|eisbahn|winterwäld|glühwein|heinerfest|volksfest|feuerwerk|kartoffel|thementag|"
                   r"feschd|hexen|johannisnacht|oldtimer|bierbörse|weinbörse", re.I)


def alter(titel):
    """Mindestalter aus '(7+)', '(6-12 Jahre)', 'ab 8 Jahren'; None = nicht angegeben."""
    if re.search(r"monate", titel, re.I):
        return 0
    m = re.search(r"\((\d{1,2})\s*\+\)|(\d{1,2})\s*(?:[-–]|bis)\s*\d{1,2}\s*jahre|\bab\s+(\d{1,2})\s*jahre", titel, re.I)
    return int(next(g for g in m.groups() if g)) if m else None


def einordnen(titel, ort="", art="", standard=""):
    """Kategorie einer Veranstaltung, '' = interessiert uns nicht.
    art = was die Quelle selbst dazu sagt, standard = Kategorie, wenn kein Stichwort passt."""
    if _NIE.search(titel):
        return ""
    if _BOERSE.search(titel):
        return "boerse"
    if _FLOH.search(titel):
        return "floh"
    kinder = bool(_KINDER.search(titel)) or "kinderveranstaltung" in art.casefold()
    jahre = alter(titel)
    if jahre is not None:
        if jahre > MAX_ALTER:
            return ""
        kinder = True
    if _BURG.search(titel) and not _KULTUR.search(titel):
        return "burg"
    if _KULTUR.search(titel) and not kinder:
        return ""
    fest = bool(_FEST.search(titel)) or "jahrmärkte" in art.casefold()
    if fest and _BURG_ORT.search(ort):
        return "burg"
    if kinder and not re.search(r"markt\b|umzug", titel, re.I):
        return "familie"
    if fest:
        return "feste"
    return standard


def termin(titel, datum, bis=None, zeit="", ort="", plz="", adresse="", link="", text="", art="", standard="", nur_hessen=False):
    """Ein Termin in einheitlicher Form – oder None, wenn er nicht passt (vorbei, zu weit weg, falsche Art)."""
    titel = sauber(titel)[:200]
    if not titel or not datum:
        return None
    if bis and bis <= datum:
        bis = None
    kategorie = einordnen(titel, f"{adresse} {ort}", art, standard)
    minuten = fahrzeit(plz, ort, titel, nur_hessen) if kategorie else None
    if minuten is None or minuten > MAX_MINUTEN:
        return None
    if not ort:
        ort = ort_im_titel(titel).title()
    return {"titel": titel, "datum": datum.isoformat(), "bis": bis.isoformat() if bis else None, "zeit": sauber(zeit),
            "ort": sauber(ort), "plz": plz or "", "adresse": sauber(adresse)[:300], "minuten": minuten,
            "kategorie": kategorie, "link": link if link.startswith(("http://", "https://")) else "",
            "text": sauber(text)[:600]}


def tag_aus_iso(wert):
    try:
        return date.fromisoformat((wert or "")[:10])
    except ValueError:
        return None


def uhr_aus_iso(wert):
    m = re.match(r"\d{4}-\d\d-\d\dT(\d\d):(\d\d)", wert or "")
    return f"{m[1]}:{m[2]}" if m and m[0][-5:] != "00:00" else ""


def zeit_text(von, bis):
    return f"{von}–{bis} Uhr" if von and bis and von != bis else f"ab {von} Uhr" if von else ""


def zusammenfassen(tage):
    """Aufeinanderfolgende Tage werden ein Zeitraum: [(von, bis, zeit)] sortiert, höchstens MAX_TERMINE."""
    liste = []
    for von, bis, zeit in sorted(tage, key=lambda t: t[0]):
        if liste and von <= liste[-1][1] + timedelta(days=1):
            liste[-1][1] = max(liste[-1][1], bis)
        else:
            liste.append([von, bis, zeit])
    return liste[:MAX_TERMINE]


# ---------------------------------------------------------------- Quellen

def gernsheim(holen, heute):
    """gernsheim.de: der Stadtkalender als JSON (das Ende ist bei ganztägigen Terminen der Tag danach)."""
    basis = "https://www.gernsheim.de"
    ende = date(heute.year + 1, 12, 31)
    liste = []
    for e in json.loads(holen(f"{basis}/kalender/events.json?weekends=false&tagMode=ALL&start={heute}&end={ende}")):
        von, bis = tag_aus_iso(e.get("start")), tag_aus_iso(e.get("end"))
        if e.get("allDay") and bis:
            bis -= timedelta(days=1)
        zeit = "" if e.get("allDay") else zeit_text(uhr_aus_iso(e.get("start")), uhr_aus_iso(e.get("end")))
        link = sauber(e.get("website"))
        liste.append(termin(e.get("title"), von, bis, zeit, "Gernsheim", "64579", (e.get("location") or {}).get("name") or "",
                            link if link.startswith("http") else f"{basis}/sport-kultur-freizeit/veranstaltungen/veranstaltungskalender/",
                            "", (e.get("category") or {}).get("name") or ""))
    return liste


def kartenmesse(holen, heute):
    """kartenmesse.de: Sammelkarten-Messen und -Börsen, je Jahr eine Seite mit allen Terminen als schema.org-Liste."""
    liste = []
    for jahr in (heute.year, heute.year + 1):
        try:
            s = suppe(holen(f"https://www.kartenmesse.de/events/jahr/{jahr}"))
        except urllib.error.HTTPError as fehler:
            if fehler.code == 404 and liste:
                continue
            raise
        for d in ld_json(s):
            for e in ((d.get("mainEntity") or {}).get("itemListElement") or [] if isinstance(d.get("mainEntity"), dict) else []):
                e = e.get("item") or {}
                ort = e.get("location") if isinstance(e.get("location"), dict) else {}
                a = ort.get("address") if isinstance(ort.get("address"), dict) else {}
                if "cancel" in str(e.get("eventStatus", "")).casefold() or not a.get("postalCode"):
                    continue
                liste.append(termin(e.get("name"), tag_aus_iso(e.get("startDate")), tag_aus_iso(e.get("endDate")),
                                    zeit_text(uhr_aus_iso(e.get("startDate")), uhr_aus_iso(e.get("endDate"))),
                                    a.get("addressLocality", ""), a["postalCode"],
                                    ", ".join(x for x in (ort.get("name"), a.get("streetAddress")) if x),
                                    e.get("url") or "", e.get("description"), standard="boerse"))
    return liste


def mittelalterkalender(holen, heute):
    """mittelalterkalender.info: Tabellen mit Beginn, Ende, Titel, PLZ, Ort; der Link zur Jahresliste steht im Menü."""
    basis = "https://www.mittelalterkalender.info/"
    start = suppe(holen(basis))
    seiten = {urljoin(basis, a["href"]) for a in start.find_all("a", href=True)
              if (m := re.search(r"(20\d\d)-nach-datum\.php", a["href"])) and int(m[1]) >= heute.year}
    liste = []
    for s in [start] + [suppe(holen(u)) for u in sorted(seiten)]:
        for zeile in s.select("tr.isbfilter"):
            z = zeile.find_all("td")
            if len(z) < 5:
                continue
            daten = [re.search(r"(\d\d)\.(\d\d)\.(\d{4})", text_aus(x)) for x in z[:2]]
            if not all(daten):
                continue
            von, bis = (date(int(m[3]), int(m[2]), int(m[1])) for m in daten)
            knopf = z[2].find("button")
            liste.append(termin(text_aus(z[2]), von, bis, "", text_aus(z[4]), text_aus(z[3]), "",
                                (knopf.get("formaction") or "") if knopf else "", standard="burg"))
    return liste


def bergstrasse(holen, heute):
    """bergstrasse-odenwald.de: Karten mit nächstem Termin."""
    basis = "https://www.bergstrasse-odenwald.de"
    liste = []
    for seite, standard in (("maerkte-feste", "feste"), ("fastnachtszeit", "feste"), ("alle-veranstaltungen", "")):
        for k in suppe(holen(f"{basis}/veranstaltungskalender/{seite}")).select(".we2p-listing-result"):
            wann = text_aus(k.select_one(".we2p-listing-result__upcoming-event"))
            daten = [date(int(j), int(m), int(t)) for t, m, j in re.findall(r"(\d\d)\.(\d\d)\.(\d{4})", wann)]
            name = k.select_one(".we2p-listing-result__title")
            if not daten or not name:
                continue
            adresse = text_aus(k.select_one("p.mb-0.small"))
            m = re.search(r"^(.*?),*\s*(\d{5})\s+(.+)$", adresse)
            uhr = re.search(r"(\d\d:\d\d) Uhr", wann)
            liste.append(termin(text_aus(name), daten[0], daten[1] if len(daten) > 1 else None,
                                f"ab {uhr[1]} Uhr" if uhr and uhr[1] != "00:00" else "", m[3] if m else "", m[2] if m else "",
                                m[1] if m else adresse, urljoin(basis, name.get("href") or ""),
                                text_aus(k.select_one(".we2p-listing-result__description")),
                                " ".join(text_aus(b) for b in k.select(".badge")), standard))
    return liste


def rhein_neckar(holen, heute):
    """was-geht-rhein-neckar.de: Feste & Märkte sowie Familien & Kinder, nach nächstem Termin sortiert."""
    basis = "https://www.was-geht-rhein-neckar.de"
    liste = []
    for pfad, seiten in (("/region-erleben/feste-maerkte", 4), ("/fuer-wen/familien-kinder", 8)):
        for nr in range(1, seiten + 1):
            karten = suppe(holen(f"{basis}{pfad}?page={nr}")).select("article.entity-card")
            for k in karten:
                zeit, name = k.find("time"), k.select_one("a.name")
                if not zeit or not name:
                    continue
                wann, von = text_aus(zeit), tag_aus_iso(zeit.get("datetime"))
                ende = re.search(r"– \w\w\., (\d\d)\.(\d\d)\.(\d\d)\b", wann)
                bis = date(2000 + int(ende[3]), int(ende[2]), int(ende[1])) if ende else None
                adresse = next((text_aus(p.find_all("span")[-1]) for p in k.find_all("p")
                                if p.select_one(".fa-location-dot") and p.find_all("span")), "")
                m = re.search(r"(?:^|, )(\d{3,5}) ([^,]+)(?:, (.*))?$", adresse)
                uhr = None if ende else re.search(r"\d{4}, (.*\d\d:\d\d.*)$", wann)
                art = text_aus(k.select_one("p .mo\\:truncate"))
                liste.append(termin(text_aus(name), von, bis, uhr[1] if uhr else "", m[2] if m else "", m[1] if m else "",
                                    (m[3] or "") if m else adresse,
                                    urljoin(basis, (name.get("href") or "").split("?")[0]),
                                    text_aus(k.select_one("p.description")), art,
                                    "feste" if "jahrmärkte" in art.casefold() or art == "Markt" else ""))
            if len(karten) < 25:
                break
    return liste


def rheinhessen(holen, heute):
    """rheinhessen.de: Sitemap mit allen Veranstaltungen, jede Detailseite trägt alle Termine als schema.org-Liste."""
    index = holen("https://www.rheinhessen.de/sitemap.xml")
    karte = next(u for u in re.findall(r"<loc>([^<]+)", index) if "sitemap=ndsdestinationdataevent" in u)
    adressen = [u for u in re.findall(r"<loc>([^<]+)", holen(karte.replace("&amp;", "&"))) if "/event/" in u]
    if not adressen:
        raise ValueError("keine Veranstaltungen in der Sitemap")
    liste, fehler = [], 0
    for u in adressen:
        daten = holen.seiten.lesen(u) if holen.seiten else None
        if daten is None:
            try:
                daten = _rheinhessen_seite(holen(u))
            except OSError:  # einzelne Seite kaputt: weiter, aber nicht bei einem Ausfall 400-mal anklopfen
                fehler += 1
                if fehler > 10:
                    raise
                continue
            if holen.seiten:
                holen.seiten.schreiben(u, daten)
        if not daten:
            continue
        tage = []
        for start, ende in daten["termine"]:
            von, bis = tag_aus_iso(start), tag_aus_iso(ende)
            if not von:
                continue
            uhr = zeit_text(uhr_aus_iso(start), uhr_aus_iso(ende))
            if bis and bis == von + timedelta(days=1) and (ende or "")[11:13] < "06":
                bis = von  # geht nur bis nach Mitternacht
            if (bis or von) >= heute:
                tage.append((von, bis or von, uhr))
        for von, bis, uhr in zusammenfassen(tage):
            liste.append(termin(daten["name"], von, bis, uhr, daten["ort"], daten["plz"], daten["adresse"], u, daten["text"]))
    return liste


def _rheinhessen_seite(html):
    e = [d for d in ld_json(suppe(html)) if "Event" in (d["@type"] if isinstance(d.get("@type"), list) else [d.get("@type")])]
    if not e:
        return {}
    ort = e[0].get("location") or {}
    ort = (ort[0] if ort else {}) if isinstance(ort, list) else ort
    a = ort.get("address") or {}
    return {"name": e[0].get("name", ""), "termine": [[x.get("startDate"), x.get("endDate")] for x in e],
            "ort": a.get("addressLocality", ""), "plz": a.get("postalCode", ""),
            "adresse": ", ".join(dict.fromkeys(sauber(x) for x in (ort.get("name"), a.get("streetAddress")) if sauber(x))),
            "text": sauber(re.sub(r"<[^>]+>", " ", e[0].get("description") or ""))[:600]}


MONATE = {m: i for i, m in enumerate(("januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september",
                                      "oktober", "november", "dezember"), 1)}
_MONAT = "|".join(MONATE)
_WANN = re.compile(rf"^(\d{{1,2}})\.\s*({_MONAT})?\s*(?:(?:/|bis(?: zum)?|und|[-–])\s*(\d{{1,2}})\.\s*({_MONAT}))?\s*(?:[-–:]\s*|$)", re.I)


def hessenschau_artikel(html, montag, link):
    """Wochenübersicht: je Ort ein Absatz, darin je Termin eine Zeile 'Datum - Titel/Beschreibung'.
    montag = Montag der Woche, zu der der Artikel gehört (im Text steht kein Jahr)."""
    s = suppe(html)
    for br in s.find_all("br"):
        br.replace_with("\n")
    liste, standard = [], ""
    for k in s.find_all(["h2", "p"]):
        if k.name == "h2":
            t = text_aus(k)
            standard = "floh" if re.match(r"Flohmärkte", t) else "feste" if re.match(r"Märkte und Feste", t) else ""
            continue
        zeilen = [z for z in (sauber(z) for z in k.get_text().split("\n")) if z]
        if not standard or len(zeilen) < 2 or _WANN.match(zeilen[0]):
            continue
        ort, eintraege = zeilen[0], []
        for z in zeilen[1:]:
            m = _WANN.match(z)
            if m and (m[2] or m[4]):
                eintraege.append([m, z[m.end():].strip(), ""])
            elif eintraege:
                eintraege[-1][2] = sauber(f"{eintraege[-1][2]} {z}")
        for m, kopf, mehr in eintraege:
            m1, m2 = MONATE[(m[2] or m[4]).casefold()], MONATE[m[4].casefold()] if m[4] else None
            try:
                ende = _naechstes(int(m[3]) if m[3] else int(m[1]), m2 or m1, montag)
                von = date(ende.year - (1 if m1 > ende.month else 0), m1, int(m[1]))
            except ValueError:
                continue
            if not kopf:
                kopf, mehr = mehr, ""
            titel, text = kopf, mehr
            if not mehr:  # 'Flohmarkt in der Turnhalle, von 10 bis 17 Uhr' -> Titel und Rest
                teil = re.match(r"(.{4,}?),?\s+((?:im|in|am|auf|an|vor|rund um die|von \d|ab \d)\s.*)$", kopf)
                if teil:
                    titel, text = teil[1], teil[2]
            if re.search("abgesagt", kopf + mehr, re.I):
                continue
            uhr = re.search(r"von (\d{1,2}(?:\.\d\d)?) bis (\d{1,2}(?:\.\d\d)?) Uhr|ab (\d{1,2}(?:\.\d\d)?) Uhr", text)
            zeit = "" if not uhr else f"{uhr[1]}–{uhr[2]} Uhr" if uhr[1] else f"ab {uhr[3]} Uhr"
            liste.append(termin(titel, von, ende, zeit.replace(".", ":"), ort, "", re.split(r", (?:jeweils |täglich )?(?:von|ab) \d", text)[0],
                                link, text, standard=standard, nur_hessen=True))
    return liste


def _naechstes(tag, monat, bezug):
    """Das Datum (Tag, Monat) in dem Jahr, das am nächsten an 'bezug' liegt."""
    moeglich = []
    for jahr in (bezug.year - 1, bezug.year, bezug.year + 1):
        try:
            moeglich.append(date(jahr, monat, tag))
        except ValueError:
            pass
    if not moeglich:
        raise ValueError("Datum gibt es nicht")
    return min(moeglich, key=lambda d: abs((d - bezug).days))


def hessenschau(holen, heute):
    """hessenschau.de: jede Woche ein Artikel 'Flohmärkte, Märkte und Feste in Hessen'."""
    uebersicht = holen("https://www.hessenschau.de/freizeit/flohmaerkte-122.html")
    links = set()  # je Woche evtl. mehrere: der Artikel und ein Videobeitrag ohne Liste
    for u, jahr, woche in re.findall(r"(https://www\.hessenschau\.de/freizeit/[^\"'\s]*?veranstaltungstipps-(\d\d)(\d\d)kw-\d+\.html)",
                                     uebersicht):
        links.add((2000 + int(jahr), int(woche), u))
    if not links:
        raise ValueError("keine Wochenübersicht gefunden")
    jetzt = tuple(heute.isocalendar()[:2])
    liste = []
    aktuell = [l for l in sorted(links) if l[:2] >= jetzt]
    for jahr, woche, u in aktuell:
        liste += hessenschau_artikel(holen(u), date.fromisocalendar(jahr, woche, 1), u)
    if aktuell and not liste:  # auch Termine außerhalb des Umkreises zählen hier (als None)
        raise ValueError("keine Termine im Artikel – hat sich der Aufbau geändert?")
    return liste


# Name -> (Funktion, 'darf auch mal leer sein'). Liefert eine andere Quelle nichts, hat sich die Seite wohl geändert.
QUELLEN = {
    "Gernsheim": (gernsheim, False),
    "hessenschau": (hessenschau, True),
    "Bergstraße-Odenwald": (bergstrasse, False),
    "Rhein-Neckar": (rhein_neckar, False),
    "Mittelalterkalender": (mittelalterkalender, True),
    "kartenmesse.de": (kartenmesse, True),
    "Rheinhessen": (rheinhessen, False),
}


def einsammeln(name, holen, heute):
    """Alle passenden Termine einer Quelle ab heute, ohne Dubletten."""
    liste = {}
    for t in QUELLEN[name][0](holen, heute):
        if t and (t["bis"] or t["datum"]) >= heute.isoformat():
            liste.setdefault((worte(t["titel"]), t["datum"], norm(t["ort"]), worte(t["adresse"])), t)
    if not liste and not QUELLEN[name][1]:
        raise ValueError("nichts gefunden – hat sich die Seite geändert?")
    return list(liste.values())


_FUELL = {"grosser", "grosse", "grosses", "traditioneller", "traditionelles", "traditionelle", "bunter", "in", "durch", "der", "die", "das", "in", "im", "am", "auf", "und", "mit", "von", "zu", "rund", "ums", "um", "kind", "markt"}


def gleiche(a, b):
    """Dieselbe Veranstaltung aus zwei Quellen? Gleicher Ort, Zeitraum überschneidet sich, Titel ähnlich."""
    if norm(a["ort"]) != norm(b["ort"]) or a["datum"] > (b["bis"] or b["datum"]) or b["datum"] > (a["bis"] or a["datum"]):
        return False
    stamm = norm(a["ort"]).split(" ")[0][:-1] or "?"        # 'Alzeyer Fastnachtsumzug' = 'Großer Fastnachtszug in Alzey'
    wa, wb = ({w.replace("umzug", "zug") for w in re.sub(r"\b\d+\b", "", worte(x["titel"].replace("-", ""))).split() if not w.startswith(stamm)}
              - _FUELL for x in (a, b))
    if not wa or not wb:
        return worte(a["titel"]) == worte(b["titel"])
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.75
