"""Veranstaltungen aus dem Umkreis einsammeln – Seiten holen und auslesen.

Hier steht nur das Auslesen, ohne Datenbank: jede Quelle ist eine Funktion, die eine Liste von Terminen liefert.
Speichern, Anzeigen und Melden macht todo.py. Eine neue Quelle = neue Funktion + Eintrag in QUELLEN.

Regeln beim Abruf: robots.txt wird beachtet, zwischen zwei Anfragen liegt eine Pause, Detailseiten werden
eine Woche lang zwischengespeichert.
"""
import json
import math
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
KURZ_DAUER, KURZ_FAHRT = 180, 30  # Minuten: so kurze Termine mit weiterer Anfahrt werden ausgeblendet
MAX_TERMINE = 8       # je Veranstaltung höchstens so viele einzelne Termine
MAX_ALTER = 5         # Kindertheater „(7+)“ erst ab mehr als diesem Alter weglassen

KATEGORIEN = {"feste": "Feste & Märkte", "burg": "Burg & Mittelalter", "familie": "Familie & Kinder",
              "boerse": "Börsen & Messen", "floh": "Flohmarkt", "street": "Streetfood & Grillen", "tiere": "Bauernhof & Tiere",
              "licht": "Lichter & Feuerwerk", "gaming": "Gaming & Wrestling", "fahrzeug": "Oldtimer & Dampfloks",
              "wein": "Wein- & Bierfeste", "offen": "Tag der offenen Tür", "saison": "Kürbis, Drachen, Ostern", "zirkus": "Zirkus & Freizeitparks",
              "weihnacht": "Weihnachten & Advent", "fastnacht": "Fastnacht & Kinderfasching", "kunst": "Kunsthandwerk & Garten",
              "spiele": "Spiele & LEGO", "shopping": "Verkaufsoffene Sonntage",
              "fussball": "Fußball", "natur": "Natur & Mitmachen", "wissen": "Wissen & Museum", "musik": "Musik im Freien",
              "lauf": "Läufe & Radtage"}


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
                daten = antwort.read(8_000_000)
                satz = antwort.headers.get_content_charset() or \
                    ((m := re.search(rb"charset=[\"']?([\w-]+)", daten[:3000])) and m[1].decode()) or "utf-8"
                try:
                    return daten.decode(satz, "replace")
                except LookupError:  # unbekannter Zeichensatz
                    return daten.decode("utf-8", "replace")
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


def lage(plz, ort):
    """(Breite, Länge) eines Ortes im Umkreis oder None."""
    if plz in ORTE["lage"]:
        return ORTE["lage"][plz]
    n = norm(re.split(r"[-/]", ort or "")[0]) if norm(ort or "") not in ORTE["ortslage"] else norm(ort)
    return ORTE["ortslage"].get(n)


def entfernung(a, b):
    """Luftlinie in km (auf unsere kurzen Strecken genau genug)."""
    return math.hypot((a[0] - b[0]) * 111.2, (a[1] - b[1]) * 111.2 * math.cos(math.radians(a[0])))


_DRIN = re.compile(r"(\w*halle|museum|theater|bürgerhaus|biblio\w*|bücherei|gemeindehaus|gemeindezentrum|pfarr\w*|kirche|\bsaal|schule|rathaus|"
                   r"messegelände|messe|hotel|arena|forum|kulturhaus|kulturzentrum|vereinsheim|bürgerzentrum|jugendhaus|kino|stadthaus|"
                   r"familienzentrum)(?![\w-]*(platz|straße|str\.|ufer|park|hof\b|garten|weg\b|gasse|berg\b|umzug|fest\b))|indoor|haus der", re.I)
_DRAUSSEN = re.compile(r"markt\b|platz\b|park\b|garten\b|wald\b|\bsee\b|ufer|wiese|gelände|altstadt|innenstadt|\bburg|schloss|straße.*fest|"
                       r"umzug|drachen|ballon|feuer|kerb\b|kerwe\b|kirmes|kirchweih|\w*fest\b|street|flohm|hofflohm|hoftag|lichter", re.I)


def drinnen(e):
    """'drinnen', 'draussen' oder '' (steht nirgends) – geschätzt aus Titel, Veranstaltungsort und Art."""
    titel, platz = e["titel"], e["adresse"] or ""
    if _DRIN.search(f"{titel} {platz} "):
        return "drinnen"
    if e["kategorie"] in ("boerse", "gaming", "zirkus", "spiele", "wissen") and not re.search(r"freizeitpark|plopsaland|holiday", titel, re.I):
        return "drinnen"
    if e["kategorie"] == "fastnacht" and not re.search(r"umzug|zug\b|straße|gasse", titel, re.I):
        return "drinnen" if _KINDER.search(titel) else ""
    if e["kategorie"] in ("burg", "street", "fahrzeug", "wein", "licht", "floh", "natur", "musik", "lauf") or _DRAUSSEN.search(f"{titel} {platz}"):
        return "draussen"
    return ""


HESSEN = sorted(ORTE["hessen"], key=len)
REGIONEN = {p[:2] for p in ORTE["plz"]}


def ort_im_titel(titel):
    """'Heidelberger Weihnachtsmarkt' -> 'heidelberg' (nur wenn die Quelle keine Adresse nennt)"""
    t = f" {worte(titel)} ".replace("staedter ", "stadter ")  # Seligenstädter -> Seligenstadt
    treffer = [n for n in ORTE["orte"] if len(n) >= 5 and re.search(rf" {re.escape(n)}(er)? ", t)]
    return max(treffer, key=len) if treffer else ""


# ---------------------------------------------------------------- Einordnen

_NIE = re.compile(r"wochenmarkt|abgesagt|verlegt:|vorverkauf|tribute|jugendtreff|gamingclub|ü ?30|ue30|ü ?50|disco\b|"
                  r"gottesdienst|gedenk|krimidinner|mordsdinner|braukurs|tauschregal|jobbörse|berufsmesse|ausbildungsmesse|blutspende|"
                  r"lebensmittelmarkt|weihnachtspause|trennung|senior|\w+freizeit\b|yoga|kinderbetreuung|kinderkirche|christmette|"
                  r"sitzung|kappenabend|närrischer abend|ordensfest|fastnachtsempfang|\borgel|feuerwerks?(verkauf| der )|open[- ]?air[- ]?kino|filmfest|(sammel|sammeln|(?<!ver)sammlung).{0,40}(baum|bäume)|"
                  r"(baum|bäume).{0,3}\s?(sammel|sammlung|abhol)|jugendfeuerwehr|brunch|dinner|menü|selbsthilfe|"
                  r"(h-moll|kfd|heilige|hl\.|latein\w*|krönungs|abend)[- ]?messe|kommunion|kreuzweg|segnung|segen\b|hochamt|\w*kurse?\b|kursstart|schnupperstart|"
                  r"ausschuss|kindergartenbeitr|kindergärten$|tagespflege|ehrungsabend|familienabende? d|kinderturnen|fastnachtsturnen|stammtisch|"
                  r"lokale agenda|trauer|sportfest|meisterschaft|rundgespräch|weihnachtsfeier\b|sammel-?aktion|tagesfahrt|"
                  r"treffen der nabu|imkerverein .*e\. ?v\.|jahresabschluss|christbaum-? ?aktion|begleiter \w+$|aus(ge)?bucht|teilnahme am|heringsessen|showtanz|bierprobe|die fledermaus|"
                  r"kerweverein \w+$|versammlung|babymassage|krabbelgruppe|spielkreis", re.I)
_KULTUR = re.compile(r"konzert|gospel|chormusik|chorfestival|instrumentalmusik|adventsmusik|weihnachtsblasen|livemusik|kabarett|comedy|lesung|vortrag|weinprobe|verkostung|tasting|vernissage|führung|"
                     r"rundgang|spaziergang|stadtrundfahrt|ausstellung|sinfonie|orchester|oratorium|big[- ]band|party\b|"
                     r"stammtisch|workshop|seminar|walk\b|turnier|fußballcamp|gesundheitstag", re.I)
_BOERSE = re.compile(r"(?<!bier)(?<!wein)börse|\bmesse\b|modellbahn|modellauto|spielzeugmarkt|schallplatten|sammlermarkt|"
                     r"tauschtag|card ?(show|madness)|sammelkarten|pok[eé]mon|\btcg\b|comicbörse", re.I)
_FLOH = re.compile(r"floh|trödel|antikmarkt|antik-|basar\b|second-?hand|kindersachen|hofflohm", re.I)
_BURG = re.compile(r"mittelalter|ritter|burg- und|burgfest(?!spiel)|burgweihnacht|burgmarkt|schlossfest|schlossweihnacht|schlossmarkt|"
                   r"historisch\w* (markt|fest|spektakel|weihnachtsmarkt)|spectaculum|spektakulum|gaukler|wikinger", re.I)
_BURG_ORT = re.compile(r"\b(Burg|Burgruine|Schloss|Schloß|Schlosshof|Schlosspark|Veste|Festung)\b(?!-)")
_GAMING = re.compile(r"wrestling|retro[- ]?(börse|game|gaming|con|messe|computer)|gaming[- ]?(messe|festival|börse|event|convention)|"
                     r"videospiel|computerspiel|convention|cosplay|manga|\banime|comic[- ]?con|animagic|connichi|geekworld|arcade|"
                     r"flippermuseum|e-?sports?[- ](festival|event)|spielemesse", re.I)
_STREET = re.compile(r"street[- ]?food|food[- ]?truck|foodfestival|grill(fest|meister|event|festival|tag)|\bbbq|barbecue|burger ?fest|"
                     r"genussmeile", re.I)
_LICHT = re.compile(r"winterlicht|lichter(weg|fest|zauber|nacht|glanz|park|meer|welt|fahrt)|lichtkunst|illumina|luminale|christmas garden|"
                    r"in flammen|leuchtet|lampionfest|(?<!orgel)feuerwerk(?!skörper)", re.I)
_FAHRZEUG = re.compile(r"oldtimer|youngtimer|tra[kc]tor|schlepper|bulldog|us[- ]?cars?\b|autotreffen|käfertreffen|bulli|tuning|motorradtreffen|"
                       r"dampf(lok|zug|züge|bahn|tage|sonder)|museumsbahn|eisenbahn|fahrtag|blaulicht|truck(er)?[- ]?(treff|fest)|"
                       r"veterama|teilemarkt|flugtag|flugplatzfest", re.I)
_TIERE = re.compile(r"hoftag|bauernhof|offene\w* (hof|stall)|\b(schaf|alm|vieh|ziegen)\w*(abtrieb|schur|fest|tag|markt)|pferde(markt|tag|fest)|"
                    r"tier(tag|fest|park|garten)|tag der tiere|streichelzoo|kleintier|geflügel|wildpark|\bim zoo\b|zoofest|vivarium|lämmertag", re.I)
_ZIRKUS = re.compile(r"(zirkus|circus|cirque)(?!\w*[- ]?(projekt|workshop|kurs|schule|ag\b|woche))|freizeitpark|plopsaland|holiday park", re.I)
_WEIN = re.compile(r"(?<!sch)(?<!glüh)wein(fest|markt|tage|woche|kerwe|kerb|dorf|lounge|sommer|blüten|herbst)|winzer(fest|hof)|federwei[sß]|woifescht?|woifeschd|"
                   r"schoppetage|(hoffest|hofkerb).*\bwein(?!heim|gart|stra)|\bwein(?!heim|gart|stra).*(hoffest|\bfest\b)|"
                   r"bierfest|oktoberfest|bierbörse|craft[- ]?beer|brauereifest", re.I)
_OFFEN = re.compile(r"tag(e)? der offenen\b|offene tür|tag des offenen denkmal", re.I)
_OFFEN_NIE = re.compile(r"schul|gymnas|kita\b|kindergarten|kindertag|universit|hochschul|kolleg|klinik|praxis", re.I)
_SAISON = re.compile(r"kürbis|halloween|drachen(fest|steigen|tag|flug)|ballon(fest|glüh|treff)|oster(markt|fest|feuer|brunnen|eier|ausstellung)|"
                     r"erntedank|erntefest|apfel(fest|markt|tag)|kelterfest|kartoffelfest|spargelfest|maibaum", re.I)
_FASTNACHT = re.compile(r"fastnacht|fasching|fass?enacht|fasnacht|karneval(?! der tiere)|narren|närrisch|rosenmontag|rosensonntag|maskenball|"
                        r"kr[äe]ppel|rathaus(er)?stürmung|dreigestirn", re.I)
_FASTNACHT_JA = re.compile(r"umzug|zug\b|umzüge|kinder|kids?\b|jugend|famili|straße|gasse|rathaus|treiben|brunnen|markt|winterzauber|"
                           r"weiberfastnacht in", re.I)
_WEIHNACHT = re.compile(r"weihnacht|advent|christbaum|christkind|nikolaus|krippe\b|glühwein|winterzauber|eisbahn|holiday on ice", re.I)
_KUNST = re.compile(r"kunsthandwerk|handwerkermarkt|töpfermarkt|keramikmarkt|stoffmarkt|kreativmarkt|design(er)?markt|künstlermarkt|hobbykünstler|"
                    r"(garten|pflanzen|blumen|stauden|kräuter)(markt|messe|tage|börse|lust|fest)", re.I)
_SPIELE = re.compile(r"\blego\b|klemmbaustein|playmobil|brettspiel(?!abend|treff)|spiele(tag|fest|messe|wochenende)|tabletop", re.I)
_SHOPPING = re.compile(r"verkaufsoffen|offener sonntag|(late[- ]night|mitternachts|moonlight)[- ]?shopping|einkaufsnacht", re.I)
_FUSSBALL = re.compile(r"fu(ß|ss)ball(turnier|fest|tag|cup|golf)|fu(ß|ss)ball.*(turnier|cup)|hallen(masters|cup|turnier|kick)|budenzauber|"
                       r"fan(fest|treffen|tag)\b|stadionfest|public viewing|"
                       r"saisoner(ö|oe)ffnung.*(\b(sv|fc|fsv|tsv|svw|tsg)\b|eintracht|mainz 05|waldhof|lilien|fu(ß|ss)ball)|"
                       r"(\b(sv|fc|fsv|tsv|svw|tsg)\b|eintracht|mainz 05|waldhof|lilien|fu(ß|ss)ball).*saisoner(ö|oe)ffnung", re.I)
_NATUR = re.compile(r"waldtag|walderlebnis|waldpädagog|naturerlebnis|naturtag|naturpark|geopark|apfelernte|apfelsaft|apfelpress|streuobst|"
                    r"\bimker|honig(tag|fest|markt)|bienen|bachforsch|bachtag|vogelstimmen|fledermaus|fledermäuse|storchen|kranich|wildkräuter|"
                    r"kräuterwanderung|pilz(wanderung|exkursion|tag)|umwelttag|artenvielfalt|baumpflanz|\bnabu\b|kühkopf|gemarkungsrundgang", re.I)
_WISSEN = re.compile(r"türöffner|museums(fest|tag|nacht)|nacht der (museen|wissenschaft|technik)|sternwarte|planetarium|sternenhimmel|"
                     r"astronomie|wissenschafts(tag|fest|nacht|markt)|forscher(tag|fest|werkstatt)|experimentier|kinder-?uni|\bmint\b|"
                     r"technik(tag|fest)|entdeckertag|kinder.*museum|museum.*(kinder|famili)|familienwerkstatt", re.I)
_MUSIK = re.compile(r"umsonst (&|und) drau|open[- ]?air|f[êe]te de la musique|(kurpark|platz|promenaden|serenaden|park)konzert|sommerbühne|"
                    r"musik (im|am|auf dem|in den) (park|garten|kurpark|schlosshof|marktplatz|platz|see|weinberg\w*)|musikalischer sommer|"
                    r"straßenmusik|musikfest|jazz ?(fest|day|frühschoppen)", re.I)
_LAUF = re.compile(r"autofrei|erlebnistag|rad(el)?(tag|sonntag|fest|erlebnis)|stadtradeln|marathon|(volks)?wandertag|"
                   r"(?<!eis)(?<!ab)(?<!ver)(?<!kreis)(?<!um)(?<!zu)(?<!vor)(?<!ein)(?<!schuh)(?<!ski)(?<!lang)(?<!laternen)(?<!martins)(?<!martin)"
                   r"(?<=[a-zäöüß]{4})lauf\b", re.I)
_TROCKEN = re.compile(r"vortrag|seminar|workshop|ausstellung|lesung|exkurs|vernissage|probe\b", re.I)
_KINDER = re.compile(r"\bkind(er|s|ern)?\b|kinder\w+|famili|puppen|kasper|märchen|mitmach|bastel|laternenumzug|weihnachtsmann|"
                     r"nikolaus|osterhase|ostereier|tabaluga|pumuckl|bilderbuch|\d\+ monate", re.I)
_FEST = re.compile(r"markt\b|märkte?\b|\w*fest\b|\w*feste\b|festival|kerb\b|kerwe|kirmes|kirchweih|jahrmarkt|umzug|"
                   r"fastnacht|fasching|fassenacht|rosenmontag|weihnacht|advent|winzer|weinwoche|weintage|schoppetage|theatrium|tag der offenen|"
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
    if _GAMING.search(titel) and not re.search(r"modellbahn|spielzeug|workshop|werkstatt|club\b", titel, re.I):
        return "gaming" if (alter(titel) or 0) <= MAX_ALTER else ""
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
    if _FUSSBALL.search(titel):
        return "fussball"
    if _LAUF.search(titel):
        return "lauf"
    if _ZIRKUS.search(titel):
        return "zirkus"
    if _OFFEN.search(titel) and _OFFEN_NIE.search(titel):
        return ""
    if _WEIN.search(titel) and not re.search(r"weinprobe|verkostung|wanderung|konzert", titel, re.I):
        return "wein"
    if _SPIELE.search(titel):
        return "spiele"
    if _FASTNACHT.search(titel):  # nur Umzüge, Straßenfastnacht, Kinder und Familie – Vereinsabende und Kreppelkaffees nicht
        return "fastnacht" if kinder or _FASTNACHT_JA.search(titel) else ""
    if _MUSIK.search(titel) and not _FAHRZEUG.search(titel):
        return "musik"
    if (kinder or not _TROCKEN.search(titel)) and not _WEIHNACHT.search(titel):
        if _NATUR.search(titel):
            return "natur"
        if _WISSEN.search(titel):
            return "wissen"
    if _BURG.search(titel) and not re.search(r"kino\b", titel, re.I) and not _KULTUR.search(titel):
        return "burg"
    if _KULTUR.search(titel) and not kinder:
        return ""
    if _WEIHNACHT.search(titel) and not (kinder and not re.search(r"markt\b|adventsfenster|adventskalender", titel, re.I)) and not re.search(r"dampf(lok|zug)", titel, re.I):
        return "burg" if _BURG_ORT.search(ort) else "weihnacht"
    if not re.search(r"umzug|weihnacht|advent|markt der 1000", titel, re.I) or re.search(r"dampf(lok|zug)", titel, re.I):
        for muster, kat in ((_STREET, "street"), (_LICHT, "licht"), (_FAHRZEUG, "fahrzeug"), (_TIERE, "tiere"),
                            (_OFFEN, "offen"), (_SAISON, "saison"), (_KUNST, "kunst")):
            if muster.search(titel):
                return kat
    fest = bool(_FEST.search(titel)) or "jahrmärkte" in art.casefold()
    if fest and _BURG_ORT.search(ort):
        return "burg"
    if kinder and not re.search(r"markt\b|umzug", titel, re.I):
        return "familie"
    if fest:
        return "feste"
    if _SHOPPING.search(titel):
        return "shopping"
    return standard


def termin(titel, datum, bis=None, zeit="", ort="", plz="", adresse="", link="", text="", art="", standard="", nur_hessen=False):
    """Ein Termin in einheitlicher Form – oder None, wenn er nicht passt (vorbei, zu weit weg, falsche Art)."""
    titel = sauber(titel)[:200]
    if not titel or not datum:
        return None
    if bis and bis <= datum:
        bis = None
    kategorie = einordnen(titel, f"{adresse} {ort}", art, standard)
    if kategorie == "fastnacht" and re.match(r"(ab )?(1[89]|2\d)\b", sauber(zeit)) and not re.search(r"umzug|zug\b|kinder", titel, re.I):
        return None  # Fastnacht am Abend ist praktisch immer eine Sitzung
    minuten = fahrzeit(plz, ort, titel, nur_hessen) if kategorie else None
    if minuten is None or minuten > MAX_MINUTEN:
        return None
    if not ort:
        ort = ort_im_titel(titel).title()
    return {"titel": titel, "datum": datum.isoformat(), "bis": bis.isoformat() if bis else None, "zeit": sauber(zeit),
            "ort": sauber(ort), "plz": plz or "", "adresse": sauber(adresse)[:300], "minuten": minuten,
            "kategorie": kategorie, "link": link if link.startswith(("http://", "https://")) else "",
            "text": sauber(text)[:600]}


def dauer(zeit):
    """Minuten aus '18:00–20:00 Uhr' oder '11–15:30 Uhr'; None, wenn kein Ende dabeisteht."""
    m = re.match(r"(\d{1,2})(?:[:.](\d\d))?\s*[–-]\s*(\d{1,2})(?:[:.](\d\d))?(?!\d)", zeit or "")
    if not m:
        return None
    von, bis = int(m[1]) * 60 + int(m[2] or 0), int(m[3]) * 60 + int(m[4] or 0)
    return (bis - von) % 1440 or None  # über Mitternacht zählt weiter


def lohnt_nicht(e):
    """Kurzer Termin mit langer Anfahrt: höchstens 3 Stunden, aber über 30 Minuten Fahrt. Ohne Endzeit bleibt er drin."""
    return e["minuten"] > KURZ_FAHRT and (dauer(e["zeit"]) or 9999) <= KURZ_DAUER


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


def _nur_naechste(termine, anzahl, heute):
    """Monatliche Treffen füllen sonst die ganze Liste: je Titel und Ort nur die nächsten."""
    zahl, liste = {}, []
    for t in sorted((t for t in termine if t and (t["bis"] or t["datum"]) >= heute.isoformat()), key=lambda t: t["datum"]):
        k = worte(t["titel"]), norm(t["ort"])
        zahl[k] = zahl.get(k, 0) + 1
        if zahl[k] <= anzahl:
            liste.append(t)
    return liste


def streetfood(holen, heute):
    """street-food-market.de: Veranstalter vieler Streetfood-Feste in der Region (WordPress-Kalender)."""
    from staedte import STAEDTE
    d = json.loads(holen(f"https://street-food-market.de/wp-json/tribe/events/v1/events?per_page=50&start_date={heute}"))
    liste = []
    for e in d.get("events", []):
        titel = sauber(re.sub(r"[^\w\s&.,:;+/()'„“”\"–-]+", " ", text_aus(suppe(e.get("title") or ""))))
        platz = e.get("venue") if isinstance(e.get("venue"), dict) else {}
        adresse = ", ".join(dict.fromkeys(x for x in (platz.get("venue"), platz.get("city")) if x))
        ort = ort_im_titel(titel) or ort_im_titel(adresse)
        if ort:
            ort = next((n for n in STAEDTE if norm(n) == ort), ort)  # mit Umlaut schreiben
            liste.append(termin(titel, tag_aus_iso(e.get("start_date")), tag_aus_iso(e.get("end_date")), "", ort if ort[0].isupper() else ort.title(), "",
                                adresse, e.get("url") or "", text_aus(suppe(e.get("excerpt") or "")), standard="street"))
    return liste


GROSSE = {"frankfurt", "mainz", "wiesbaden", "darmstadt", "mannheim", "ludwigshafen", "heidelberg", "offenbach", "hanau", "worms", "speyer",
          "ruesselsheim", "kaiserslautern", "bensheim", "weinheim", "viernheim", "aschaffenburg"}


def wrestling(holen, heute):
    """wXw: Tabelle mit Datum, Stadt und Titel."""
    seite = "https://www.wxw-wrestling.com/pages/events/naechste-events.php"
    liste = []
    for z in suppe(holen(seite)).select("tr.post-top"):
        a = z.find_all("a")
        m = re.match(r"(\d\d)\.(?:-(\d\d)\.)?(\d\d)\.(\d{4}) (.+)", text_aus(a[0])) if len(a) > 1 else None
        if m and norm(m[5]) in GROSSE:  # Oberhausen und Münster gibt es hier auch, nur viel kleiner
            von = date(int(m[4]), int(m[3]), int(m[1]))
            liste.append(termin(f"Wrestling: {text_aus(a[1])}", von, von.replace(day=int(m[2])) if m[2] else None, "", m[5], "", "",
                                urljoin(seite, a[0].get("href") or "")))
    if not liste:
        raise ValueError("keine Termine in der Tabelle")
    return liste


def retro(holen, heute):
    """retrofinder.de: Retro-Börsen, Conventions und Arcade-Tage, je Monat eine Seite mit schema.org-Liste."""
    liste = []
    for i in range(12):
        jahr, monat = divmod(heute.year * 12 + heute.month - 1 + i, 12)
        try:
            s = suppe(holen(f"https://retrofinder.de/kalender/{jahr}-{monat + 1:02d}/"))
        except urllib.error.HTTPError as fehler:
            if fehler.code == 404 and i:
                continue
            raise
        for e in ld_json(s):
            ort = e.get("location") if isinstance(e.get("location"), dict) else {}
            a = ort.get("address") if isinstance(ort.get("address"), dict) else {}
            if e.get("@type") != "Event" or "Cancel" in str(e.get("eventStatus")) or not a.get("postalCode"):
                continue
            liste.append(termin(re.sub(r"\s*--\s*", " – ", e.get("name") or ""), tag_aus_iso(e.get("startDate")), tag_aus_iso(e.get("endDate")),
                                zeit_text(uhr_aus_iso(e.get("startDate")), uhr_aus_iso(e.get("endDate"))), a.get("addressLocality", ""),
                                a["postalCode"], ort.get("name") or "", e.get("url") or "", standard="gaming"))
    return _nur_naechste(liste, 2, heute)


def autotreffen(holen, heute):
    """carsmeetphotographers.de: Auto- und Oldtimertreffen je Bundesland."""
    liste, karten = [], 0
    for land in ("hessen", "rheinland-pfalz", "baden-wuerttemberg"):
        for nr in range(1, 6):
            s = suppe(holen(f"https://carsmeetphotographers.de/tuningtreffen/land/deutschland/{land}/?seite={nr}"))
            seite = s.select("article.meet-card")
            karten += len(seite)
            for k in seite:
                p, wann = k.select("p"), text_aus(k.select_one(".meet-date"))
                daten = [date(int(j), int(m), int(t)) for t, m, j in re.findall(r"(\d\d)\.(\d\d)\.(\d{4})", wann)]
                if not daten or len(p) < 2:
                    continue
                uhr = re.search(r"\d\d:\d\d–\d\d:\d\d", wann)
                teile = [t.strip() for t in text_aus(p[1]).split("·")]
                ort = next((t for t in reversed(teile) if fahrzeit("", t) is not None), "")
                titel = re.sub(r"[\s–-]*\d\d\.\d\d\.\d{4}|[\s–-]+$", "", text_aus(k.find("h3")))
                if ort and "(Wied)" not in ort and ort != "Schönau" and "motorsport" not in text_aus(k.select_one(".event-type")).casefold():
                    liste.append(termin(titel, daten[0], daten[-1], f"{uhr[0]} Uhr" if uhr else "", ort, "",
                                        ", ".join(t for t in teile if t != ort), k.a.get("href") if k.a else "", standard="fahrzeug"))
            if not s.select(f'a[href*="seite={nr + 1}"]'):
                break
    if not karten:
        raise ValueError("keine Treffen auf der Seite")
    return _nur_naechste(liste, 2, heute)


def autofrei(holen, heute):
    """ADFC Frankfurt: autofreie Sonntage rund um Rhein-Main. Je Zeile Datum, Name (fett), Strecke 'B9, Worms - Oppenheim'."""
    seite = "https://www.adfc-frankfurt.de/termine-events/autofreie-sonntage/"
    zeilen = [z.td for z in suppe(holen(seite)).select("table tr") if z.td and z.td.find(["strong", "b"])]
    if not zeilen:
        raise ValueError("Tabelle nicht gefunden")
    liste = []
    for z in zeilen:
        text, name = text_aus(z), text_aus(z.find(["strong", "b"]))
        vorn, _, strecke = text.partition(name)
        m = re.search(r"(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})", vorn)
        if not m or re.search(r"\bnicht\b|abgesagt", vorn, re.I):  # „findet 2027 nicht statt“
            continue
        uhr = re.search(r"(\d{1,2}:\d\d) - (?:ca\. )?(\d{1,2}:\d\d)", strecke)
        strecke = re.sub(r"\s*(ca\. )?\d+ km\b.*", "", strecke).strip(" ,;")
        # die Strecke berührt mehrere Orte: der nächstgelegene zählt
        orte = [o.strip() for o in re.split(r"\s-\s|,|/|\bbis\b|\bbei\b", re.sub(r"\b[BLK]\s?\d+\b", ",", strecke))]
        orte += ["Weilrod"] if "weiltal" in name.casefold() else ["Frankfurt"] if "frankfurt" in text.casefold() else []
        ort = min((o for o in orte if fahrzeit("", o) is not None), key=lambda o: fahrzeit("", o), default="")
        if ort:
            titel = name if "autofrei" in name.casefold() or "bike" in name.casefold() else f"{name} (autofrei)"
            if "voraussichtlich" in vorn.casefold():
                titel += " – voraussichtlich"
            liste.append(termin(titel, date(int(m[3]), int(m[2]), int(m[1])), None, zeit_text(uhr[1], uhr[2]) if uhr else "", ort, "",
                                strecke, z.a.get("href") or seite if z.a else seite, standard="lauf"))
    return liste


def marktkalender(holen, heute):
    """meine-kunsthandwerker-termine.de / meine-flohmarkt-termine.de: je Art eine Seite fürs PLZ-Gebiet 6, je Tag ein Eintrag."""
    import html
    gruppen, seiten = {}, 0
    for basis, art, standard in [("kunsthandwerker", a, k) for a, k in (
            ("street-food-markt", "street"), ("mittelaltermarkt", "burg"), ("festivals-feste", "feste"), ("stadtfest", "feste"),
            ("bauernmarkt", "feste"), ("ostermarkt", "saison"), ("weinfest", "wein"), ("kunsthandwerker-markt", "kunst"), ("toepfermarkt", "kunst"),
            ("kreativ-kunst-designermarkt", "kunst"), ("stoffmarkt", "kunst"), ("gartenevents", "kunst"), ("verkaufsoffene-sonntage", "shopping"))] + [("flohmarkt", "oldtimer-treffen-teilemarkt", "fahrzeug")]:
        try:
            s = suppe(holen(f"https://meine-{basis}-termine.de/veranstaltungsarten/{art}/plz-gebiet/6"))
        except urllib.error.HTTPError as fehler:
            if fehler.code == 404:  # gerade keine Termine dieser Art
                continue
            raise
        seiten += 1
        eintraege = [e for e in ld_json(s) if e.get("@type") == "Event" and tag_aus_iso(e.get("startDate"))]
        # volle Seite (gut 30 Tageseinträge): die letzten Tage fehlen evtl., halbe Zeiträume lieber weglassen
        ende = max(e["startDate"][:10] for e in eintraege) if len(eintraege) >= 30 else ""
        halb = {e.get("name") for e in eintraege if e["startDate"][:10] == ende}
        for e in eintraege:
            if e.get("name") in halb:
                continue
            ort = e.get("location") if isinstance(e.get("location"), dict) else {}
            a = ort.get("address") if isinstance(ort.get("address"), dict) else {}
            von = tag_aus_iso(e.get("startDate"))
            jahre = {int(j) for j in re.findall(r"\b20\d\d\b", str(e.get("name")))}
            if jahre and von and von.year not in jahre:  # Eintrag vom Vorjahr einfach weitergeschoben
                continue
            if e.get("@type") == "Event" and von and "Cancel" not in str(e.get("eventStatus")) and a.get("addressCountry", "DE") == "DE":
                klar = lambda t: sauber(html.unescape(html.unescape(str(t or ""))))
                k = klar(e.get("name")), klar(a.get("addressLocality")), a.get("postalCode") or "", klar(a.get("streetAddress")), standard
                gruppen.setdefault(k, (e.get("url") or "", []))[1].append((von, tag_aus_iso(e.get("endDate")) or von, ""))
    if not seiten:
        raise ValueError("keine der Seiten erreichbar")
    return [termin(titel, von, bis, "", ort, plz, strasse, link, standard=standard)
            for (titel, ort, plz, strasse, standard), (link, tage) in gruppen.items() for von, bis, _ in zusammenfassen(tage)]


# Name -> (Funktion, 'darf auch mal leer sein'). Liefert eine andere Quelle nichts, hat sich die Seite wohl geändert.
QUELLEN = {
    "Gernsheim": (gernsheim, False),
    "hessenschau": (hessenschau, True),
    "Bergstraße-Odenwald": (bergstrasse, False),
    "Rhein-Neckar": (rhein_neckar, False),
    "Mittelalterkalender": (mittelalterkalender, True),
    "kartenmesse.de": (kartenmesse, True),
    "Rheinhessen": (rheinhessen, False),
    "Streetfood": (streetfood, True),
    "Wrestling (wXw)": (wrestling, True),
    "Retro & Gaming": (retro, True),
    "Autotreffen": (autotreffen, True),
    "Marktkalender": (marktkalender, True),
    "Autofreie Sonntage (ADFC)": (autofrei, True),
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
