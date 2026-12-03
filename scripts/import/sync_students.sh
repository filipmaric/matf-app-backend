#!/usr/bin/env bash
# Download and import the student directory from Hypatia.
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${DATA_DIR:-/var/www/data}"
ENV_FILE="${HYPATIA_ENV_FILE:-$APP_DIR/deploy/hypatia.env}"
source "$ENV_FILE"

: "${STUDENTS_API_KEY:?Set STUDENTS_API_KEY in $ENV_FILE}"
: "${DATABASE_PATH:?Set DATABASE_PATH in $ENV_FILE}"

year="${1:?Usage: $0 ACADEMIC_YEAR_START}"
if [[ ! "$year" =~ ^[0-9]{4}$ ]]; then
    echo "Academic year must be a four-digit start year: $year" >&2
    exit 2
fi

year_dir="$DATA_DIR/$year-$(printf '%02d' $(( (10#$year + 1) % 100 )))"
mkdir -p "$year_dir"
tmp_file="$(mktemp "$year_dir/.students-import.XXXXXX.csv")"
cleanup() { rm -f "$tmp_file"; }
trap cleanup EXIT

wget --no-verbose \
    --header="ApiKey: $STUDENTS_API_KEY" \
    -O "$tmp_file" \
    'https://hypatia.matf.bg.ac.rs:10001/StudInfo/scripts/adminStudenti/izvozCSV?skipOutputProcessing'
test -s "$tmp_file"

backup_dir="$(dirname "$DATABASE_PATH")/backups"
mkdir -p "$backup_dir"
backup_file="$backup_dir/app-before-students-${year}-$(date +%Y%m%d-%H%M%S).db"
sqlite3 "$DATABASE_PATH" ".backup '$backup_file'"

"$APP_DIR/.venv/bin/python" "$APP_DIR/scripts/import/import_students.py" \
    "$DATABASE_PATH" --csv-file "$tmp_file"
mv "$tmp_file" "$year_dir/students.csv"

printf 'Database backup: %s\n' "$backup_file"
