"""To-Do – Veranstaltungen mit ihren Aufgaben. Eine Datei, SQLite.

Installieren:  pip install flask
Starten:       python todo.py            (lokal, Port 5070)
Server:        gunicorn -w 2 -b 127.0.0.1:5070 todo:app

Umgebungsvariablen:
  TODO_PASSWORT  Passwort für den Login (Standard: todo)
  SECRET_KEY     zufälliger String für die Session-Cookies
  TODO_DB        Pfad zur SQLite-Datei (Standard: todo.db neben dieser Datei)
"""
import os
import sqlite3
import subprocess
from datetime import date, timedelta

from flask import Flask, abort, g, redirect, render_template, request, session, url_for
from jinja2 import DictLoader

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "bitte-aendern")
app.permanent_session_lifetime = timedelta(days=365)

PASSWORT = os.environ.get("TODO_PASSWORT", "todo")
DB = os.environ.get("TODO_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "todo.db"))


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
    abgeschlossen TEXT
);
CREATE TABLE IF NOT EXISTS punkt (
    id               INTEGER PRIMARY KEY,
    veranstaltung_id INTEGER NOT NULL REFERENCES veranstaltung(id) ON DELETE CASCADE,
    titel            TEXT NOT NULL,
    notiz            TEXT NOT NULL DEFAULT '',
    erledigt         TEXT
);
CREATE INDEX IF NOT EXISTS ix_punkt ON punkt(veranstaltung_id);
CREATE TABLE IF NOT EXISTS vorlage (
    id     INTEGER PRIMARY KEY,
    name   TEXT NOT NULL,
    punkte TEXT NOT NULL DEFAULT ''
);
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


def einrichten(conn):
    neu = not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'vorlage'").fetchone()
    conn.executescript(SCHEMA)
    if neu:  # nur beim allerersten Start: eine Beispiel-Vorlage
        conn.execute("INSERT INTO vorlage (name, punkte) VALUES (?, ?)",
                     ("Feier / Einladung", "Zu- oder Absage\nUnterkunft\nGeschenk\nAnfahrt"))
        conn.commit()


with app.app_context():
    einrichten(db())


def veranstaltung_oder_404(vid):
    v = db().execute("SELECT * FROM veranstaltung WHERE id = ?", (vid,)).fetchone()
    return v or abort(404)


def punkt_oder_404(pid):
    p = db().execute("SELECT * FROM punkt WHERE id = ?", (pid,)).fetchone()
    return p or abort(404)


def zeilen(text):
    return [z.strip(" \t-•*") for z in (text or "").splitlines() if z.strip(" \t-•*")]


def punkte_anlegen(vid, titel):
    db().executemany("INSERT INTO punkt (veranstaltung_id, titel) VALUES (?, ?)", [(vid, t) for t in titel])


def vorlage_punkte(vorlage_id):
    if not vorlage_id:
        return []
    v = db().execute("SELECT punkte FROM vorlage WHERE id = ?", (vorlage_id,)).fetchone()
    return zeilen(v["punkte"]) if v else []


@app.template_filter("datum")
def datum(iso):
    return date.fromisoformat(iso[:10]).strftime("%d.%m.%Y") if iso else ""


@app.context_processor
def immer_dabei():
    return {"version": VERSION}


# ---------------------------------------------------------------- Login

@app.before_request
def login_pflicht():
    if request.endpoint in ("login", "static", "robots") or session.get("ok"):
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
        if request.form.get("passwort") == PASSWORT:
            session.permanent = True
            session["ok"] = True
            ziel = request.args.get("next") or "/"
            if not ziel.startswith("/") or ziel.startswith("//"):
                ziel = "/"
            return redirect(ziel)
        fehler = True
    return render_template("login.html", fehler=fehler)


# ---------------------------------------------------------------- Veranstaltungen

LISTE_SQL = """
SELECT v.*, COUNT(p.id) AS gesamt, COUNT(p.erledigt) AS fertig
FROM veranstaltung v LEFT JOIN punkt p ON p.veranstaltung_id = v.id
WHERE v.abgeschlossen IS {} NULL GROUP BY v.id ORDER BY {}
"""


@app.route("/")
def index():
    offen = db().execute(LISTE_SQL.format("", "v.angelegt, v.id")).fetchall()
    fertig = db().execute(LISTE_SQL.format("NOT", "v.abgeschlossen DESC, v.id DESC")).fetchall()
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return render_template("index.html", offen=offen, fertig=fertig, vorlagen=vorlagen)


@app.route("/neu", methods=["POST"])
def neu():
    titel = request.form.get("titel", "").strip()
    if not titel:
        return redirect(url_for("index"))
    cur = db().execute("INSERT INTO veranstaltung (titel, angelegt) VALUES (?, ?)", (titel, date.today().isoformat()))
    punkte_anlegen(cur.lastrowid, vorlage_punkte(request.form.get("vorlage", type=int)))
    db().commit()
    return redirect(url_for("veranstaltung", vid=cur.lastrowid))


@app.route("/v/<int:vid>")
def veranstaltung(vid):
    v = veranstaltung_oder_404(vid)
    punkte = db().execute(
        "SELECT * FROM punkt WHERE veranstaltung_id = ? ORDER BY erledigt IS NOT NULL, erledigt, id", (vid,)).fetchall()
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return render_template("veranstaltung.html", v=v, punkte=punkte, vorlagen=vorlagen,
                           fertig=sum(1 for p in punkte if p["erledigt"]))


@app.route("/v/<int:vid>/punkte", methods=["POST"])
def punkte_dazu(vid):
    veranstaltung_oder_404(vid)
    # mehrere Zeilen eingefügt = mehrere To-Dos; aus einer Vorlage nur, was noch nicht auf der Liste steht
    da = {r[0].casefold() for r in db().execute("SELECT titel FROM punkt WHERE veranstaltung_id = ?", (vid,))}
    aus_vorlage = [t for t in vorlage_punkte(request.form.get("vorlage", type=int)) if t.casefold() not in da]
    punkte_anlegen(vid, zeilen(request.form.get("titel")) + aus_vorlage)
    db().commit()
    return redirect(url_for("veranstaltung", vid=vid) + "#neu")


@app.route("/v/<int:vid>/bearbeiten", methods=["GET", "POST"])
def veranstaltung_bearbeiten(vid):
    v = veranstaltung_oder_404(vid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM veranstaltung WHERE id = ?", (vid,))
            db().commit()
            return redirect(url_for("index"))
        titel = request.form.get("titel", "").strip() or v["titel"]
        db().execute("UPDATE veranstaltung SET titel = ?, notiz = ? WHERE id = ?",
                     (titel, request.form.get("notiz", "").strip(), vid))
        db().commit()
        return redirect(url_for("veranstaltung", vid=vid))
    return render_template("veranstaltung_bearbeiten.html", v=v)


@app.route("/v/<int:vid>/abschliessen", methods=["POST"])
def abschliessen(vid):
    v = veranstaltung_oder_404(vid)
    wert = None if v["abgeschlossen"] else date.today().isoformat()
    db().execute("UPDATE veranstaltung SET abgeschlossen = ? WHERE id = ?", (wert, vid))
    db().commit()
    return redirect(url_for("index") if wert else url_for("veranstaltung", vid=vid))


@app.route("/v/<int:vid>/als-vorlage", methods=["POST"])
def als_vorlage(vid):
    v = veranstaltung_oder_404(vid)
    titel = [r["titel"] for r in db().execute("SELECT titel FROM punkt WHERE veranstaltung_id = ? ORDER BY id", (vid,))]
    cur = db().execute("INSERT INTO vorlage (name, punkte) VALUES (?, ?)", (v["titel"], "\n".join(titel)))
    db().commit()
    return redirect(url_for("vorlage", vid=cur.lastrowid))


# ---------------------------------------------------------------- To-Dos

@app.route("/p/<int:pid>/haken", methods=["POST"])
def haken(pid):
    p = punkt_oder_404(pid)
    wert = None if p["erledigt"] else date.today().isoformat()
    db().execute("UPDATE punkt SET erledigt = ? WHERE id = ?", (wert, pid))
    db().commit()
    if request.headers.get("X-Leise"):
        return "", 204
    return redirect(url_for("veranstaltung", vid=p["veranstaltung_id"]))


@app.route("/p/<int:pid>", methods=["GET", "POST"])
def punkt(pid):
    p = punkt_oder_404(pid)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM punkt WHERE id = ?", (pid,))
        else:
            titel = request.form.get("titel", "").strip() or p["titel"]
            db().execute("UPDATE punkt SET titel = ?, notiz = ? WHERE id = ?",
                         (titel, request.form.get("notiz", "").strip(), pid))
        db().commit()
        return redirect(url_for("veranstaltung", vid=p["veranstaltung_id"]))
    return render_template("punkt.html", p=p, v=veranstaltung_oder_404(p["veranstaltung_id"]))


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
    return render_template("vorlagen.html", vorlagen=liste, zeilen=zeilen)


@app.route("/vorlagen/<int:vid>", methods=["GET", "POST"])
def vorlage(vid):
    v = db().execute("SELECT * FROM vorlage WHERE id = ?", (vid,)).fetchone() or abort(404)
    if request.method == "POST":
        if request.form.get("loeschen"):
            db().execute("DELETE FROM vorlage WHERE id = ?", (vid,))
        else:
            name = request.form.get("name", "").strip() or v["name"]
            db().execute("UPDATE vorlage SET name = ?, punkte = ? WHERE id = ?",
                         (name, "\n".join(zeilen(request.form.get("punkte"))), vid))
        db().commit()
        return redirect(url_for("vorlagen"))
    return render_template("vorlage.html", v=v)


# ---------------------------------------------------------------- Vorlagen fürs HTML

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
header{display:flex;gap:1rem;align-items:baseline;padding:.8rem 1rem;background:var(--akzent);color:#fff}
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
.balken{height:4px;background:var(--linie);border-radius:2px;margin-top:.35rem;overflow:hidden}
.balken i{display:block;height:100%;background:var(--akzent)}
form.haken{margin:0;flex:none}
form.haken button{width:1.6rem;height:1.6rem;margin:0;padding:0;border:2px solid var(--grau);border-radius:5px;background:#fff;position:relative}
li.erledigt form.haken button{background:var(--akzent);border-color:var(--akzent)}
li.erledigt form.haken button::after{content:"";position:absolute;left:.45rem;top:.18rem;width:.35rem;height:.7rem;border:solid #fff;border-width:0 2px 2px 0;transform:rotate(45deg)}
li.erledigt a.text{color:var(--grau)}
li.erledigt a.text .t{text-decoration:line-through}
.notizpunkt{color:var(--grau);font-size:.8rem;margin-left:.3rem}
details summary{cursor:pointer;color:var(--grau);padding:.2rem 0}
.kopf{display:flex;gap:.8rem;align-items:baseline}
.kopf h2{margin:0;flex:1}
.kopf a{color:var(--akzent);font-size:.9rem;text-decoration:none}
.notiz{white-space:pre-line;color:var(--grau);margin:.4rem 0 0}
.leer{color:var(--grau)}
.aktionen{display:flex;gap:.5rem;flex-wrap:wrap}
.aktionen form{flex:1;min-width:10rem;margin:0}
.aktionen button{margin-top:0}
.version{color:var(--grau);font-size:.75rem;text-align:center;margin:1.5rem 0 .5rem}
h1{font-size:1rem;color:var(--grau);font-weight:normal;margin:.2rem 0 .8rem}
h2{margin:0 0 .3rem;font-size:1.15rem}
p{margin:.3rem 0}
</style>
</head><body>
{% block header %}<header><strong>To-Do</strong>
<a href="{{ url_for('index') }}">Übersicht</a><a href="{{ url_for('vorlagen') }}">Vorlagen</a></header>{% endblock %}
<main>{% block inhalt %}{% endblock %}
<p class="version">{{ version }}</p></main>
<script>
// Abhaken ohne Neuladen; ohne JavaScript funktioniert das Formular ganz normal
document.addEventListener("submit", async e => {
  const f = e.target;
  if (f.classList.contains("haken")) {
    e.preventDefault();
    const r = await fetch(f.action, {method: "POST", headers: {"X-Leise": "1"}});
    if (r.ok) f.closest("li").classList.toggle("erledigt"); else f.submit();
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

<div class="karte">
  {% if offen %}
  <ul class="liste">
  {% for v in offen %}
    <li><a class="text" href="{{ url_for('veranstaltung', vid=v.id) }}">{{ v.titel }}
      {% if v.gesamt %}<div class="balken"><i style="width:{{ (100 * v.fertig / v.gesamt)|round|int }}%"></i></div>{% endif %}</a>
      {% if v.gesamt %}<span class="meta">{{ v.fertig }}/{{ v.gesamt }}</span>{% endif %}</li>
  {% endfor %}
  </ul>
  {% else %}<p class="leer">Keine offenen Veranstaltungen.</p>{% endif %}
</div>

<form class="karte" method="post" action="{{ url_for('neu') }}">
  <label for="titel" style="margin-top:0">Neue Veranstaltung</label>
  <input id="titel" name="titel" placeholder="z. B. Hochzeit Anna & Tim" required>
  {% if vorlagen %}
  <select name="vorlage" style="margin-top:.5rem">
    <option value="">ohne Vorlage</option>
    {% for t in vorlagen %}<option value="{{ t.id }}">Vorlage: {{ t.name }}</option>{% endfor %}
  </select>
  {% endif %}
  <button>Anlegen</button>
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

"veranstaltung.html": """{% extends "base.html" %}
{% block titel %}{{ v.titel }}{% endblock %}
{% block inhalt %}
<div class="karte">
  <div class="kopf"><h2>{{ v.titel }}</h2><a href="{{ url_for('veranstaltung_bearbeiten', vid=v.id) }}">Bearbeiten</a></div>
  {% if v.abgeschlossen %}<p class="meta">Abgeschlossen am {{ v.abgeschlossen|datum }}</p>{% endif %}
  {% if v.notiz %}<p class="notiz">{{ v.notiz }}</p>{% endif %}
</div>

<div class="karte">
  {% if punkte %}
  <ul class="liste">
  {% for p in punkte %}
    <li class="{{ 'erledigt' if p.erledigt }}" id="p{{ p.id }}">
      <form class="haken" method="post" action="{{ url_for('haken', pid=p.id) }}"><button aria-label="abhaken"></button></form>
      <a class="text" href="{{ url_for('punkt', pid=p.id) }}"><span class="t">{{ p.titel }}</span>{% if p.notiz %}<span class="klein">{{ p.notiz }}</span>{% endif %}</a>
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
  <label for="titel" style="margin-top:0">Veranstaltung</label>
  <input id="titel" name="titel" value="{{ v.titel }}" required>
  <label for="notiz">Notiz</label>
  <textarea id="notiz" name="notiz" placeholder="Datum, Ort, Wer kommt mit …">{{ v.notiz }}</textarea>
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ url_for('veranstaltung', vid=v.id) }}">Abbrechen</a>
</form>
<form method="post" data-frage="Veranstaltung „{{ v.titel }}“ mit allen To-Dos löschen?">
  <button class="warn" name="loeschen" value="1">Veranstaltung löschen</button>
</form>
{% endblock %}""",

"punkt.html": """{% extends "base.html" %}
{% block inhalt %}
<h1><a href="{{ url_for('veranstaltung', vid=v.id) }}" style="color:inherit">‹ {{ v.titel }}</a></h1>
<form class="karte" method="post">
  <label for="titel" style="margin-top:0">To-Do</label>
  <input id="titel" name="titel" value="{{ p.titel }}" required>
  <label for="notiz">Notiz</label>
  <textarea id="notiz" name="notiz" placeholder="Links, Preise, Bestellnummer …" autofocus>{{ p.notiz }}</textarea>
  {% if p.erledigt %}<p class="meta">Erledigt am {{ p.erledigt|datum }}</p>{% endif %}
  <button>Speichern</button>
</form>
<form method="post" data-frage="To-Do „{{ p.titel }}“ löschen?">
  <button class="warn" name="loeschen" value="1">To-Do löschen</button>
</form>
{% endblock %}""",

"vorlagen.html": """{% extends "base.html" %}
{% block inhalt %}
<div class="karte">
  {% if vorlagen %}
  <ul class="liste">
  {% for t in vorlagen %}
    <li><a class="text" href="{{ url_for('vorlage', vid=t.id) }}">{{ t.name }}
      <span class="klein">{{ zeilen(t.punkte)|join(', ') or 'noch leer' }}</span></a></li>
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
  <label for="punkte">To-Dos (eins pro Zeile)</label>
  <textarea id="punkte" name="punkte" rows="10" {{ 'autofocus' if not v.punkte }}>{{ v.punkte }}</textarea>
  <button>Speichern</button>
  <a class="knopf zweit" href="{{ url_for('vorlagen') }}">Abbrechen</a>
</form>
<form method="post" data-frage="Vorlage „{{ v.name }}“ löschen?">
  <button class="warn" name="loeschen" value="1">Vorlage löschen</button>
</form>
{% endblock %}""",
}

app.jinja_loader = DictLoader(TEMPLATES)

if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5070)))
