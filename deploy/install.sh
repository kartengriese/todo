#!/usr/bin/env bash
# To-Do-App auf dem Server einrichten (oder erneut ausführen, um die Einrichtung zu reparieren).
#
# Das Repo ist privat. Der Server braucht einen eigenen Deploy-Key (nur lesen):
#   ssh-keygen -t ed25519 -N "" -f /root/.ssh/todo_deploy -C todo-server
#   Inhalt von /root/.ssh/todo_deploy.pub bei GitHub (kartengriese/todo) unter Settings > Deploy keys eintragen
# Dann:
#   GIT_SSH_COMMAND="ssh -i /root/.ssh/todo_deploy -o StrictHostKeyChecking=accept-new" \
#     git clone git@github.com:kartengriese/todo.git /root/todo
#   bash /root/todo/deploy/install.sh todo.kartengriese.de
# Erneut ausführen:   bash /opt/todo/deploy/install.sh   (Domain wird aus /etc/todo.env gelesen)
# Passwort ändern:    bash /opt/todo/deploy/install.sh --passwort
# Postfach für die Sendungen einrichten/ändern:   bash /opt/todo/deploy/install.sh --mail
# Claude-Durchsicht der Events einrichten (API-Schlüssel):   bash /opt/todo/deploy/install.sh --ki
#
# Danach holt sich der Server neue Versionen von GitHub automatisch (alle 5 Minuten).
# Daten, Passwort und Zertifikat bleiben bei jedem Lauf erhalten.
set -euo pipefail

ENVFILE="/etc/todo.env"

passwort_abfragen() {
    # fragt das Passwort zweimal ab; leer lassen = zufälliges Passwort
    local a b
    while true; do
        read -rsp "Passwort für die App (leer = zufällig): " a </dev/tty; echo >&2
        if [ -z "$a" ]; then python3 -c 'import secrets; print(secrets.token_urlsafe(9))'; return; fi
        read -rsp "Passwort wiederholen: " b </dev/tty; echo >&2
        [ "$a" = "$b" ] && { printf '%s\n' "$a"; return; }
        echo "Passwörter stimmen nicht überein, nochmal." >&2
    done
}

mail_abfragen() {
    # schreibt MAIL_USER und MAIL_PASSWORT in die Einstellungen; leere Adresse = kein Mailabruf
    local user pw rest
    read -rp "Postfach für die Sendungen (volle Mailadresse, leer = keins): " user </dev/tty
    pw=""
    if [ -n "$user" ]; then
        while true; do
            read -rsp "Passwort des Postfachs: " pw </dev/tty; echo >&2
            case "$pw" in *"'"*) echo "Bitte ein Passwort ohne ' verwenden." >&2 ;; "") ;; *) break ;; esac
        done
    fi
    rest="$(grep -v -E '^MAIL_(USER|PASSWORT)=' "$ENVFILE" || true)"
    printf '%s\nMAIL_USER=%s\nMAIL_PASSWORT='"'"'%s'"'"'\n' "$rest" "$user" "$pw" > "$ENVFILE"
}

if [ "${1:-}" = "--mail" ]; then
    [ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
    [ -f "$ENVFILE" ] || { echo "$ENVFILE fehlt – erst installieren."; exit 1; }
    mail_abfragen
    shift
    set -- ""   # danach normal weiter (legt den Timer an und ruft einmal ab)
fi

if [ "${1:-}" = "--passwort" ]; then
    [ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
    [ -f "$ENVFILE" ] || { echo "$ENVFILE fehlt – erst installieren."; exit 1; }
    PW="$(passwort_abfragen)"
    REST="$(grep -v '^TODO_PASSWORT=' "$ENVFILE")"
    printf 'TODO_PASSWORT=%s\n%s\n' "$PW" "$REST" > "$ENVFILE"
    systemctl restart todo
    echo "Passwort geändert (gilt für neue Anmeldungen, angemeldete Geräte bleiben angemeldet)."
    exit 0
fi

if [ "${1:-}" = "--ki" ]; then
    [ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
    [ -f "$ENVFILE" ] || { echo "$ENVFILE fehlt – erst installieren."; exit 1; }
    KEY=""
    VEREIN="$(sed -n "s/^ANTHROPIC_API_KEY=//p" /etc/verein.env 2>/dev/null | tail -1 | tr -d "\"'" || true)"
    if [ -n "$VEREIN" ]; then
        read -rp "Schlüssel der Vereinsapp mitbenutzen? (j/n): " ANTWORT </dev/tty
        case "$ANTWORT" in [jJ]*) KEY="$VEREIN" ;; esac
    fi
    if [ -z "$KEY" ]; then
        read -rsp "Claude-API-Schlüssel einfügen (Eingabe bleibt unsichtbar): " KEY </dev/tty; echo
    fi
    [[ "$KEY" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "Das sieht nicht wie ein Schlüssel aus, nichts geändert."; exit 1; }
    REST="$(grep -v '^ANTHROPIC_API_KEY=' "$ENVFILE")"
    printf '%s\nANTHROPIC_API_KEY=%s\n' "$REST" "$KEY" > "$ENVFILE"
    systemctl restart todo
    echo "Gespeichert. Erste Durchsicht läuft, das dauert ein paar Minuten …"
    if systemd-run --wait --quiet --pipe -p User=todo -p Group=todo -p EnvironmentFile="$ENVFILE" \
            -p WorkingDirectory=/opt/todo /opt/todo/venv/bin/python todo.py ki; then
        echo "Klappt – ab jetzt läuft sie nach jedem Abruf mit."
    else
        echo "!! Hat nicht geklappt, die Meldung steht oben. Die Stichwörter gelten weiter."
        exit 1
    fi
    exit 0
fi

REPO="git@github.com:kartengriese/todo.git"
KEY="/root/.ssh/todo_deploy"
SSHCMD="ssh -i $KEY -o StrictHostKeyChecking=accept-new"
[ -f "$KEY" ] || { echo "Deploy-Key $KEY fehlt (siehe Kopf dieses Skripts)."; exit 1; }
export GIT_SSH_COMMAND="$SSHCMD"
APPDIR="/opt/todo"
DATADIR="/var/lib/todo"
BACKUPDIR="/var/backups/todo"

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }

DOMAIN="${1:-}"
if [ -z "$DOMAIN" ] && [ -f "$ENVFILE" ]; then
    DOMAIN="$(grep '^BASE_URL=' "$ENVFILE" | cut -d= -f2 | sed 's#^https\?://##')"
fi
[ -n "$DOMAIN" ] || { echo "Domain fehlt. Aufruf: bash install.sh todo.kartengriese.de"; exit 1; }

echo "== Pakete"
apt-get update -qq
apt-get install -y -qq git python3 python3-venv sqlite3 iproute2 curl nginx certbot python3-certbot-nginx >/dev/null

echo "== Benutzer und Ordner"
id todo >/dev/null 2>&1 || useradd --system --home "$APPDIR" --shell /usr/sbin/nologin todo
mkdir -p "$DATADIR" "$BACKUPDIR"
chown todo:todo "$DATADIR"
chmod 750 "$DATADIR" "$BACKUPDIR"

echo "== Code von GitHub"
if [ ! -d "$APPDIR/.git" ]; then
    rm -rf "$APPDIR.neu"
    git clone -q "$REPO" "$APPDIR.neu"
    git -C "$APPDIR.neu" config core.sshCommand "$SSHCMD"
    [ -d "$APPDIR/venv" ] && mv "$APPDIR/venv" "$APPDIR.neu/venv"
    rm -rf "$APPDIR"
    mv "$APPDIR.neu" "$APPDIR"
else
    git -C "$APPDIR" config core.sshCommand "$SSHCMD"
    git -C "$APPDIR" fetch -q origin main
    git -C "$APPDIR" reset -q --hard origin/main
fi

echo "== Python-Umgebung"
[ -d "$APPDIR/venv" ] || python3 -m venv "$APPDIR/venv"
"$APPDIR/venv/bin/pip" install -q --upgrade -r "$APPDIR/requirements.txt"

echo "== Einstellungen"
if [ ! -f "$ENVFILE" ]; then
    PORT=5070
    while ss -ltn | awk '{print $4}' | grep -qE ":$PORT\$"; do PORT=$((PORT + 1)); done
    PW="$(passwort_abfragen)"
    cat > "$ENVFILE" <<ENV
TODO_PASSWORT=$PW
SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
TODO_DB=$DATADIR/todo.db
BASE_URL=https://$DOMAIN
PORT=$PORT
ENV
    chmod 640 "$ENVFILE"
    chgrp todo "$ENVFILE"
fi
# eigenes ntfy-Thema für die Erinnerungen (zufälliger Name = nur für dich)
grep -q '^NTFY_THEMA=' "$ENVFILE" || echo "NTFY_THEMA=todo-$(python3 -c 'import secrets; print(secrets.token_hex(12))')" >> "$ENVFILE"
# Postfach für den Reiter „Sendungen“ (wird nur einmal gefragt)
grep -q '^MAIL_USER=' "$ENVFILE" || mail_abfragen
PORT="$(grep '^PORT=' "$ENVFILE" | cut -d= -f2)"
THEMA="$(grep '^NTFY_THEMA=' "$ENVFILE" | cut -d= -f2)"
MAILUSER="$(grep '^MAIL_USER=' "$ENVFILE" | cut -d= -f2)"

echo "== Dienst (Port $PORT)"
cat > /etc/systemd/system/todo.service <<UNIT
[Unit]
Description=To-Do
After=network.target

[Service]
User=todo
Group=todo
WorkingDirectory=$APPDIR
EnvironmentFile=$ENVFILE
ExecStart=$APPDIR/venv/bin/gunicorn -w 2 --timeout 60 -b 127.0.0.1:$PORT todo:app
Restart=always

[Install]
WantedBy=multi-user.target
UNIT

echo "== Automatisches Update von GitHub (alle 5 Minuten)"
cat > /etc/systemd/system/todo-update.service <<UNIT
[Unit]
Description=To-Do: Update von GitHub

[Service]
Type=oneshot
ExecStart=/bin/bash $APPDIR/deploy/update.sh
UNIT
cat > /etc/systemd/system/todo-update.timer <<UNIT
[Unit]
Description=To-Do: alle 5 Minuten auf Updates pruefen

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT

echo "== Erinnerungen per ntfy (täglich 8 Uhr)"
cat > /etc/systemd/system/todo-erinnern.service <<UNIT
[Unit]
Description=To-Do: Vorfristen und Termine per ntfy melden

[Service]
Type=oneshot
User=todo
Group=todo
WorkingDirectory=$APPDIR
EnvironmentFile=$ENVFILE
ExecStart=$APPDIR/venv/bin/python todo.py erinnern
UNIT
cat > /etc/systemd/system/todo-erinnern.timer <<UNIT
[Unit]
Description=To-Do: taeglich um 8 Uhr an Fristen erinnern

[Timer]
OnCalendar=*-*-* 08:00:00 Europe/Berlin
Persistent=true

[Install]
WantedBy=timers.target
UNIT

echo "== Sendungen aus den Mails (stündlich)"
cat > /etc/systemd/system/todo-mails.service <<UNIT
[Unit]
Description=To-Do: Tracking-Links aus neuen Mails holen

[Service]
Type=oneshot
User=todo
Group=todo
WorkingDirectory=$APPDIR
EnvironmentFile=$ENVFILE
ExecStart=$APPDIR/venv/bin/python todo.py mails
UNIT
cat > /etc/systemd/system/todo-mails.timer <<UNIT
[Unit]
Description=To-Do: stuendlich Mails nach Sendungen durchsehen

[Timer]
OnBootSec=3min
OnUnitActiveSec=1h

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable -q todo todo-update.timer todo-erinnern.timer
systemctl restart todo
systemctl start todo-update.timer todo-erinnern.timer
if [ -n "$MAILUSER" ]; then
    systemctl enable -q todo-mails.timer
    systemctl start todo-mails.timer
else
    systemctl disable -q --now todo-mails.timer 2>/dev/null || true
fi

echo "== Tägliches Backup nach $BACKUPDIR (14 Tage)"
cat > /etc/cron.daily/todo-backup <<'CRON'
#!/bin/sh
sqlite3 /var/lib/todo/todo.db ".backup '/var/backups/todo/todo-$(date +%F).db'"
find /var/backups/todo -name '*.db' -mtime +14 -delete
CRON
chmod 755 /etc/cron.daily/todo-backup

echo "== nginx"
NGINXCONF="/etc/nginx/sites-available/$DOMAIN"
if [ ! -f "$NGINXCONF" ]; then
    cat > "$NGINXCONF" <<NGINX
server {
    listen 80;
    server_name $DOMAIN;
    add_header X-Robots-Tag "noindex, nofollow" always;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
NGINX
    ln -sf "$NGINXCONF" "/etc/nginx/sites-enabled/$DOMAIN"
fi
nginx -t -q
systemctl reload nginx

echo "== HTTPS"
if [ -d "/etc/letsencrypt/live/$DOMAIN" ]; then
    echo "Zertifikat ist schon da."
else
    DNS_IP="$(getent ahostsv4 "$DOMAIN" | awk 'NR==1{print $1}' || true)"
    if [ -z "$DNS_IP" ] || ! hostname -I | tr ' ' '\n' | grep -qx "$DNS_IP"; then
        echo
        echo "!! $DOMAIN zeigt noch nicht auf diesen Server (DNS: ${DNS_IP:-kein Eintrag})."
        echo "!! DNS-Eintrag anlegen, ein paar Minuten warten und das Skript nochmal starten."
        exit 1
    fi
    certbot --nginx -d "$DOMAIN" --redirect --non-interactive --agree-tos --register-unsafely-without-email -q
fi

sleep 1
if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/login"; then
    echo
    echo "Fertig: https://$DOMAIN"
    echo "Passwort: $(grep '^TODO_PASSWORT=' "$ENVFILE" | cut -d= -f2)  (steht in $ENVFILE)"
    echo "Updates: automatisch alle 5 Minuten von GitHub."
    echo
    echo "Erinnerungen: in der ntfy-App das Thema abonnieren:  $THEMA"
    if systemd-run --wait --quiet -p User=todo -p Group=todo -p EnvironmentFile="$ENVFILE" \
            -p WorkingDirectory="$APPDIR" "$APPDIR/venv/bin/python" todo.py testpush; then
        echo "Eine Testnachricht ist unterwegs."
    else
        echo "!! Testnachricht ging nicht raus (ntfy nicht erreichbar?)."
    fi
    if [ -n "$MAILUSER" ]; then
        echo
        echo "Sendungen: Postfach $MAILUSER wird abgerufen (beim ersten Mal alles ab 10.12.2026) …"
        if systemd-run --wait --quiet --pipe -p User=todo -p Group=todo -p EnvironmentFile="$ENVFILE" \
                -p WorkingDirectory="$APPDIR" "$APPDIR/venv/bin/python" todo.py mails; then
            echo "Klappt – danach automatisch stündlich."
        else
            echo "!! Mailabruf ging nicht (Passwort falsch?). Neu eingeben mit:  bash $APPDIR/deploy/install.sh --mail"
        fi
    fi
else
    echo "!! Die App antwortet nicht. Log ansehen mit:  journalctl -u todo -n 50"
    exit 1
fi
