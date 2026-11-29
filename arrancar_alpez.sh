#!/usr/bin/env bash
# Arranca el gateway con el secreto de los links fijo. Sin esto el secreto vive
# solo en memoria y cada reinicio invalida los links que ya se repartieron.
cd "$(dirname "$0")" || exit 1
# Si el contenedor se recreó, el entorno puede venir sin las dependencias: se
# reinstalan solas para que el arranque no dependa de un paso manual.
if ! python -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  echo "[alpez] faltan dependencias, instalando requirements.txt…"
  python -m pip install -q -r requirements.txt || exit 1
fi

# Estado en disco: sin esto el personal, la auditoría y el ledger viven solo en
# memoria y se pierden al reiniciar el servicio.
if [ -z "${ALPEZ_DATABASE_URL:-}" ]; then
  ALPEZ_DATABASE_URL="sqlite:///$(pwd)/alpez_estado.db"
  export ALPEZ_DATABASE_URL
fi

# Clave de gerencia: sin ella nadie da de alta ni cambia cargos del personal.
if [ -f alpez_clave_gerencia.txt ]; then
  ALPEZ_CLAVE_GERENCIA="$(tr -d '\n' < alpez_clave_gerencia.txt)"
  export ALPEZ_CLAVE_GERENCIA
fi
if [ -f alpez_secreto_local.txt ]; then
  ALPEZ_APPS_SECRETO="$(tr -d '\n' < alpez_secreto_local.txt)"
  export ALPEZ_APPS_SECRETO
fi
exec python -m uvicorn alpez_app_system_v4_connector_api_gateway:app \
  --host "${HOST:-0.0.0.0}" --port "${PORT:-12000}"
