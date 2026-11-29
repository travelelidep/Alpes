"""Puente de ejemplo entre una marca fiscal y Alpez Caja.

Cada marca tiene su manual de integración y su librería (DLL en Windows, comandos
por serial, o un servicio local). Este archivo es el único que cambia de marca en
marca: el agente solo espera una función ``leer_ventas(desde)`` que devuelva ventas
con el mismo formato que el agente ya entiende.

Lo que hay que hacer para una marca nueva:

1. Copiar este archivo como ``puente_<marca>.py``.
2. En ``leer_ventas``, preguntarle a la máquina o a su software las facturas emitidas
   después de ``desde`` (por número de factura o por fecha y hora).
3. Devolver una lista de diccionarios con estas llaves:

       venta_id, fecha, items[{sku, cantidad, precio_usd}], total_usd,
       metodo_pago, banco_codigo, referencia, numero_factura, numero_control

El ejemplo de abajo lee un archivo que la propia máquina o su programa de caja deja
en disco; sirve tal cual para demostrar el flujo y como plantilla para lo demás.
"""

from __future__ import annotations

import csv
import os
from datetime import datetime
from typing import Any, Dict, List

RUTA_EXPORTE = os.environ.get("ALPEZ_PUENTE_ARCHIVO", "exporte_fiscal.csv")


def leer_ventas(desde: str = "") -> List[Dict[str, Any]]:
    if not os.path.exists(RUTA_EXPORTE):
        return []
    ventas: List[Dict[str, Any]] = []
    with open(RUTA_EXPORTE, encoding="utf-8", errors="replace", newline="") as manejador:
        for fila in csv.DictReader(manejador, delimiter=";"):
            factura = (fila.get("factura") or "").strip()
            if not factura:
                continue
            if desde and (fila.get("fecha") or "") <= desde:
                continue
            cantidad = int(float(fila.get("cantidad") or 1))
            precio = float(fila.get("precio_usd") or 0)
            ventas.append({
                "venta_id": f"F{factura}",
                "fecha": fila.get("fecha") or datetime.utcnow().isoformat(),
                "items": [{"sku": (fila.get("sku") or "").upper(), "cantidad": cantidad, "precio_usd": precio}],
                "total_usd": round(precio * cantidad, 2),
                "metodo_pago": (fila.get("metodo") or "EFECTIVO").upper(),
                "banco_codigo": fila.get("banco") or "",
                "referencia": fila.get("referencia") or "",
                "numero_factura": factura,
                "numero_control": fila.get("control") or "",
                "anulada": False,
            })
    return ventas
