"""De dónde salen las ventas de la caja.

Tres fuentes, elegidas en la configuración:

- ``archivo``: lee un CSV/TXT que ya exporta el programa de caja de la tienda (o que
  escribe la máquina fiscal). Es el modo que funciona con cualquier marca sin tocar
  la impresora.
- ``puente``: importa un módulo ``puente_<marca>.py`` escrito con el manual del
  fabricante. Ese módulo devuelve las ventas; el agente no cambia de marca en marca.
- ``simulado``: inventa ventas para probar el sistema sin plata de por medio.

Formato del archivo (una línea por renglón vendido, ``;`` como separador):

    fecha;factura;control;sku;cantidad;precio_usd;metodo;banco;referencia

Las líneas con la misma factura se agrupan en una sola venta. El archivo se puede
seguir agregando al final: el agente recuerda en qué byte quedó.
"""

from __future__ import annotations

import csv
import io
import os
import random
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

METODOS = ["EFECTIVO", "PAGO_MOVIL", "PUNTO", "TRANSFERENCIA", "BIOPAGO", "ZELLE", "USDT"]
BANCOS = ["0102", "0134", "0105", "0108", "0114", "0172"]


def _venta_de_lineas(lineas: List[Dict[str, str]]) -> Dict[str, Any]:
    primera = lineas[0]
    items = [
        {
            "sku": (l.get("sku") or "").strip().upper(),
            "cantidad": int(float(l.get("cantidad") or 0)),
            "precio_usd": float(l.get("precio_usd") or 0),
        }
        for l in lineas
        if (l.get("sku") or "").strip()
    ]
    total = round(sum(i["precio_usd"] * i["cantidad"] for i in items), 2)
    factura = (primera.get("factura") or "").strip()
    return {
        "venta_id": f"F{factura}" if factura else f"L{uuid.uuid4().hex[:10].upper()}",
        "fecha": (primera.get("fecha") or "").strip() or datetime.utcnow().isoformat(),
        "items": items,
        "total_usd": total,
        "metodo_pago": (primera.get("metodo") or "EFECTIVO").strip().upper(),
        "banco_codigo": (primera.get("banco") or "").strip(),
        "referencia": (primera.get("referencia") or "").strip(),
        "numero_factura": factura,
        "numero_control": (primera.get("control") or "").strip(),
        "anulada": (primera.get("anulada") or "").strip().upper() in ("1", "SI", "SÍ", "TRUE"),
    }


class FuenteArchivo:
    """Lee el archivo de ventas sin volver a leer lo ya leído."""

    def __init__(self, ruta: str, estado: Dict[str, Any]):
        self.ruta = ruta
        self.estado = estado

    def _con_cabecera(self, trozo: str) -> str:
        """Al leer solo lo nuevo hay que devolverle la cabecera al CSV o se pierden las columnas."""
        cabecera = self.estado.get("cabecera")
        if cabecera is None:
            with open(self.ruta, "rb") as manejador:
                cabecera = manejador.readline().decode("utf-8", errors="replace").strip()
            self.estado["cabecera"] = cabecera
        if trozo.lstrip().lower().startswith("fecha"):
            return trozo
        return f"{cabecera}\n{trozo}"

    def nuevas_ventas(self) -> List[Dict[str, Any]]:
        if not self.ruta or not os.path.exists(self.ruta):
            return []
        tamano = os.path.getsize(self.ruta)
        desde = int(self.estado.get("archivo_pos", 0) or 0)
        if tamano < desde:  # el archivo se recreó: se empieza de nuevo
            desde = 0
        if tamano == desde:
            return []
        with open(self.ruta, "rb") as manejador:
            manejador.seek(desde)
            crudo = manejador.read()
        corte = crudo.rfind(b"\n") + 1
        if corte <= 0:
            return []  # línea a medio escribir: se espera al próximo ciclo
        completo = crudo[:corte].decode("utf-8", errors="replace")
        self.estado["archivo_pos"] = desde + corte
        lector = csv.DictReader(io.StringIO(self._con_cabecera(completo)), delimiter=";")
        grupos: Dict[str, List[Dict[str, str]]] = {}
        for fila in lector:
            clave = (fila.get("factura") or "").strip() or f"SUELTA-{len(grupos)}"
            grupos.setdefault(clave, []).append(fila)
        return [_venta_de_lineas(lineas) for lineas in grupos.values() if lineas]


class FuentePuente:
    """Carga un módulo puente escrito para una marca concreta."""

    def __init__(self, ruta_puente: str, estado: Dict[str, Any]):
        self.ruta_puente = ruta_puente
        self.estado = estado
        self.modulo = None
        self.error = ""
        self._cargar()

    def _cargar(self) -> None:
        if not self.ruta_puente or not os.path.exists(self.ruta_puente):
            self.error = f"No existe el puente {self.ruta_puente!r}."
            return
        import importlib.util

        especificacion = importlib.util.spec_from_file_location("puente_fiscal", self.ruta_puente)
        if especificacion is None or especificacion.loader is None:
            self.error = "El puente no se pudo cargar."
            return
        modulo = importlib.util.module_from_spec(especificacion)
        especificacion.loader.exec_module(modulo)
        if not hasattr(modulo, "leer_ventas"):
            self.error = "El puente no define leer_ventas(desde)."
            return
        self.modulo = modulo

    def nuevas_ventas(self) -> List[Dict[str, Any]]:
        if self.modulo is None:
            return []
        desde = self.estado.get("puente_desde", "")
        ventas = self.modulo.leer_ventas(desde) or []
        if ventas:
            self.estado["puente_desde"] = ventas[-1].get("fecha") or datetime.utcnow().isoformat()
        return ventas


class FuenteSimulada:
    """Ventas inventadas: para demo, pruebas y entrenamiento de cajeros."""

    def __init__(self, cada_seg: int = 60, catalogo: List[Dict[str, Any]] | None = None,
                 estado: Dict[str, Any] | None = None):
        self.cada_seg = max(5, int(cada_seg or 60))
        self.catalogo = catalogo or []
        self.estado = estado if estado is not None else {}
        self.estado.setdefault("simulado_ultimo", 0)
        self.estado.setdefault("simulado_factura", 1000)

    def nuevas_ventas(self) -> List[Dict[str, Any]]:
        if not self.catalogo:
            return []
        ahora = time.time()
        if ahora - float(self.estado["simulado_ultimo"]) < self.cada_seg:
            return []
        self.estado["simulado_ultimo"] = ahora
        self.estado["simulado_factura"] += 1
        elegidos = random.sample(self.catalogo, k=min(len(self.catalogo), random.choice([1, 1, 2])))
        items = []
        for producto in elegidos:
            cantidad = random.choice([1, 1, 2, 3])
            precio = producto["precio_unidad"] if cantidad < producto["unidades_bulto"] else producto["precio_bulto"]
            items.append({"sku": producto["sku"], "cantidad": cantidad, "precio_usd": precio})
        factura = f"{self.estado['simulado_factura']:08d}"
        return [{
            "venta_id": f"F{factura}",
            "fecha": datetime.utcnow().isoformat(),
            "items": items,
            "total_usd": round(sum(i["precio_usd"] * i["cantidad"] for i in items), 2),
            "metodo_pago": random.choice(METODOS),
            "banco_codigo": random.choice(BANCOS),
            "referencia": str(random.randint(100000, 999999)),
            "numero_factura": factura,
            "numero_control": f"00-{self.estado['simulado_factura']:06d}",
            "anulada": False,
        }]


def construir_fuente(config: Dict[str, Any], estado: Dict[str, Any],
                     catalogo: List[Dict[str, Any]] | None = None,
                     base: "os.PathLike[str] | str | None" = None):
    """Devuelve la fuente configurada. Las rutas relativas se resuelven junto al config."""
    impresora = config.get("impresora") or {}
    modo = (impresora.get("modo") or "archivo").strip().lower()

    def resolver(valor: str) -> str:
        if not valor:
            return ""
        ruta = os.path.expanduser(valor)
        if not os.path.isabs(ruta) and base:
            ruta = os.path.join(str(base), ruta)
        return ruta

    if modo == "simulado":
        return FuenteSimulada(impresora.get("cada_seg", 60), catalogo, estado)
    if modo == "puente":
        return FuentePuente(resolver(impresora.get("puente", "")), estado)
    return FuenteArchivo(resolver(impresora.get("archivo", "")), estado)


def venta_manual(sku: str, cantidad: int, precio_usd: float, metodo: str,
                 banco: str = "", referencia: str = "", factura: str = "",
                 control: str = "", cajero: str = "") -> Dict[str, Any]:
    """Venta digitada a mano desde la pantalla del agente."""
    factura = factura or f"M{int(time.time())}"
    return {
        "venta_id": f"F{factura}",
        "fecha": (datetime.utcnow() - timedelta(seconds=0)).isoformat(),
        "items": [{"sku": sku.upper(), "cantidad": int(cantidad), "precio_usd": float(precio_usd)}],
        "total_usd": round(float(precio_usd) * int(cantidad), 2),
        "metodo_pago": metodo.upper(),
        "banco_codigo": banco,
        "referencia": referencia,
        "numero_factura": factura,
        "numero_control": control,
        "anulada": False,
        "cajero_cedula": cajero,
    }
