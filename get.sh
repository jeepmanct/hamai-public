#!/usr/bin/env bash
# One-line install on a Raspberry Pi:
#   curl -fsSL https://raw.githubusercontent.com/jeepmanct/hamai-public/main/get.sh -o get.sh && bash get.sh
# Any options are passed on to install.sh. Set HAMAI_DIR to install somewhere other than ~/hamai.
set -euo pipefail
DIR="${HAMAI_DIR:-$HOME/hamai}"
if ! command -v git >/dev/null; then sudo apt-get update -qq && sudo apt-get install -y git; fi
if [ -d "$DIR/.git" ]; then
  echo "updating $DIR"; git -C "$DIR" pull --ff-only
elif [ -e "$DIR" ]; then
  echo "$DIR already exists and is not a git checkout; set HAMAI_DIR to another folder" >&2; exit 1
else
  git clone https://github.com/jeepmanct/hamai-public "$DIR"
fi
exec "$DIR/install.sh" "$@"
