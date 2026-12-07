#!/usr/bin/env bash
# Export the Compose PostgreSQL database to a private GCS bucket.
set -euo pipefail
umask 077

die() { printf 'backup_db: %s\n' "$1" >&2; exit 1; }

GCS_BACKUP_URI=${GCS_BACKUP_URI:-}
# Use a literal bucket and optional prefix, not a wildcard or shell pattern.
[[ "$GCS_BACKUP_URI" =~ ^gs://[a-z0-9][a-z0-9._-]*[a-z0-9](/[a-zA-Z0-9._/-]*)?$ ]] ||
  die 'Set GCS_BACKUP_URI=gs://your-private-bucket/daily and run deploy/backup_db.sh.'

PROJECT_DIR=${PROJECT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}
cd -- "$PROJECT_DIR" || die 'Unable to enter PROJECT_DIR.'
COMPOSE_FILE=${COMPOSE_FILE:-$PWD/docker-compose.prod.yml}
ENV_FILE=${ENV_FILE:-$PWD/.env.cloud}
[[ -f "$COMPOSE_FILE" && -r "$COMPOSE_FILE" ]] || die 'COMPOSE_FILE is missing or not readable.'
[[ -f "$ENV_FILE" && -r "$ENV_FILE" ]] || die 'ENV_FILE is missing or not readable.'
for tool in docker gcloud gzip; do
  command -v "$tool" >/dev/null 2>&1 || die "Required command not found: $tool"
done

# Read only the two nonsecret identifiers. Use plain values or literal quoted
# identifiers in the env file; use explicit overrides for other Compose syntax.
read_identifier() {
  local key=$1 line value=''
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^[[:space:]]*$key[[:space:]]*=[[:space:]]*(.*)$ ]]; then
      value=${BASH_REMATCH[1]}
      case "$value" in
        \"*) value=${value#\"}; value=${value%%\"*} ;;
        \'*) value=${value#\'}; value=${value%%\'*} ;;
        *) value=${value%%[[:space:]]*} ;;
      esac
    fi
  done < "$ENV_FILE"
  printf '%s' "$value"
}

DB_USER=${POSTGRES_USER:-$(read_identifier POSTGRES_USER)}
DB_NAME=${POSTGRES_DB:-$(read_identifier POSTGRES_DB)}
DB_USER=${DB_USER:-dca_user}
DB_NAME=${DB_NAME:-dca_journal}
# Disallow expansion/globs and positional option-like names. The template
# expects ordinary PostgreSQL identifiers (not a connection string).
[[ "$DB_USER" =~ ^[a-zA-Z_][a-zA-Z0-9_.-]*$ && "$DB_NAME" =~ ^[a-zA-Z_][a-zA-Z0-9_.-]*$ ]] ||
  die 'Set POSTGRES_USER and POSTGRES_DB to literal PostgreSQL identifiers.'

TS=$(date -u +%Y%m%d_%H%M%S)
BACKUP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/dca_journal_${TS}_XXXXXX")
BACKUP_FILE="$BACKUP_DIR/${BACKUP_DIR##*/}.sql.gz"
trap 'rm -f -- "$BACKUP_FILE"; rmdir -- "$BACKUP_DIR"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Honor the same Compose project selection as the deployment. Do not expose
# connection details, SQL, or upstream error output in unattended cron logs.
if ! docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T postgres \
  pg_dump -w -U "$DB_USER" -d "$DB_NAME" --no-owner --no-acl 2>/dev/null |
  gzip -9 > "$BACKUP_FILE"; then
  die 'Database dump failed. Check the Compose project, database container, and user access.'
fi
[[ -s "$BACKUP_FILE" ]] && gzip -t "$BACKUP_FILE" || die 'Invalid or empty compressed dump.'
# Disable parallel composite uploads so larger dumps do not create temporary
# component objects that require object-delete permissions to clean up.
if ! CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=false \
  gcloud --quiet storage cp --if-generation-match=0 "$BACKUP_FILE" \
  "${GCS_BACKUP_URI%/}/${BACKUP_FILE##*/}" >/dev/null 2>&1; then
  die 'Upload failed. Check the bucket URI, service account, and VM access scope.'
fi
printf 'Database backup uploaded (UTC %s).\n' "$TS"
