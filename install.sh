#!/usr/bin/env bash
# HamAI installer for Raspberry Pi OS / Debian / Ubuntu.
#
#   git clone https://github.com/jeepmanct/hamai-public ~/hamai && cd ~/hamai && ./install.sh
#
# Safe to re-run: it never overwrites config.toml, keys, passwords or an existing crontab block.
#
# Options:
#   --api-key KEY      Claude API key (otherwise asked; leave empty to run on keyword tagging only)
#   --password PW      require this password for the web panel (otherwise asked; empty = no login)
#   --email ADDR       digest recipient (the digest still needs mail.conf, see README)
#   --callsign CALL    your callsign (otherwise asked; optional)
#   --grid GRID        Maidenhead grid square, for beam headings and distance (otherwise asked; optional)
#   --state XX         US state, two letters, for nearby contests and hamfests (otherwise asked; optional)
#   --timezone ZONE    e.g. America/Chicago (otherwise this machine's zone)
#   --semantic         also set up "search by meaning" (fastembed in .venv-embed, ~300 MB download)
#   --no-apt           do not install system packages
#   --no-cron          do not touch the crontab
#   --no-start         do not start the web panel or run the first collection
#   --print-cron       print the cron block that would be installed, then exit
#   -y, --yes          never ask questions (use the flags above)
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
API_KEY=""; PASSWORD=""; EMAIL=""; CALLSIGN=""; GRID=""; STATE=""; TZNAME=""; SEMANTIC=0; APT=1; CRON=1; START=1; ASK=1; PRINT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --api-key) API_KEY="$2"; shift ;;
    --password) PASSWORD="$2"; shift ;;
    --email) EMAIL="$2"; shift ;;
    --callsign) CALLSIGN="$2"; shift ;;
    --grid) GRID="$2"; shift ;;
    --state) STATE="$2"; shift ;;
    --timezone) TZNAME="$2"; shift ;;
    --semantic) SEMANTIC=1 ;;
    --no-apt) APT=0 ;;
    --no-cron) CRON=0 ;;
    --no-start) START=0 ;;
    --print-cron) PRINT=1 ;;
    -y|--yes) ASK=0 ;;
    -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[ -t 0 ] || ASK=0

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
have_mail() { [ -f mail.conf ] && [ -f mail-password.txt ]; }

cron_block() {
  # the digest jobs need SMTP settings; leave them out until mail.conf exists
  if have_mail; then cat crontab.template; else grep -v -e 'digest.py' crontab.template; fi | sed "s|@DIR@|$DIR|g"
}
if [ "$PRINT" = 1 ]; then cron_block; exit 0; fi

say "1/7 Checking Python"
python3 - <<'EOF' || { echo "Python 3.11+ is required (tomllib)." >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
EOF
python3 --version

say "2/7 System packages"
NEED=()
python3 -c 'import requests' 2>/dev/null || NEED+=(python3-requests)
python3 -c 'import numpy' 2>/dev/null || NEED+=(python3-numpy)
python3 -c 'import yaml' 2>/dev/null || NEED+=(python3-yaml)
python3 -c 'import bs4' 2>/dev/null || NEED+=(python3-bs4)
python3 -c 'import lxml' 2>/dev/null || NEED+=(python3-lxml)
command -v crontab >/dev/null || NEED+=(cron)
if [ ${#NEED[@]} -eq 0 ]; then
  echo "all present"
elif [ "$APT" = 1 ]; then
  echo "installing: ${NEED[*]}"
  sudo apt-get update -qq && sudo apt-get install -y "${NEED[@]}"
else
  echo "missing (install them yourself): ${NEED[*]}" >&2; exit 1
fi

say "3/7 Settings"
if [ ! -f config.toml ]; then
  sed -e "s|@NTFY_TOPIC@|hamai-$(python3 -c 'import secrets;print(secrets.token_hex(8))')|" \
      -e "s|@FEED_TOKEN@|$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')|" config.example.toml > config.toml
  chmod 600 config.toml
  echo "created config.toml (random feed token and ntfy topic)"
  if [ -z "$TZNAME" ]; then
    TZNAME="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)"
    if [ "$ASK" = 1 ]; then read -r -p "Time zone [${TZNAME:-America/New_York}]: " REPLY; TZNAME="${REPLY:-$TZNAME}"; fi
  fi
  python3 - "$TZNAME" <<'EOF'
import re, sys
from zoneinfo import ZoneInfo
name = sys.argv[1].strip()
try:
    ZoneInfo(name)
except Exception:
    if name:
        print(f"'{name}' is not a time zone name (like America/Chicago); the system zone will be used")
else:
    s = open("config.toml").read()
    s = re.sub(r"^(# )?timezone\s*=.*$", f'timezone = "{name}"', s, count=1, flags=re.M)
    open("config.toml", "w").write(s)
EOF
  if [ "$ASK" = 1 ]; then
    [ -n "$CALLSIGN" ] || read -r -p "Your callsign (Enter to skip): " CALLSIGN
    [ -n "$GRID" ] || read -r -p "Your grid square, e.g. FN31 (Enter to skip): " GRID
    [ -n "$STATE" ] || read -r -p "Your US state, two letters (Enter to skip): " STATE
  fi
  python3 - "$CALLSIGN" "$GRID" "$STATE" <<'EOF'
import re, sys
call, grid, state = (a.strip().upper() for a in sys.argv[1:4])
s = open("config.toml").read()
def put(key, value):
    global s
    s = re.sub(rf"^(# )?{key}\s*=.*$", lambda m: f"{key} = {value}", s, count=1, flags=re.M)
if re.fullmatch(r"[A-Z0-9/]{3,12}", call):
    put("owner_name", f'"{call}"')
if re.fullmatch(r"[A-R]{2}[0-9]{2}([A-X]{2})?", grid):   # centre of the square
    lon = (ord(grid[0]) - 65) * 20 - 180 + int(grid[2]) * 2
    lat = (ord(grid[1]) - 65) * 10 - 90 + int(grid[3])
    lon += (ord(grid[4]) - 65) / 12 + 1 / 24 if len(grid) == 6 else 1
    lat += (ord(grid[5]) - 65) / 24 + 1 / 48 if len(grid) == 6 else 0.5
    put("qth_lat", round(lat, 3))
    put("qth_lon", round(lon, 3))
elif grid:
    print(f"'{grid}' is not a grid square; set qth_lat and qth_lon in config.toml")
if re.fullmatch(r"[A-Z]{2}", state):
    put("home_state", f'"{state}"')
open("config.toml", "w").write(s)
EOF
else
  echo "config.toml exists, left alone"
fi
if [ -n "$EMAIL" ]; then
  python3 - "$EMAIL" <<'EOF'
import re, sys
s = open("config.toml").read()
s = re.sub(r"^recipients\s*=.*$", f'recipients = ["{sys.argv[1]}"]', s, count=1, flags=re.M)
open("config.toml", "w").write(s)
EOF
  echo "digest recipient set"
fi

if [ ! -f api-key.txt ]; then
  if [ -z "$API_KEY" ] && [ "$ASK" = 1 ]; then
    read -r -s -p "Claude API key for summaries and scores (Enter to skip, keyword tagging is used instead): " API_KEY; echo
  fi
  if [ -n "$API_KEY" ]; then printf '%s\n' "$API_KEY" > api-key.txt; chmod 600 api-key.txt; echo "saved api-key.txt"
  else echo "no API key: stories are tagged by keywords only. Add one later to api-key.txt."; fi
fi
if [ ! -f password.txt ]; then
  if [ -z "$PASSWORD" ] && [ "$ASK" = 1 ]; then
    read -r -s -p "Password for the web panel (Enter for none; fine if it is only reachable on your private network): " PASSWORD; echo
  fi
  if [ -n "$PASSWORD" ]; then printf '%s\n' "$PASSWORD" > password.txt; chmod 600 password.txt; echo "saved password.txt (login on)"
  else echo "no password: anyone who can reach port 8765 can read the panel"; fi
fi
mkdir -p "$HOME/hamai-backups"

say "4/7 Database and default sources"
python3 - <<'EOF'
import json, db
con = db.connect()
n = len(json.load(open("sources.json"))["feeds"])
print(f"database ready; {n} ham radio feeds in sources.json (plus Hacker News and GitHub ham topics)")
EOF

if [ "$SEMANTIC" = 1 ]; then
  say "Search by meaning (optional)"
  if [ ! -x .venv-embed/bin/python ]; then
    python3 -m venv .venv-embed && .venv-embed/bin/pip install --quiet fastembed
  fi
  echo "ready; the model (~65 MB) downloads on first use"
fi

say "5/7 Tests"
T="$(python3 -m unittest discover -s tests 2>&1 || true)"
echo "$T" | grep -E '^(Ran |OK|FAILED)' || echo "$T" | tail -3

say "6/7 Scheduled jobs"
if [ "$CRON" = 0 ]; then
  echo "skipped (--no-cron). Print the lines with: ./install.sh --print-cron"
elif crontab -l 2>/dev/null | grep -q "jobrun.py collect"; then
  echo "crontab already has the Signal Deck jobs, left alone"
else
  { crontab -l 2>/dev/null | sed '/# >>> hamai/,/# <<< hamai/d' || true
    echo "# >>> hamai (managed by install.sh; re-run it to refresh)"; cron_block; echo "# <<< hamai"; } | crontab -
  echo "installed $(cron_block | grep -c .) jobs"
  have_mail || echo "email digest jobs not installed yet: add mail.conf + mail-password.txt, then re-run ./install.sh (see README)"
fi

say "7/7 Start"
if [ "$START" = 0 ]; then
  echo "skipped (--no-start)"
else
  PORT="${HAMAI_PORT:-8765}"
  ./run-server.sh; sleep 4
  if curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" | grep -qE '^(200|401)$'; then
    echo "panel is up"; else echo "panel did not answer yet; check /tmp/hamai-app.log"; fi
  echo "first collection (about a minute, then summaries fill in every 30 min)..."
  nice -n 10 python3 collector.py 2>&1 | tail -3 || true
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
cat <<EOF

Done. Open http://${IP:-<this-pi>}:${HAMAI_PORT:-8765}/ from a device on the same network.
  - Phone alerts: install the ntfy app and subscribe to topic: $(python3 -c 'import tomllib;print(tomllib.load(open("config.toml","rb"))["ntfy_topic"])')
  - Remote access: Tailscale (tailscale serve) is the easy route; see README.
  - Email digest: needs mail.conf + mail-password.txt, then re-run ./install.sh.
EOF
