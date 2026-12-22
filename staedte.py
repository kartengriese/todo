"""Stadtkalender im Umkreis: findet auf der Webseite jeder Stadt den Veranstaltungskalender und liest ihn aus.

Fast jede Stadt hat ein anderes System. Deshalb gibt es keinen Code je Stadt, sondern der Reihe nach:
  1. bekannte Schnittstellen (ionas4 wie in Gernsheim, WordPress-Kalender „The Events Calendar“)
  2. schema.org-Angaben oder eine Kalenderdatei (.ics) auf der Kalenderseite
  3. allgemein: jede Überschrift/jeder Link, der nach einem passenden Fest klingt, mit dem Datum direkt daneben
Findet er den Kalender einer Stadt nicht, hier die genaue Adresse eintragen: Name=domain.de/pfad/zum/kalender
(mehrere mit | trennen, {tag} = heutiges Datum).
"""
import html
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote, unquote, urljoin, urlsplit

import events as ev

STAEDTE = dict(z.split("=", 1) for z in """
Biebesheim=biebesheim-am-rhein.de/kalender/de/rhein/-/1/calendar_show
Groß-Rohrheim=gross-rohrheim.de
Stockstadt=stockstadt.de
Biblis=buergerstiftung-biblis.de/events/
Alsbach-Hähnlein=alsbach-haehnlein.de
Bickenbach=bickenbach-bergstrasse.de/de/veranstaltungen/
Riedstadt=riedstadt.de/leben-in-riedstadt/veranstaltungskalender
Zwingenberg=zwingenberg.de/de/veranstaltungen/
Pfungstadt=pfungstadt.de
Einhausen=einhausen.de
Seeheim-Jugenheim=seeheim-jugenheim.de
Bensheim=bensheimerleben.de/events/
Bürstadt=buerstadt.de/de/kultur-freizeit/veranstaltungen/veranstaltungskalender
Griesheim=griesheim.de
Lorsch=lorsch.de/de/veranstaltungen/uebersicht.php
Heppenheim=heppenheim.de/heppenheim-erleben/kultur-events/veranstaltungskalender/
Lautertal=lautertal.de
Darmstadt=darmstadt.de/veranstaltungskalender/{tag}/seite-1/barrierefreiheit-0/kategorien-10|darmstadt.de/veranstaltungskalender/{tag}/seite-1/barrierefreiheit-0/kategorien-21|darmstadt.de/veranstaltungskalender/{tag}/seite-1/barrierefreiheit-0/kategorien-37
Mühltal=muehltal.de
Modautal=modautal.de
Büttelborn=buettelborn.de
Lampertheim=lampertheim.de/de/veranstaltungen/
Weiterstadt=weiterstadt.de
Groß-Gerau=gross-gerau.de/Veranstaltungen-Sport/Veranstaltungen/Veranstaltungskalender/Veranstaltungskalender/
Trebur=trebur.de
Ober-Ramstadt=ober-ramstadt.de
Fischbachtal=fischbachtal.de
Nauheim=nauheim.de
Lindenfels=lindenfels.de
Roßdorf=rossdorf.de
Fürth=gemeinde-fuerth.de
Rimbach=rimbach-odw.de/kultur-tourismus/veranstaltungskalender
Erzhausen=erzhausen.de
Groß-Bieberau=gross-bieberau.de
Viernheim=viernheim.de
Mörlenbach=moerlenbach.de/gemeinde-leben/freizeit-tourismus/veranstaltungskalender
Reinheim=reinheim.de
Reichelsheim=reichelsheim.de
Ginsheim-Gustavsburg=gigu.de
Birkenau=birkenau.de
Egelsbach=egelsbach.de
Fränkisch-Crumbach=fraenkisch-crumbach.de
Messel=messel.de
Rüsselsheim=ruesselsheim.de/stadt/veranstaltungen/
Mörfelden-Walldorf=moerfelden-walldorf.de
Groß-Zimmern=gross-zimmern.de
Bischofsheim=bischofsheim.de
Langen=langen.de
Brensbach=brensbach.de
Flörsheim=floersheim-main.de
Raunheim=raunheim.de
Dieburg=dieburg.de
Gorxheimertal=gorxheimertal.de/freizeit-kultur-tourismus/veranstaltungskalender
Grasellenbach=grasellenbach.de
Hochheim=hochheim.de
Otzberg=otzberg.de
Wald-Michelbach=wald-michelbach.de
Abtsteinach=abtsteinach.de
Dreieich=dreieich.de
Münster=muenster-hessen.de
Groß-Umstadt=gross-umstadt.de
Eppertshausen=eppertshausen.de
Kelsterbach=kelsterbach.de
Dietzenbach=dietzenbach.de
Rödermark=roedermark.de
Hattersheim=hattersheim.de
Neu-Isenburg=neu-isenburg.de
Höchst=hoechst-i-odw.de
Kriftel=kriftel.de
Hofheim=hofheim.de
Heusenstamm=heusenstamm.de
Walluf=walluf.de
Babenhausen=babenhausen.de
Wiesbaden=wiesbaden.de/freizeit/feste/
Eltville=eltville.de
Liederbach=gemeinde-liederbach.de
Frankfurt=frankfurt.de
Rodgau=rodgau.de/de/aktuelles/veranstaltungen/
Schaafheim=schaafheim.de
Sulzbach=sulzbach-taunus.de
Kiedrich=kiedrich.de
Kelkheim=kelkheim.de
Bad Soden=bad-soden.de
Offenbach=offenbach.de/buerger_innen/freizeit/veranstaltungen/kalender/index.php?form=eventSearch-1.form&sp%3Acategories%5B135803%5D%5B%5D=135819&sp%3Acategories%5B135803%5D%5B%5D=__last__&action=submit|offenbach.de/buerger_innen/freizeit/veranstaltungen/kalender/index.php?form=eventSearch-1.form&sp%3Acategories%5B135803%5D%5B%5D=135828&sp%3Acategories%5B135803%5D%5B%5D=__last__&action=submit|offenbach.de/buerger_innen/freizeit/veranstaltungen/kalender/index.php?form=eventSearch-1.form&sp%3Acategories%5B135803%5D%5B%5D=135810&sp%3Acategories%5B135803%5D%5B%5D=__last__&action=submit|offenbach.de/buerger_innen/freizeit/veranstaltungen/kalender/index.php?form=eventSearch-1.form&sp%3Acategories%5B135803%5D%5B%5D=135821&sp%3Acategories%5B135803%5D%5B%5D=__last__&action=submit
Obertshausen=obertshausen.de
Eschborn=eschborn.de
Eppstein=eppstein.de
Schwalbach=schwalbach.de
Königstein=xn--knigstein-erleben-zzb.de/veranstaltungskalender/
Mühlheim=muehlheim.de
Mainhausen=mainhausen.de/rathaus-buergerservice/gemeindeprofil/veranstaltungen
Kronberg=kronberg.de
Seligenstadt=seligenstadt.de
Niedernhausen=niedernhausen.de
Hainburg=hainburg.de
Laudenbach=gemeinde-laudenbach.de
Hemsbach=hemsbach.de
Weinheim=weinheim.de/site/WeinheimRoot/VXC/2795837/loadData/loadData.json?action=pre&q=&q.z.von=&q.z.bis=&q.sammelbegrif.id=-1&zeitraum=&SORT=2&dateformat=XDATE&anz=300
Mannheim=mannheim.de
Heddesheim=heddesheim.de
Hirschberg=hirschberg-bergstrasse.de/freizeit/veranstaltungskalender
Ladenburg=ladenburg.de
Ilvesheim=ilvesheim.de
Edingen-Neckarhausen=edingen-neckarhausen.de
Schriesheim=schriesheim.de
Dossenheim=dossenheim.de
Brühl=bruehl-baden.de
Eppelheim=eppelheim.de
Plankstadt=plankstadt.de
Heidelberg=heidelberg.de
Schwetzingen=schwetzingen.de/startseite/verwaltung/Veranstaltungskalender.html
Ketsch=ketsch.de
Oftersheim=oftersheim.de
Leimen=leimen.de
Sandhausen=sandhausen.de
Hockenheim=hockenheim.de/site/Hockenheim/VXC/179687/loadData/loadData.json?action=pre&q=&q.z.von=&q.z.bis=&q.kat.id=&q.sammelbegrif.id=-1&zeitraum=&HKAT=true&SORT=2&dateformat=XDATE&anz=300
Großostheim=grossostheim.de/veranstaltungen.html
Worms=worms-erleben.de/erleben/erleben-und-feiern/veranstaltungskalender/index.php
Eich=vg-eich.de
Oppenheim=stadt-oppenheim.de
Nierstein=nierstein.de
Westhofen=vg-wonnegau.de
Osthofen=osthofen.de
Monsheim=vg-monsheim.de
Bodenheim=vg-bodenheim.de
Bobenheim-Roxheim=bobenheim-roxheim.de/gemeinde_bobenheim_roxheim/B%C3%BCrgerservice/Veranstaltungskalender/2027/
Frankenthal=frankenthal.de
Alzey=alzey.de
Nieder-Olm=vg-nieder-olm.de
Wörrstadt=vgwoerrstadt.de
Ludwigshafen=ludwigshafen.de
Lambsheim=lambsheim-hessheim.de
Mainz=mainz.de
Grünstadt=gruenstadt.de
Freinsheim=freinsheim.de
Kirchheimbolanden=kirchheimbolanden.de
Limburgerhof=limburgerhof.de
Budenheim=budenheim.de
Mutterstadt=mutterstadt.de
Schifferstadt=schifferstadt.de
Haßloch=hassloch.de/gv_hassloch/Tourismus/Feste%20&%20Veranstaltungen/
Deidesheim=deidesheim.de
Speyer=speyer.de/de/veranstaltungen/
""".strip().splitlines())

# Termine, die nur als Fließtext auf der Seite stehen (von Hand übernommen): Stadt -> (Titel, von, bis, Seite)
FESTE = {"Groß-Rohrheim": [
    ("Maimarkt", date(2027, 5, 22), date(2027, 5, 23), "https://www.gross-rohrheim.de/freizeit-kultur/veranstaltungen/veranstaltungskalender/langfristige-termine"),
    ("Kirchweih", date(2027, 8, 21), None, "https://www.gross-rohrheim.de/freizeit-kultur/veranstaltungen/kirchweih")],
    "Haßloch": [("Plopsaland Deutschland: Grand Opening zum Saisonstart", date(2027, 3, 20), None, "https://www.plopsa.com/de/plopsaland-deutschland")],
    "Oppenheim": [("RheinRadeln (autofrei)", date(2027, 5, 23), None, "https://www.rheinradeln.de/")],
    "Darmstadt": [("Internationaler Museumstag (Museen in der ganzen Region)", date(2027, 5, 23), None, "https://www.museumstag.de")],
    "Frankfurt": [("Nacht der Museen Frankfurt und Offenbach", date(2027, 4, 24), None, "https://nacht.museumsufer.de/"),
                  ("Great Christmas Circus", date(2026, 12, 5), date(2027, 1, 3), "https://www.eventim.de/city/frankfurt-6/freizeit-7/zirkus-42/"),
                  ("Cirque du Soleil: OVO (Festhalle)", date(2027, 4, 7), date(2027, 4, 8), "https://www.eventim.de/city/frankfurt-6/freizeit-7/zirkus-42/"),
                  ("Winterlichter im Palmengarten", date(2026, 12, 5), date(2027, 1, 10), "https://www.palmengarten.de")],
    "Mannheim": [("Mannheimer Weihnachtscircus", date(2026, 12, 19), date(2027, 1, 6), "https://www.eventim.de/city/mannheim-1634/freizeit-7/zirkus-42/"),
                 ("Winterlichter im Luisenpark", date(2027, 1, 1), date(2027, 2, 14), "https://www.luisenpark.de/veranstaltungen/kalender"),
                 ("AnimagiC (Anime-Convention)", date(2027, 7, 30), date(2027, 8, 1), "https://www.animagic.de")],
    "Wiesbaden": [("Connichi (Anime-Convention)", date(2027, 9, 3), date(2027, 9, 5), "https://www.connichi.de")]}

SEITEN = 6            # so viele Seiten eines Kalenders werden höchstens durchgeblättert
MONATE = {"jan": 1, "feb": 2, "mär": 3, "mar": 3, "mrz": 3, "apr": 4, "mai": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "okt": 10,
          "nov": 11, "dez": 12}
_M = (r"(?:jan(?:uar)?|feb(?:ruar)?|märz?|mrz|mar|apr(?:il)?|mai|juni?|juli?|aug(?:ust)?|sept?(?:ember)?|okt(?:ober)?|nov(?:ember)?|"
      r"dez(?:ember)?)(?![a-zäöü])\.?")
_TAG = rf"\d{{1,2}}(?:\.\s{{0,9}}\d{{1,2}}\.|\.?\s{{0,30}}{_M})(?:\s{{0,9}}(?:20)?\d\d(?!\d|[:.]\d|\s?uhr))?"
DATUM = re.compile(rf"(?<![\d.])({_TAG})|(?<!\d)(20\d\d-\d\d-\d\d)", re.I)
BEREICH = re.compile(rf"(?<![\d.])(\d{{1,2}}\.(?:\s?(?:\d{{1,2}}\.|{_M}))?(?:\s?20\d\d)?)\s*(?:-|–|—|bis(?: zum)?|und|\+|/)\s*"
                     rf"(?:(?:mo|di|mi|do|fr|sa|so)[a-z]*\.?,?\s*)?({_TAG})", re.I)
UHR = re.compile(r"(\d{1,2})[:.](\d\d)\s*(?:uhr)?\s*(?:-|–|bis)\s*(\d{1,2})[:.](\d\d)\s*(?:uhr)?|(?:ab\s*)?(\d{1,2})(?:[:.](\d\d))?\s*uhr", re.I)
WEITER = re.compile(r"^(mehr|weiter|details?|zur|alle|hier|info|lesen|download|anzeigen|ansehen|kalender|termin|teilen|»|›|>)", re.I)


GATTUNG = set("""events event feste fest maerkte markt flohmaerkte flohmarkt messen messe familie familien kinder kind und fuer der die das
    jugend jugendliche jugendlichen angebote angebot veranstaltungen veranstaltung kerb kerwe fastnacht fasching karneval weihnachten advent
    umzuege umzug festival festivals festlichkeiten volksfeste volksfest kategorie maerkten festen im in von aus mit kreativ sport kultur musik
    oeffentliche vereine boersen boerse basar brauchtum tradition ferien alle eltern weihnachtsveranstaltungen""".split())


def brauchbar(titel):
    """Echter Titel – keine Kategorie ('Märkte und Messen') und kein Satz aus der Beschreibung."""
    if len(titel) < 4 or len(titel) > 110 or WEITER.match(titel) or re.search(r"(\.\.\.|…)$|@", titel):
        return False
    if re.match(r"(für (kinder|familien)|immer |jeden |bei der |an diesem|am \w+ (die|der)|gemeinsame |ein bunter|atemberaubend|schauplatz)", titel, re.I):
        return False
    if re.search(r"melden!?$|\bsind eingeladen|freuen wir|findet .* statt|dieser kategorie|alle veranstaltungen", titel, re.I):
        return False
    return not nur_gattung(titel)


def nur_gattung(titel):
    """'Angebote für Kinder', 'Märkte und Messen': Überschrift einer Rubrik, keine Veranstaltung."""
    worte = ev.worte(titel).split()
    return set(worte) <= GATTUNG and not (len(worte) == 1 and worte[0] in {"flohmarkt", "kerb", "kerwe", "volksfest"})


def datum_lesen(text, heute):
    """'24. Dez. 2026', '24.12.', '2026-12-24' -> date; ohne Jahr das nächste passende."""
    text = text.strip().lower()
    if m := re.match(r"(20\d\d)-(\d\d)-(\d\d)", text):
        teile = int(m[1]), int(m[2]), int(m[3])
    else:
        m = re.match(rf"(\d{{1,2}})\.?\s*(?:(\d{{1,2}})\.|({_M}))\s*(\d{{2,4}})?", text)
        if not m:
            return None
        monat = int(m[2]) if m[2] else MONATE[m[3][:3]]
        jahr = int(m[4]) if m[4] else None
        if jahr and jahr < 100:
            jahr += 2000
        if not jahr:
            try:
                d = date(heute.year, monat, int(m[1]))
            except ValueError:
                return None
            return d if (heute - d).days < 60 else d.replace(year=d.year + 1) if (monat, d.day) != (2, 29) else None
        teile = jahr, monat, int(m[1])
    try:
        return date(*teile)
    except ValueError:
        return None


def zeitraum_lesen(text, heute):
    """Erstes Datum bzw. erster Zeitraum in einem Textstück -> (von, bis) oder (None, None)."""
    erstes = DATUM.search(text)
    m = BEREICH.search(text)
    if m and (not erstes or m.start() <= erstes.start()):
        bis = datum_lesen(m[2], heute)
        von = None
        if bis:
            anfang = m[1].strip()
            if re.fullmatch(r"\d{1,2}\.", anfang):               # 12. bis 14. Juni
                anfang += f"{bis.month}.{bis.year}"
            elif not re.search(r"20\d\d$", anfang):               # 12.06. bis 14.06.2027
                anfang += str(bis.year)
            von = datum_lesen(anfang, heute)
            if von and von > bis:
                von = von.replace(year=von.year - 1) if (von - bis).days > 180 else None
        if von:
            return von, bis
    return (datum_lesen(erstes[0], heute), None) if erstes else (None, None)


def uhrzeit(text):
    m = UHR.search(DATUM.sub(" ", text))
    if not m:
        return ""
    if m[1]:
        return f"{int(m[1]):02d}:{m[2]}–{int(m[3]):02d}:{m[4]} Uhr" if int(m[1]) < 24 else ""
    return f"ab {int(m[5]):02d}:{m[6] or '00'} Uhr" if int(m[5]) < 24 else ""


# ---------------------------------------------------------------- Kalender finden

def punkte(url):
    """Wie sehr sieht eine Adresse nach dem Veranstaltungskalender aus?"""
    pfad = unquote(urlsplit(url).path + "?" + urlsplit(url).query).lower()
    wert = 9 if re.search(r"veranstaltungs-?kalender|veranstaltungs-?suche", pfad) else 7 if re.search(r"veranstaltungen(/|\.|$|\?)", pfad) \
        else 5 if re.search(r"veranstaltung|event-?kalender|/events?(/|$|\?|\.)", pfad) else 3 if re.search(r"kalender|termine", pfad) else 0
    if re.search(r"raeume|räume|meld|formular|sitzung|abfall|muell|müll|miete|eintrag|vorschlag|senior|bestatt|trau|rathaus|politik|"
                 r"gremien|wahl|reservier|ticket|login|\.pdf|ausschreib|bibliothek|buecherei|museum|abfuhr|entsorgung|antrag|anfrage", pfad):
        wert -= 6
    return wert - min(len(pfad) // 60, 3)


def links(s, basis, stamm):
    fuer, eigene = {}, urlsplit(basis).netloc.removeprefix("www.")
    for a in s.find_all("a", href=True):
        u = urljoin(basis, a["href"]).split("#")[0]
        netz = urlsplit(u).netloc.removeprefix("www.")
        if u.startswith("http") and (netz == eigene or stamm in ev.worte(netz).replace(" ", "")):  # auch bensheimerleben.de
            fuer.setdefault(u, ev.text_aus(a))
    return fuer


def kalender_finden(holen, name, start):
    """Startseite -> beste Kalenderseiten (höchstens drei, beste zuerst)."""
    html = holen(start)
    plz = set(re.findall(r"(?<!\d)[1-9]\d{4}(?= [A-ZÄÖÜ])", ev.suppe(html).get_text(" ")))
    if plz and not {p[:2] for p in plz} & ev.REGIONEN:  # gleichnamiger Ort woanders, z. B. Reichelsheim in der Wetterau
        raise LookupError(f"andere Stadt (PLZ {', '.join(sorted(plz)[:2])})")
    stamm = ev.worte(name).split()[0][:7]
    alle = links(ev.suppe(html), start, stamm)
    beste = sorted((u for u in alle if punkte(u) >= 2), key=lambda u: (-punkte(u), len(u)))[:3]
    return html, beste


# ---------------------------------------------------------------- Auslesen

def aus_ionas(holen, start, name, heute):
    basis = "{0.scheme}://{0.netloc}".format(urlsplit(start))
    abfrage = f"kalender/events.json?weekends=false&tagMode=ALL&start={heute}&end={heute.year + 1}-12-31"
    try:
        daten = json.loads(holen(f"{basis}/{abfrage}"))
    except (OSError, ValueError):  # mehrsprachige Seiten: /de/kalender/…
        daten = json.loads(holen(f"{basis}/de/{abfrage}"))
    for e in daten:
        von, bis = ev.tag_aus_iso(e.get("start")), ev.tag_aus_iso(e.get("end"))
        if e.get("allDay") and bis:
            bis -= timedelta(days=1)
        web = ev.sauber(e.get("website"))
        yield (e.get("title"), von, bis, "" if e.get("allDay") else ev.zeit_text(ev.uhr_aus_iso(e.get("start")), ev.uhr_aus_iso(e.get("end"))),
               (e.get("location") or {}).get("name") or "", web if web.startswith("http") else start)


def aus_tribe(holen, start, name, heute):
    basis = "{0.scheme}://{0.netloc}".format(urlsplit(start))
    for nr in range(1, SEITEN + 1):
        d = json.loads(holen(f"{basis}/wp-json/tribe/events/v1/events?per_page=50&start_date={heute}&page={nr}"))
        for e in d.get("events", []):
            ort = e.get("venue") if isinstance(e.get("venue"), dict) else {}
            von, bis = str(e.get("start_date", "")).replace(" ", "T"), str(e.get("end_date", "")).replace(" ", "T")
            yield (ev.text_aus(ev.suppe(e.get("title", ""))), ev.tag_aus_iso(von), ev.tag_aus_iso(bis),
                   "" if e.get("all_day") else ev.zeit_text(ev.uhr_aus_iso(von), ev.uhr_aus_iso(bis)),
                   ", ".join(x for x in (ort.get("venue"), ort.get("address")) if x), e.get("url") or start)
        if nr >= int(d.get("total_pages") or 1):
            break


def aus_cross7(holen, html, seite, heute):
    """Kalenderbaustein <c7-calendar-…> (Bergstraße/Odenwald): öffentliche Schnittstelle, Nummer der Stadt steht auf der Seite."""
    nummer = re.search(r'data-c7-page="(\d+)"', html)[1]
    for nr in range(1, 4):
        d = json.loads(holen(f"https://api.cross-7.de/public/calendar/{nummer}/events?pageNumber={nr}&pageSize=200&from={heute}T00:00:00.000Z"))
        for e in d.get("items") or []:
            orte = [a for a in e.get("addresses") or [] if a.get("type") != "Veranstalter"]
            ort = ", ".join(x for x in (orte[0].get("name"), orte[0].get("street")) if x) if orte else ""
            uhr = [str(e.get(k) or "")[:5] for k in ("fromTime", "untilTime")]
            yield (ev.sauber(e.get("name")), ev.tag_aus_iso(e.get("fromDate")), ev.tag_aus_iso(e.get("untilDate")),
                   ev.zeit_text(*("" if u == "00:00" else u for u in uhr)), ort, seite)
        if len(d.get("items") or []) < 200:
            break


def aus_ics(text, seite):
    text = re.sub(r"\r?\n[ \t]", "", text)
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        feld = {m[1]: m[2].strip() for m in re.finditer(r"^([A-Z]+)[^:\n]*:(.*)$", block, re.M)}
        wert = []
        for k in ("DTSTART", "DTEND"):
            m = re.match(r"(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d))?", feld.get(k, ""))
            wert.append(m)
        if not wert[0]:
            continue
        von, bis = ((date(int(m[1]), int(m[2]), int(m[3])) if m else None) for m in wert)
        if bis and not wert[1][4]:
            bis -= timedelta(days=1)
        klar = lambda t: ev.sauber(re.sub(r"\\n", " ", t).replace("\\,", ",").replace("\\;", ";"))
        yield (klar(feld.get("SUMMARY", "")), von, bis, f"ab {wert[0][4]}:{wert[0][5]} Uhr" if wert[0][4] and feld["DTSTART"][-1:] != "Z" else "",
               klar(feld.get("LOCATION", "")), feld.get("URL") or seite)


def aus_schema(s, seite):
    for d in ev.ld_json(s):
        for e in (d.get("@graph") if isinstance(d.get("@graph"), list) else [d]):
            if not isinstance(e, dict) or "Event" not in str(e.get("@type")) or not e.get("startDate"):
                continue
            ort = e.get("location")
            ort = (ort[0] if ort else {}) if isinstance(ort, list) else ort
            ort = ort.get("name") if isinstance(ort, dict) else ort
            url = e.get("url")
            yield (ev.text_aus(ev.suppe(str(e.get("name", "")))), ev.tag_aus_iso(e["startDate"]), ev.tag_aus_iso(e.get("endDate")),
                   ev.zeit_text(ev.uhr_aus_iso(e["startDate"]), ev.uhr_aus_iso(e.get("endDate"))),
                   ort if isinstance(ort, str) else "", url if isinstance(url, str) and url.startswith("http") else seite)


def aus_json(text, seite):
    """Weinheim, Hockenheim: Liste mit titel, von, bis, location."""
    zurueck = "https://www.hockenheim.de/startseite/leben/veranstaltungen.html" if "hockenheim" in seite \
        else "https://www.weinheim.de/veranstaltungskalender.html"
    for e in json.loads(text, strict=False):
        von, bis = (datetime.strptime(m[0], "%d.%m.%Y").date() if (m := re.search(r"\d\d\.\d\d\.\d{4}", str(e.get(k)))) else None
                    for k in ("von", "bis"))
        ort = ", ".join(x for x in (e.get("location"), f"{e.get('location_strasse') or ''} {e.get('location_hausnr') or ''}".strip()) if x)
        yield ev.text_aus(ev.suppe(e.get("titel") or "")), von, bis, "", ort, zurueck


def aus_artikel(text, seite, heute):
    """Wiesbaden: Überschrift und Text der Artikel stecken als JSON in einer Angabe, das Datum steht im Text."""
    zeichen = r'"((?:[^"\\]|\\.)*)"'
    for m in re.finditer(rf'"ArticleTeaser","headline":{zeichen},"text":{zeichen}.*?"link":\{{"url":{zeichen}', html.unescape(text)):
        titel, inhalt, link = (json.loads(f'"{x}"') for x in m.groups())
        von, bis = zeitraum_lesen(inhalt, heute)
        if von and (bis or von) >= heute and brauchbar(titel):
            yield titel, von, bis, "", "", urljoin(seite, link)


def titel_von(k):
    """Reiner Titel eines Links oder einer Überschrift, ohne mitgeschriebenes Datum und Uhrzeit."""
    innen = k.find(["h1", "h2", "h3", "h4", "h5", "strong"]) if k.name == "a" else None
    t = re.sub(r"\(öffnet in .*?\)|externer link:?|[→➔»›🎉]", " ", ev.text_aus(innen or k), flags=re.I)
    if DATUM.search(t):
        t = re.sub(r"\b(mo|di|mi|do|fr|sa|so)(ntag|enstag|ttwoch|nnerstag|eitag|mstag|nntag)?\b[.,]*(?=\s*[\d,–-]|\s*$)", " ", t, flags=re.I)
        t = UHR.sub(" ", DATUM.sub(" ", BEREICH.sub(" ", t)))
    return ev.sauber(re.sub(r"^[\s,.:|–\-/]+|[\s,:|–\-/]+$", "", ev.sauber(t)))


def aus_liste(s, seite, heute):
    """Allgemeiner Weg: Titel (Link oder Überschrift), der nach einem passenden Fest klingt, plus das Datum daneben."""
    for x in s(["script", "style", "nav", "header", "footer", "form", "select", "noscript", "svg"]):
        if x.decomposed or x.name == "header" and (x.find_parent(["article", "li"]) or "teaser" in " ".join(x.get("class") or []).lower()):
            continue  # Kopf einer einzelnen Karte, nicht der Seite
        x.decompose()
    for t in s.find_all("time"):  # <time datetime="2026-12-24 15:00"> ist genauer als der Text
        if (m := re.match(r"20\d\d-\d\d-\d\d", t.get("datetime") or "")) and not DATUM.search(t.get_text(" ")):
            t.append(f" {m[0]} ")
    for x in s.find_all(class_=re.compile(r"datepicker|em-cal|calendar-(grid|table|month)|monat", re.I)):
        if not x.decomposed and len(re.findall(r"\b\d{1,2}\b", x.get_text(" "))) > 27 and x.name != "body":
            if len(x.get_text()) < 900 or "em-cal" in " ".join(x.get("class") or []):
                x.decompose()  # Monatsblatt neben der Liste
    gesehen, kaesten, spaeter = set(), 0, []
    for z in s.find_all("tr"):  # einfache Tabelle: Datum | Titel
        zellen = [ev.text_aus(x) for x in z.find_all(["td", "th"])]
        if len(zellen) == 2 and len(zellen[0]) < 45 and not z.find(["a", "strong", "h3", "h4"]) and brauchbar(zellen[1]) and ev.einordnen(zellen[1]):
            von, bis = zeitraum_lesen(zellen[0], heute)
            if von and heute <= (bis or von) and von <= heute + timedelta(days=550):
                gesehen.add((ev.worte(zellen[1]), von))
                yield zellen[1], von, bis, "", "", seite
    for k in s.find_all(["a", "h2", "h3", "h4", "h5", "strong"]):
        roh = ev.text_aus(k)
        if not 4 <= len(roh) <= 260:
            continue
        if k.name != "a" and (innen := k.find("a")) and brauchbar(titel_von(innen)):
            continue  # der Link darin kommt selbst noch dran, ohne Beiwerk der Überschrift
        titel = titel_von(k)
        if not brauchbar(titel) or not ev.einordnen(titel):
            continue
        eigen = DATUM.search(roh)
        block = k
        while not eigen and block is not None and not DATUM.search(block.get_text(" ")):
            block = block.parent
        if block is None or block.name in ("html", "[document]"):
            continue
        text = ev.sauber(block.get_text(" "))
        if eigen or len(text) <= 1500 and len({m[0] for m in DATUM.finditer(text)}) <= 3:
            stelle = text                                         # eigener Kasten je Termin
            if not eigen and len({m[0] for m in DATUM.finditer(text)}) > 1 and not zeitraum_lesen(text, heute)[1]:
                # mehrere Tage in einem kleinen Kasten: das Datum direkt vor dem Titel zählt, nicht das erste
                davor = next((t for t in k.find_all_previous(string=DATUM)), None)
                if davor is not None and block in davor.parents and zeitraum_lesen(str(davor), heute)[0]:
                    text = stelle = str(davor)
            kaesten += 1
        else:                                                     # Liste mit Zwischenüberschriften: letztes Datum davor
            davor = []
            for t in k.find_all_previous(string=DATUM):
                davor = [str(t)]
                break
            if not davor or block.name == "body" and len(text) > 60000:
                continue
            stelle = davor[0]
            if zeitraum_lesen(stelle, heute)[0] == heute:
                continue
        von, bis = zeitraum_lesen(stelle, heute)
        if not von or (bis or von) < heute or von > heute + timedelta(days=550):
            continue
        a = k if k.name == "a" else k.find("a", href=True) or k.find_parent("a", href=True) or block.find("a", href=True)
        link = urljoin(seite, a["href"]) if a and a.get("href") else seite
        if re.search(r"ics|ical|mailto:|tel:|javascript:", link):
            link = seite
        schluessel = (ev.worte(titel), von)
        if schluessel in gesehen:
            continue
        gesehen.add(schluessel)
        eintrag = titel, von, bis, uhrzeit(stelle if len(stelle) <= 1500 else ""), "", link
        if stelle is text:
            yield eintrag
        else:
            spaeter.append(eintrag)
    if kaesten < 3:
        yield from spaeter


def naechste_seiten(s, seite):
    """Blättern: Links mit 2, 3, … oder 'weiter', die auf denselben Pfad zeigen."""
    pfad = urlsplit(seite).path.rstrip("/")
    for x in s.select("[data-sp-pagination]"):  # Sitepark: die Seitenzahl steckt in einer Angabe, nicht in Links
        try:
            d = json.loads(x["data-sp-pagination"])
            for nr in range(2, min(int(d["max"]), SEITEN) + 1):
                yield f"{seite}{'&' if '?' in seite else '?'}{quote(d['pageParameterName'], safe='')}={nr}"
        except (ValueError, KeyError, TypeError):
            pass
    for a in s.find_all("a", href=True):
        t = ev.text_aus(a) or a.get("title") or a.get("aria-label") or ""
        if re.fullmatch(r"\d{1,2}|(nächste|weiter|vor|next)\b.{0,12}|[»›>]+", t.strip(), re.I) or "next" in (a.get("rel") or []):
            u = urljoin(seite, a["href"]).split("#")[0]
            teile = urlsplit(u)
            if teile.netloc == urlsplit(seite).netloc and teile.path.startswith(pfad) and u != seite \
                    and not re.search(r"20\d\d[-/.]\d\d[-/.]\d\d|\d\d\.\d\d\.20\d\d|ics|print", u):
                yield u


def stadt_lesen(name, adresse, heute, bekannt=None):
    """-> (Termine, Angaben). bekannt = beim letzten Mal gefundene Kalenderseite, spart die Suche."""
    holen = ev.Holer()
    adresse, *weitere = adresse.replace("{tag}", heute.strftime("%d-%m-%Y")).split("|")
    start = "https://" + ("" if adresse.startswith("www.") or adresse.split("/")[0].count(".") > 1 else "www.") + adresse
    angaben = {"seite": "", "weg": "", "eintraege": 0}
    try:
        seitentext, kandidaten = kalender_finden(holen, name, start)
    except OSError:
        start = "https://" + adresse
        try:
            seitentext, kandidaten = kalender_finden(holen, name, start)
        except OSError as f:
            if name not in FESTE:
                raise
            seitentext, kandidaten, angaben["fehler"] = "", [], str(f)[:120]
    if seitentext and urlsplit(start).path.strip("/"):
        kandidaten = [start] + ["https://www." + w for w in weitere]
    elif bekannt:
        kandidaten = [bekannt] + [k for k in kandidaten if k != bekannt][:1]
    roh = []

    def versuch(weg, funktion, seite):
        try:
            liste = [t for t in funktion() if t[0] and t[1]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            liste = []
        if liste and not roh:
            roh.extend(liste)
            angaben.update(seite=seite, weg=weg)

    if ":res/modules" in seitentext:
        versuch("ionas", lambda: list(aus_ionas(holen, start, name, heute)), start)
    if not roh and "wp-content" in seitentext and "tribe" in seitentext:
        versuch("WordPress", lambda: list(aus_tribe(holen, start, name, heute)), start)
    fehler = angaben.get("fehler", "")
    for seite in kandidaten if not roh else []:
        try:
            seitentext = holen(seite)
        except OSError as f:
            fehler = str(f)[:120]
            continue
        if seitentext.lstrip().startswith("[{"):
            versuch("Schnittstelle", lambda: list(aus_json(seitentext, seite)), seite)
            break
        s = ev.suppe(seitentext)
        angaben["seite"] = angaben["seite"] or seite
        if ":res/modules" in seitentext:
            versuch("ionas", lambda: list(aus_ionas(holen, seite, name, heute)), seite)
        if not roh and "tribe-events" in seitentext:
            versuch("WordPress", lambda: list(aus_tribe(holen, seite, name, heute)), seite)
        if "<c7-calendar" in seitentext:
            versuch("cross-7", lambda: list(aus_cross7(holen, seitentext, seite, heute)), seite)
        if "ArticleTeaser" in seitentext:
            versuch("Artikel", lambda: list(aus_artikel(seitentext, seite, heute)), seite)
        versuch("schema.org", lambda: list(aus_schema(s, seite)), seite)
        if not roh:
            dateien = {urljoin(seite, a["href"].replace("webcal://", "https://")) for a in s.find_all("a", href=True)
                       if re.search(r"\.ics|ical=|/ical|webcal://|createIcalList", a["href"])}
            sammel = {u for u in dateien if "createIcalList" in u}  # „Alle künftigen Termine im Kalender speichern“
            dateien = sammel or dateien
            if len(dateien) == 1:
                versuch("Kalenderdatei", lambda: list(aus_ics(holen(dateien.copy().pop()), seite)), seite)
        if len(roh) > 3 and angaben["weg"] != "Liste":
            break
        offen, fertig, gefunden = [seite], set(), list(roh)
        while offen and len(fertig) < SEITEN:
            u = offen.pop(0)
            if u in fertig:
                continue
            fertig.add(u)
            try:
                s = s if u == seite else ev.suppe(holen(u))
            except OSError:
                continue
            offen += [n for n in dict.fromkeys(naechste_seiten(s, seite)) if n not in fertig and n not in offen][:SEITEN]
            angaben["daten"] = angaben.get("daten", 0) + len(DATUM.findall(s.get_text(" ")))
            gefunden += aus_liste(s, u, heute)
        if len(gefunden) > len(roh):
            roh[:] = gefunden
            angaben.update(seite=seite, weg="Liste")
        if roh and not weitere:
            break
    roh += [(titel, von, bis, "", "", seite) for titel, von, bis, seite in FESTE.get(name, [])]
    angaben["eintraege"] = len(roh)
    if not kandidaten and not roh:
        angaben["fehler"] = "kein Kalender auf der Startseite gefunden"
    elif not roh:
        if angaben.get("daten") and not fehler:
            angaben["weg"] = "Liste"  # gelesen, gerade nur nichts Passendes dabei
        else:
            angaben["fehler"] = fehler or "Kalender lädt nur per JavaScript oder ist leer"
    termine = {}
    for titel, von, bis, zeit, ort, link in roh:
        if nur_gattung(titel) and angaben["weg"] == "Liste" or re.fullmatch(r"(angebote|veranstaltung(en)?) .*", ev.worte(titel)):
            continue
        t = ev.termin(titel, von, bis, zeit, name, "", ort, link)
        if t and (t["bis"] or t["datum"]) >= heute.isoformat():
            termine.setdefault((ev.worte(t["titel"]), t["datum"]), t)
    # dieselbe Veranstaltung an vielen Tagen: aufeinanderfolgende Tage zusammenfassen
    gruppen = {}
    for t in termine.values():
        gruppen.setdefault((ev.worte(t["titel"]), t["adresse"]), []).append(t)
    liste = []
    for g in gruppen.values():
        g.sort(key=lambda t: t["datum"])
        if len(g) >= 4:  # wöchentliche Gruppen und Dauertermine: nur die nächsten zeigen
            g = g[:1 if g[0]["kategorie"] == "familie" else 4]
        for von, bis, _ in ev.zusammenfassen([(date.fromisoformat(t["datum"]), date.fromisoformat(t["bis"] or t["datum"]), "") for t in g]):
            t = next(t for t in g if t["datum"] == von.isoformat())
            liste.append({**t, "bis": bis.isoformat() if bis > von else None})
    angaben["passend"] = len(liste)
    for t in liste:
        t["zeit"] = "" if t["zeit"].startswith("ab 00:00") else re.sub(r"^(\d\d:\d\d)–23:59 Uhr$", r"ab \1 Uhr", t["zeit"])
    return liste, angaben
