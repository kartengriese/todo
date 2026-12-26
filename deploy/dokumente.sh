#!/usr/bin/env bash
# Dokumentenarchiv (Paperless-ngx) unter https://todo.kartengriese.de/dokumente einrichten.
#
# Einrichten (auch erneut ausführen, um zu reparieren):   bash /opt/todo/deploy/dokumente.sh
# Backup-Ziel außerhalb des Servers einrichten/ändern:    bash /opt/todo/deploy/dokumente.sh --backup-ziel
# Backup jetzt laufen lassen:                             bash /opt/todo/deploy/dokumente.sh --backup
# Prüfen, ob sich das Backup zurückholen lässt:           bash /opt/todo/deploy/dokumente.sh --test
# Neue Paperless-Version holen (macht vorher ein Backup): bash /opt/todo/deploy/dokumente.sh --update
#
# Alles liegt in /opt/dokumente. Backup läuft jede Nacht um 3:30 Uhr, verschlüsselt mit restic.
set -euo pipefail

TODOENV="/etc/todo.env"
DIR="/opt/dokumente"
ENVFILE="$DIR/paperless.env"
BACKUPENV="/etc/dokumente-backup.env"
LOKAL="/var/backups/dokumente"
PFAD="/dokumente"
VERSION="3.6"

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }

compose() { docker compose --project-directory "$DIR" -f "$DIR/docker-compose.yml" "$@"; }

backup_laden() {
    [ -f "$BACKUPENV" ] || { echo "$BACKUPENV fehlt – erst einrichten."; exit 1; }
    set -a
    # shellcheck disable=SC1090
    . "$BACKUPENV"
    set +a
}

repo_bereit() {
    # legt das Backup-Archiv an, falls es noch keins gibt
    restic cat config >/dev/null 2>&1 || restic init
}

backup_machen() {
    backup_laden
    repo_bereit
    # kurz anhalten, damit Datenbank und Dateien zusammenpassen; danach in jedem Fall wieder starten
    trap 'compose start webserver >/dev/null 2>&1 || true' EXIT
    compose stop -t 120 webserver >/dev/null 2>&1
    restic backup --quiet --tag dokumente "$DIR"
    compose start webserver >/dev/null 2>&1
    trap - EXIT
    restic forget --quiet --tag dokumente --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune
    echo "Backup fertig: $RESTIC_REPOSITORY"
}

backup_testen() {
    backup_laden
    local ziel anzahl
    ziel="$(mktemp -d /var/tmp/dokumente-test.XXXXXX)"
    # shellcheck disable=SC2064
    trap "rm -rf '$ziel'" EXIT
    restic check --quiet
    restic restore latest --quiet --tag dokumente --target "$ziel"
    [ "$(sqlite3 "$ziel$DIR/data/db.sqlite3" 'PRAGMA integrity_check;')" = "ok" ] \
        || { echo "!! Datenbank im Backup ist beschädigt."; exit 1; }
    anzahl="$(sqlite3 "$ziel$DIR/data/db.sqlite3" 'SELECT count(*) FROM documents_document;')"
    echo "Backup lässt sich zurückholen: $anzahl Dokumente in der Datenbank," \
         "$(find "$ziel$DIR/media/documents/originals" -type f 2>/dev/null | wc -l) Originaldateien."
}

ziel_abfragen() {
    local repo key secret pw
    echo "Backup-Ziel außerhalb des Servers, S3-kompatibel (z. B. Cloudflare R2):"
    echo "  s3:https://KONTO-ID.r2.cloudflarestorage.com/BUCKET"
    read -rp "Adresse (leer = vorerst nur auf diesem Server): " repo </dev/tty
    key=""; secret=""
    if [ -n "$repo" ]; then
        case "$repo" in s3:https://*) ;; *) echo "Die Adresse muss mit s3:https:// anfangen, nichts geändert."; exit 1 ;; esac
        read -rp "Access Key ID: " key </dev/tty
        read -rsp "Secret Access Key (Eingabe bleibt unsichtbar): " secret </dev/tty; echo
        [[ "$repo$key$secret" =~ ^[A-Za-z0-9:/._+=-]+$ ]] || { echo "Unerwartete Zeichen in der Eingabe, nichts geändert."; exit 1; }
    else
        repo="$LOKAL"
    fi
    # das Backup-Passwort bleibt immer gleich, sonst wären alte Backups nicht mehr lesbar
    pw="$(sed -n 's/^RESTIC_PASSWORD=//p' "$BACKUPENV" 2>/dev/null || true)"
    [ -n "$pw" ] || pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    (umask 077; cat > "$BACKUPENV" <<ENV
RESTIC_REPOSITORY=$repo
RESTIC_PASSWORD=$pw
RESTIC_CACHE_DIR=/var/cache/restic
AWS_ACCESS_KEY_ID=$key
AWS_SECRET_ACCESS_KEY=$secret
ENV
    )
    chmod 600 "$BACKUPENV"
}

case "${1:-}" in
    "") ;;
    --backup) backup_machen; exit 0 ;;
    --test) backup_testen; exit 0 ;;
    --backup-ziel) ziel_abfragen; backup_machen; backup_testen; exit 0 ;;
    --update)
        backup_machen
        compose pull -q
        compose up -d --wait
        echo "Aktualisiert."
        exit 0 ;;
    *) sed -n '2,11p' "$0"; exit 1 ;;
esac

[ -f "$TODOENV" ] || { echo "$TODOENV fehlt – erst die To-Do-App installieren."; exit 1; }
DOMAIN="$(grep '^BASE_URL=' "$TODOENV" | cut -d= -f2 | sed 's#^https\?://##')"
NGINXCONF="/etc/nginx/sites-available/$DOMAIN"
[ -f "$NGINXCONF" ] || { echo "$NGINXCONF fehlt – erst die To-Do-App installieren."; exit 1; }

echo "== Server prüfen"
RAM="$(awk '/^MemAvailable/{print int($2/1024)}' /proc/meminfo)"
PLATZ="$(df -Pm /opt | awk 'NR==2{print $4}')"
echo "Frei: $RAM MB Arbeitsspeicher, $PLATZ MB Speicherplatz"
if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^dokumente-webserver'; then
    [ "$PLATZ" -ge 8000 ] || { echo "!! Weniger als 8 GB frei, das ist zu knapp. Abgebrochen."; exit 1; }
    if [ "$RAM" -lt 1500 ]; then
        read -rp "Wenig freier Arbeitsspeicher, deine anderen Apps könnten langsamer werden. Trotzdem weiter? (j/n): " ANTWORT </dev/tty
        case "$ANTWORT" in [jJ]*) ;; *) exit 1 ;; esac
    fi
fi

echo "== Pakete"
apt-get update -qq
apt-get install -y -qq curl python3 iproute2 sqlite3 restic >/dev/null
if ! command -v docker >/dev/null; then
    # offizielles Installationsskript von Docker
    curl -fsSL https://get.docker.com -o /root/get-docker.sh
    sh /root/get-docker.sh >/dev/null
    rm -f /root/get-docker.sh
fi
docker compose version >/dev/null 2>&1 || apt-get install -y -qq docker-compose-v2 >/dev/null \
    || { echo "!! docker compose fehlt (Paket docker-compose-plugin oder docker-compose-v2)."; exit 1; }

echo "== Einstellungen"
mkdir -p "$DIR/data" "$DIR/media"
chmod 700 "$DIR"
if [ ! -f "$ENVFILE" ]; then
    PORT=8010
    while ss -ltn | awk '{print $4}' | grep -qE ":$PORT\$"; do PORT=$((PORT + 1)); done
    (umask 077; cat > "$ENVFILE" <<ENV
PORT=$PORT
PAPERLESS_SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(64))')
ENV
    )
fi
PORT="$(sed -n 's/^PORT=//p' "$ENVFILE")"

cat > "$DIR/docker-compose.yml" <<YML
# Wird von deploy/dokumente.sh (Repo kartengriese/todo) geschrieben, Änderungen bitte dort.
name: dokumente
services:
  broker:
    image: docker.io/valkey/valkey:9-alpine
    restart: unless-stopped
    volumes:
      - redisdata:/data
  webserver:
    image: ghcr.io/paperless-ngx/paperless-ngx:$VERSION
    restart: unless-stopped
    depends_on:
      - broker
    ports:
      - "127.0.0.1:$PORT:8000"   # nur über nginx erreichbar
    volumes:
      - ./data:/usr/src/paperless/data
      - ./media:/usr/src/paperless/media
    environment:
      PAPERLESS_SECRET_KEY: \${PAPERLESS_SECRET_KEY}
      PAPERLESS_REDIS: redis://broker:6379
      PAPERLESS_DBENGINE: sqlite
      PAPERLESS_URL: https://$DOMAIN
      PAPERLESS_FORCE_SCRIPT_NAME: $PFAD
      PAPERLESS_PROXY_SSL_HEADER: '["HTTP_X_FORWARDED_PROTO", "https"]'
      PAPERLESS_ALLAUTH_TRUSTED_PROXY_COUNT: 1
      PAPERLESS_COOKIE_SECURE: "true"
      PAPERLESS_COOKIE_PREFIX: dokumente
      PAPERLESS_TIME_ZONE: Europe/Berlin
      PAPERLESS_OCR_LANGUAGE: deu+eng
      PAPERLESS_FILENAME_FORMAT: "{{ created_year }}/{{ correspondent }}/{{ created }} {{ title }}"
      PAPERLESS_CONSUMER_DISABLE: "true"   # Hochladen per Browser oder Handy-App
      PAPERLESS_TASK_WORKERS: 1            # die anderen Apps sollen flott bleiben
      PAPERLESS_THREADS_PER_WORKER: 1
volumes:
  redisdata:
YML
ln -sf paperless.env "$DIR/.env"

echo "== Paperless starten (beim ersten Mal ein paar Minuten)"
compose pull -q
compose up -d --wait --wait-timeout 600

echo "== Zugang"
# Ohne Konto dürfte sich der erste Besucher selbst eins anlegen. Deshalb erst das Konto, dann nginx.
KONTEN="$(sqlite3 -readonly "$DIR/data/db.sqlite3" 'SELECT count(*) FROM auth_user WHERE is_superuser = 1;')"
if [ "$KONTEN" = "0" ]; then
    echo "Benutzername, E-Mail (darf leer bleiben) und Passwort für dein Konto:"
    compose exec webserver createsuperuser </dev/tty
fi
KONTEN="$(sqlite3 -readonly "$DIR/data/db.sqlite3" 'SELECT count(*) FROM auth_user WHERE is_superuser = 1;')"
[ "$KONTEN" != "0" ] || { echo "!! Kein Konto angelegt. Die Seite bleibt gesperrt, Skript bitte nochmal starten."; exit 1; }

echo "== nginx"
SNIPPET="/etc/nginx/snippets/dokumente.conf"
cat > "$SNIPPET" <<NGINX
# Wird von deploy/dokumente.sh (Repo kartengriese/todo) geschrieben.
location = $PFAD { return 301 $PFAD/; }
location $PFAD/ {
    proxy_pass http://127.0.0.1:$PORT;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header Upgrade \$http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 300s;
    client_max_body_size 200M;
}
NGINX
if ! grep -q 'snippets/dokumente.conf' "$NGINXCONF"; then
    SICHERUNG="/root/nginx-$DOMAIN-$(date +%F-%H%M%S).conf"
    cp "$NGINXCONF" "$SICHERUNG"
    # vor dem ersten „location / {“ einhängen (das ist der Block mit der To-Do-App)
    sed -i '0,/^[[:space:]]*location \/ {/s||    include /etc/nginx/snippets/dokumente.conf;\n&|' "$NGINXCONF"
    if ! grep -q 'snippets/dokumente.conf' "$NGINXCONF" || ! nginx -t -q; then
        cp "$SICHERUNG" "$NGINXCONF"
        echo "!! nginx mag die Änderung nicht, alter Stand ist wiederhergestellt."
        exit 1
    fi
fi
nginx -t -q
systemctl reload nginx

echo "== Backup (jede Nacht um 3:30 Uhr)"
[ -f "$BACKUPENV" ] || ziel_abfragen
cat > /etc/systemd/system/dokumente-backup.service <<UNIT
[Unit]
Description=Dokumente: verschluesseltes Backup

[Service]
Type=oneshot
ExecStart=/bin/bash /opt/todo/deploy/dokumente.sh --backup
UNIT
cat > /etc/systemd/system/dokumente-backup.timer <<UNIT
[Unit]
Description=Dokumente: jede Nacht sichern

[Timer]
OnCalendar=*-*-* 03:30:00 Europe/Berlin
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable -q --now dokumente-backup.timer
bash "$0" --backup

echo
echo "Fertig: https://$DOMAIN$PFAD/"
echo
echo "1. Anmelden und gleich 2FA einschalten: oben rechts auf den Namen > Mein Profil."
echo "2. Backup-Passwort im Passwortmanager speichern. Ohne das ist das Backup wertlos:"
echo "   $(sed -n 's/^RESTIC_PASSWORD=//p' "$BACKUPENV")"
if grep -q "^RESTIC_REPOSITORY=$LOKAL\$" "$BACKUPENV"; then
    echo "3. !! Das Backup liegt nur auf diesem Server. Vor dem Schreddern ein Ziel außerhalb einrichten:"
    echo "   bash /opt/todo/deploy/dokumente.sh --backup-ziel"
fi
