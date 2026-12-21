#!/bin/sh
# n8n entrypoint: install the TripDesk workflow bundle when it changed, then start n8n.
set -eu
TD="${TD_ROOT:-/td}"
export TD_WORKFLOWS_DIR="$TD/workflows" TD_CREDENTIALS_FILE="$TD/credentials.json" TD_TMP=/tmp/td

# accept a single DATABASE_URL (same value as the CRM) and split it for n8n
if [ -n "${DATABASE_URL:-}" ]; then
  eval "$(node -e '
    const u = new URL(process.env.DATABASE_URL);
    const q = (s) => "\x27" + String(s).replace(/\x27/g, "\x27\\\x27\x27") + "\x27";
    console.log("export DB_TYPE=postgresdb");
    console.log("export DB_POSTGRESDB_HOST=" + q(u.hostname));
    console.log("export DB_POSTGRESDB_PORT=" + q(u.port || 5432));
    console.log("export DB_POSTGRESDB_DATABASE=" + q(decodeURIComponent(u.pathname.slice(1))));
    console.log("export DB_POSTGRESDB_USER=" + q(decodeURIComponent(u.username)));
    console.log("export DB_POSTGRESDB_PASSWORD=" + q(decodeURIComponent(u.password)));
  ')"
  export DB_POSTGRESDB_SCHEMA="${DB_POSTGRESDB_SCHEMA:-n8n}"
fi

: "${AUTOMATION_KEY:?AUTOMATION_KEY must be set}"
: "${CRM_URL:?CRM_URL must be set}"

eval "$(node "$TD/bootstrap.js" plan)"

if [ "$TD_IMPORT_CREDENTIALS" = "1" ]; then
  echo "[bootstrap] importing credentials"
  n8n import:credentials --input="$TD_TMP/credentials.json"
fi

if [ "$TD_IMPORT_WORKFLOWS" = "1" ]; then
  echo "[bootstrap] installing workflow bundle ${TD_BUNDLE%"${TD_BUNDLE#????????????}"}"
  n8n import:workflow --separate --input="$TD_WORKFLOWS_DIR"
  n8n update:workflow --all --active=true
  # triggers that can't run without a human step stay off
  n8n update:workflow --id=td99ErrorHandler --active=false
  n8n update:workflow --id=td90SendMessage0 --active=false
  if [ "${INBOUND_GMAIL:-false}" != "true" ]; then
    n8n update:workflow --id=td06GmailTrigger --active=false
  fi
  node "$TD/bootstrap.js" mark
else
  echo "[bootstrap] workflow bundle unchanged; skipping import"
fi
rm -rf "$TD_TMP"

node "$TD/bootstrap.js" owner &
exec n8n start
