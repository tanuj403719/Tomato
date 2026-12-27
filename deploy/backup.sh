#!/bin/sh
# Saves the database into a file, and deletes backups that are older than two weeks.
#
#   sh deploy/backup.sh
#
# It can run while the system works: PostgreSQL saves the state of one single moment. How to
# start it every night, and how to restore a backup, is explained in deploy/README.md.
#
# BACKUP_FOLDER chooses another folder. COMPOSE chooses another system, for a trial.

# Stop at the first problem, also if a variable has no value.
set -eu
cd "$(dirname "$0")/.."
# The files contain the names and addresses of customers, so only their owner may read them.
umask 077

folder=${BACKUP_FOLDER:-backups}
compose=${COMPOSE:-docker compose --env-file .env.production -f compose.production.yaml}
file=$folder/tomato_$(date -u +%Y-%m-%d_%H-%M-%S).dump
mkdir -p "$folder"

# A backup that was interrupted must never look like a complete one. So the file gets its real
# name only after PostgreSQL has read the complete list of its contents again.
trap 'rm -f "$file.unfinished"' EXIT
$compose exec -T postgres pg_dump -U tomato -d tomato_live --format=custom > "$file.unfinished"
$compose exec -T postgres pg_restore --list < "$file.unfinished" > /dev/null
mv "$file.unfinished" "$file"
echo "Saved $file ($(du -h "$file" | cut -f1))"

# Only files with our own name are deleted, and only after today's backup has worked.
find "$folder" -name 'tomato_*.dump' -mtime +14 -print -delete
