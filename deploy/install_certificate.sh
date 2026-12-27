#!/bin/sh
# Gives Nginx a new certificate, without interrupting anybody.
#
# Certbot runs this file after every successful renewal and says in RENEWED_LINEAGE where the
# new files are. See "HTTPS" in deploy/README.md.
#
# COMPOSE and CERTIFICATE_FOLDER choose another system, for a trial.

set -eu
cd "$(dirname "$0")/.."
: "${RENEWED_LINEAGE:?This is the folder with fullchain.pem and privkey.pem}"

compose=${COMPOSE:-docker compose --env-file .env.production -f compose.production.yaml}
folder=${CERTIFICATE_FOLDER:-deploy/certificates}

# Only the administrator may read the private key.
umask 077
# Certbot's files are only links. -L copies what they lead to.
cp -L "$RENEWED_LINEAGE/fullchain.pem" "$folder/fullchain.pem"
cp -L "$RENEWED_LINEAGE/privkey.pem" "$folder/privkey.pem"

# First a check: with a broken certificate, Nginx keeps working with the old one.
$compose exec -T web nginx -t
$compose exec -T web nginx -s reload
echo "Nginx uses the new certificate"
