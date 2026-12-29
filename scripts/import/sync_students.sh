#!/usr/bin/env bash
# Copyright (c) 2026 Filip Marić. See LICENCE.
# Download and import the student directory from Hypatia.
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${DATA_DIR:-/var/www/data}"
ENV_FILE="${HYPATIA_ENV_FILE:-$APP_DIR/deploy/hypatia.env}"
source "$ENV_FILE"

: "${STUDENTS_API_KEY:?Set STUDENTS_API_KEY in $ENV_FILE}"
: "${DATABASE_PATH:?Set DATABASE_PATH in $ENV_FILE}"

tmp_file="$(mktemp "$DATA_DIR/.students-import.XXXXXX.csv")"
cleanup() { rm -f "$tmp_file"; }
trap cleanup EXIT

wget --no-verbose \
    --header="ApiKey: $STUDENTS_API_KEY" \
    -O "$tmp_file" \
    'https://hypatia.matf.bg.ac.rs:10001/StudInfo/scripts/adminStudenti/izvozCSV?skipOutputProcessing'
test -s "$tmp_file"

backup_dir="$(dirname "$DATABASE_PATH")/backups"
mkdir -p "$backup_dir"
backup_file="$backup_dir/app-before-students-$(date +%Y%m%d-%H%M%S).db"
sqlite3 "$DATABASE_PATH" ".backup '$backup_file'"

"$APP_DIR/.venv/bin/python" "$APP_DIR/scripts/import/import_students.py" \
    "$DATABASE_PATH" --csv-file "$tmp_file"
mv "$tmp_file" "$DATA_DIR/students.csv"

printf 'Database backup: %s\n' "$backup_file"
