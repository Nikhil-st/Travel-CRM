#!/bin/sh
# n8n entrypoint: install the TripDesk workflow bundle when it changed, then start n8n.
set -eu
TD="${TD_ROOT:-/td}"
export TD_WORKFLOWS_DIR="$TD/workflows" TD_CREDENTIALS_FILE="$TD/credentials.json" TD_TMP=/tmp/td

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
