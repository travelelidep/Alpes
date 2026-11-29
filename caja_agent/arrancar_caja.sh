#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"
if [ ! -f alpez_caja.config.json ]; then
  echo "Falta alpez_caja.config.json: copia alpez_caja_config.ejemplo.json con ese nombre."
  exit 1
fi
exec python3 alpez_caja_agente.py --config alpez_caja.config.json "$@"
