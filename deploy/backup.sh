#!/usr/bin/env bash
# Nightly backup: the database, and the encrypted session files that belong to it. Cron on the VM:  0 3 * * * /opt/unpack/backup.sh >> /opt/unpack/backups/backup.log 2>&1
# Set BACKUP_BUCKET (e.g. gs://my-unpack-backups) to also copy the dump off the VM.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p backups
file="backups/unpack-$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
docker compose -f docker-compose.prod.yml exec -T postgres pg_dump -U unpack -d unpack | gzip > "$file"
files="${file%.sql.gz}.files.tgz"
tar czf "$files" data  # after the dump, so every session in the dump has its file
find backups -name 'unpack-*' -mtime +7 -delete
if [ -n "${BACKUP_BUCKET:-}" ]; then gcloud storage cp "$file" "$files" "$BACKUP_BUCKET/"; fi
echo "wrote $file and $files"
