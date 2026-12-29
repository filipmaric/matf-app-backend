#!/usr/bin/env bash
# Copyright (c) 2026 Filip Marić. See LICENCE.
# Download and synchronize Hypatia student enrollments for one academic year.
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${DATA_DIR:-/var/www/data}"
ENV_FILE="${HYPATIA_ENV_FILE:-$APP_DIR/deploy/hypatia.env}"
source "$ENV_FILE"

: "${ENROLLMENTS_API_KEY:?Set ENROLLMENTS_API_KEY in $ENV_FILE}"
: "${DATABASE_PATH:?Set DATABASE_PATH in $ENV_FILE}"

year="${1:?Usage: $0 ACADEMIC_YEAR_START}"
if [[ ! "$year" =~ ^[0-9]{4}$ ]]; then
    echo "Academic year must be a four-digit start year: $year" >&2
    exit 2
fi

year_dir="$DATA_DIR/$year-$(printf '%02d' $(( (10#$year + 1) % 100 )))"
mkdir -p "$year_dir"
tmp_dir="$(mktemp -d "$year_dir/.enrollments-import.XXXXXX")"
cleanup() { rm -rf "$tmp_dir"; }
trap cleanup EXIT

for semester in 1 2; do
    wget --no-verbose \
        --header="ApiKey: $ENROLLMENTS_API_KEY" \
        -O "$tmp_dir/studentEnrollment_${year}_${semester}.csv" \
        "https://hypatia.matf.bg.ac.rs:10001/StudInfo/scripts/adminStudenti/izvozCSVStudentEnrollment?godina=${year}&semestar=${semester}&skipOutputProcessing"
    test -s "$tmp_dir/studentEnrollment_${year}_${semester}.csv"
done

backup_dir="$(dirname "$DATABASE_PATH")/backups"
mkdir -p "$backup_dir"
backup_file="$backup_dir/app-before-enrollments-${year}-$(date +%Y%m%d-%H%M%S).db"
sqlite3 "$DATABASE_PATH" ".backup '$backup_file'"

for semester in 1 2; do
    "$APP_DIR/.venv/bin/python" "$APP_DIR/scripts/import/import_student_enrollments.py" \
        "$DATABASE_PATH" \
        "$tmp_dir/studentEnrollment_${year}_${semester}.csv" \
        --academic-year "$year" \
        --semester "$semester" \
        --sync-existing-subjects
    mv "$tmp_dir/studentEnrollment_${year}_${semester}.csv" \
        "$year_dir/studentEnrollment_${year}_${semester}.csv"
done

printf 'Database backup: %s\n' "$backup_file"
