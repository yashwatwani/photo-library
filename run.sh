#!/bin/zsh
# Start the photo library app on http://localhost:4810 (also on your Wi-Fi with the printed ?t= token link).
# Settings (PHOTOLIB, WA_DB, ...) can go in local.env next to this file.
cd "$(dirname "$0")"
[[ -f local.env ]] && { set -a; source ./local.env; set +a }
exec .venv/bin/uvicorn server:app --host ${PHOTOLIB_HOST:-0.0.0.0} --port ${PORT:-4810}
