#!/usr/bin/env bash
# Arranca el gateway con el secreto de los links fijo. Sin esto el secreto vive
# solo en memoria y cada reinicio invalida los links que ya se repartieron.
cd "$(dirname "$0")" || exit 1
if [ -f alpez_secreto_local.txt ]; then
  ALPEZ_APPS_SECRETO="$(tr -d '\n' < alpez_secreto_local.txt)"
  export ALPEZ_APPS_SECRETO
fi
exec python -m uvicorn alpez_app_system_v4_connector_api_gateway:app \
  --host "${HOST:-0.0.0.0}" --port "${PORT:-12000}"
