#!/bin/sh
# cron keepalive: start the web panel if it is not already listening
DIR="$(cd "$(dirname "$0")" && pwd)"
pgrep -f "^python3 $DIR/app.py" >/dev/null || \
  (cd "$DIR" && nohup python3 "$DIR/app.py" >> /tmp/hamai-app.log 2>&1 &)
