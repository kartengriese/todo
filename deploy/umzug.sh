#!/usr/bin/env bash
# App (und das Dokumentenarchiv, falls eingerichtet) auf eine neue Adresse umziehen.
#
# Vorher: DNS-Eintrag (A) für die neue Adresse auf diesen Server anlegen.
# Dann:   bash /opt/todo/deploy/umzug.sh neu.kartengriese.de
#
# Daten, Passwort und Einstellungen bleiben. Die alte Adresse leitet danach auf die neue weiter.
set -euo pipefail

ENVFILE="/etc/todo.env"
HIER="$(cd "$(dirname "$0")" && pwd)"
NEU="${1:-}"

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
[ -f "$ENVFILE" ] || { echo "$ENVFILE fehlt – erst installieren."; exit 1; }
[[ "$NEU" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { echo "Aufruf: bash umzug.sh neu.kartengriese.de (nur der Name, ohne https://)"; exit 1; }
ALT="$(grep '^BASE_URL=' "$ENVFILE" | cut -d= -f2 | sed 's#^https\?://##')"
[ "$ALT" != "$NEU" ] || { echo "$NEU ist schon die Adresse der App."; exit 1; }
ALTCONF="/etc/nginx/sites-available/$ALT"
[ ! -e "/etc/nginx/sites-available/$NEU" ] || { echo "$NEU ist in nginx schon belegt, bitte einen anderen Namen nehmen."; exit 1; }

DNS_IP="$(getent ahostsv4 "$NEU" | awk 'NR==1{print $1}' || true)"
if [ -z "$DNS_IP" ] || ! hostname -I | tr ' ' '\n' | grep -qx "$DNS_IP"; then
    echo "!! $NEU zeigt noch nicht auf diesen Server (DNS: ${DNS_IP:-kein Eintrag}). Nichts geändert."
    exit 1
fi

echo "== $ALT -> $NEU"
cp -p "$ENVFILE" "$ENVFILE.vor-umzug"
zurueck() {
    cp -p "$ENVFILE.vor-umzug" "$ENVFILE"
    rm -f "/etc/nginx/sites-enabled/$NEU" "/etc/nginx/sites-available/$NEU"
    nginx -t -q && systemctl reload nginx
    systemctl restart todo
    echo "!! Umzug hat nicht geklappt, $ALT läuft weiter wie vorher."
}
trap zurueck ERR
sed -i "s#^BASE_URL=.*#BASE_URL=https://$NEU#" "$ENVFILE"
bash "$HIER/install.sh" "$NEU"
trap - ERR

if [ -f /opt/dokumente/docker-compose.yml ]; then
    bash "$HIER/dokumente.sh"
fi

echo "== Alte Adresse leitet weiter"
if [ -f "$ALTCONF" ] && ! grep -q '# Umzug' "$ALTCONF"; then
    SICHERUNG="/root/nginx-$ALT-$(date +%F-%H%M%S).conf"
    cp "$ALTCONF" "$SICHERUNG"
    sed -i "0,/^[[:space:]]*location \/ {/s||    return 301 https://$NEU\$request_uri; \# Umzug\n&|" "$ALTCONF"
    if ! grep -q '# Umzug' "$ALTCONF" || ! nginx -t -q; then
        cp "$SICHERUNG" "$ALTCONF"
        echo "!! Weiterleitung ging nicht, die alte Adresse zeigt weiter direkt auf die App."
    fi
fi
systemctl reload nginx

echo
echo "Umgezogen: https://$NEU"
echo "Einmal neu anmelden, Symbol auf dem Startbildschirm neu anlegen und das Event-Kalender-Abo mit der neuen Adresse neu eintragen."
