"""Alpez Caja: agente que conecta una caja registradora con la app principal.

Corre en la PC de la caja, sin internet obligatorio: cobra, guarda cada venta en
SQLite y la sube cuando hay señal. La app principal manda en precios y stock; la
caja manda en lo que ya cobró y en su bitácora local.

Uso:
    python alpez_caja_agente.py --config alpez_caja.config.json
    python alpez_caja_agente.py --config ... --una-vez      # un ciclo, para pruebas
    python alpez_caja_agente.py --config ... --sin-ui       # solo sincronización
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import json
import platform
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from alpez_caja_fuentes import construir_fuente, venta_manual

VERSION = "1.0.0"
SEG_LATIDO = 30
SEG_LECTURA = 5
SEG_SINCRONIA = 10
TIMEOUT_HTTP = 15


class Almacen:
    """SQLite en la propia PC: la venta no se pierde aunque se corte la luz."""

    def __init__(self, ruta: Path):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        self.ruta = ruta
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(ruta), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS ventas (
                venta_id TEXT PRIMARY KEY,
                cuerpo TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'PENDIENTE',
                intentos INTEGER NOT NULL DEFAULT 0,
                creado TEXT NOT NULL,
                enviado TEXT
            );
            CREATE TABLE IF NOT EXISTS eventos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tipo TEXT NOT NULL,
                detalle TEXT NOT NULL,
                cuando TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'PENDIENTE'
            );
            CREATE TABLE IF NOT EXISTS precios (
                sku TEXT PRIMARY KEY,
                nombre TEXT,
                unidades_bulto INTEGER,
                precio_bulto REAL,
                precio_unidad REAL,
                actualizado TEXT
            );
            CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT);
            """
        )
        self._db.commit()

    def meta(self, clave: str, valor: Optional[str] = None) -> Any:
        with self._lock:
            if valor is None:
                fila = self._db.execute("SELECT valor FROM meta WHERE clave=?", (clave,)).fetchone()
                return fila["valor"] if fila else None
            self._db.execute(
                "INSERT INTO meta(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=?",
                (clave, valor, valor),
            )
            self._db.commit()
            return valor

    def estado_meta(self) -> Dict[str, Any]:
        guardado = self.meta("fuente_estado") or "{}"
        try:
            return json.loads(guardado)
        except ValueError:
            return {}

    def guardar_estado_meta(self, estado: Dict[str, Any]) -> None:
        self.meta("fuente_estado", json.dumps(estado))

    def encolar_venta(self, venta: Dict[str, Any]) -> bool:
        with self._lock:
            if self._db.execute("SELECT 1 FROM ventas WHERE venta_id=?", (venta["venta_id"],)).fetchone():
                return False
            self._db.execute(
                "INSERT INTO ventas(venta_id,cuerpo,estado,creado) VALUES(?,?,'PENDIENTE',?)",
                (venta["venta_id"], json.dumps(venta, ensure_ascii=False), datetime.utcnow().isoformat()),
            )
            self._db.commit()
            return True

    def pendientes(self, limite: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            filas = self._db.execute(
                "SELECT venta_id, cuerpo, intentos FROM ventas WHERE estado='PENDIENTE'"
                " ORDER BY creado LIMIT ?",
                (limite,),
            ).fetchall()
        return [{"venta_id": f["venta_id"], **json.loads(f["cuerpo"]), "_intentos": f["intentos"]}
                for f in filas]

    def marcar(self, venta_id: str, estado: str) -> None:
        with self._lock:
            self._db.execute("UPDATE ventas SET estado=?, enviado=? WHERE venta_id=?",
                             (estado, datetime.utcnow().isoformat(), venta_id))
            self._db.commit()

    def fallo(self, venta_id: str) -> None:
        with self._lock:
            self._db.execute("UPDATE ventas SET intentos=intentos+1 WHERE venta_id=?", (venta_id,))
            self._db.commit()

    def contar(self, estado: Optional[str] = None) -> int:
        with self._lock:
            if estado:
                fila = self._db.execute("SELECT COUNT(*) c FROM ventas WHERE estado=?", (estado,)).fetchone()
            else:
                fila = self._db.execute("SELECT COUNT(*) c FROM ventas").fetchone()
            return int(fila["c"])

    def ultimas(self, limite: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            filas = self._db.execute(
                "SELECT venta_id, cuerpo, estado, enviado FROM ventas ORDER BY creado DESC LIMIT ?",
                (limite,),
            ).fetchall()
        salida = []
        for fila in filas:
            cuerpo = json.loads(fila["cuerpo"])
            cuerpo.update({"estado": fila["estado"], "enviado": fila["enviado"] or ""})
            salida.append(cuerpo)
        return salida

    def total_dia(self) -> Dict[str, Any]:
        hoy = datetime.utcnow().date().isoformat()
        with self._lock:
            filas = self._db.execute("SELECT cuerpo FROM ventas WHERE creado LIKE ?", (f"{hoy}%",)).fetchall()
        total = 0.0
        for fila in filas:
            total += float(json.loads(fila["cuerpo"]).get("total_usd") or 0)
        return {"fecha": hoy, "ventas": len(filas), "total_usd": round(total, 2)}

    def guardar_evento(self, tipo: str, detalle: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO eventos(tipo,detalle,cuando) VALUES(?,?,?)",
                             (tipo, detalle[:300], datetime.utcnow().isoformat()))
            self._db.commit()

    def eventos_pendientes(self, limite: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            filas = self._db.execute(
                "SELECT id, tipo, detalle, cuando FROM eventos WHERE estado='PENDIENTE' ORDER BY id LIMIT ?",
                (limite,),
            ).fetchall()
        return [dict(f) for f in filas]

    def marcar_eventos(self, ids: List[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._db.executemany("UPDATE eventos SET estado='ENVIADO' WHERE id=?", [(i,) for i in ids])
            self._db.commit()

    def guardar_precios(self, precios: List[Dict[str, Any]], firma: str) -> None:
        with self._lock:
            ahora = datetime.utcnow().isoformat()
            self._db.execute("DELETE FROM precios")
            self._db.executemany(
                "INSERT INTO precios(sku,nombre,unidades_bulto,precio_bulto,precio_unidad,actualizado)"
                " VALUES(?,?,?,?,?,?)",
                [(p["sku"], p["nombre"], p["unidades_bulto"], p["precio_bulto"],
                  p["precio_unidad"], ahora) for p in precios],
            )
            self._db.executemany(
                "INSERT INTO meta(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=?",
                [("precios_firma", firma, firma), ("precios_vistos", ahora, ahora)],
            )
            self._db.commit()

    def precios(self) -> List[Dict[str, Any]]:
        with self._lock:
            filas = self._db.execute("SELECT * FROM precios ORDER BY sku").fetchall()
        return [dict(f) for f in filas]


class Servidor:
    """Cliente HTTP de la app principal, con el token de esta caja."""

    def __init__(self, config: Dict[str, Any]):
        self.base = (config.get("servidor") or "").rstrip("/")
        self.token = config.get("token") or ""
        self.secreto_precios = config.get("secreto_precios") or ""
        self.caja_id = config.get("caja_id") or ""
        self.ultimo_error = ""

    def _pedir(self, ruta: str, cuerpo: Optional[Dict[str, Any]] = None,
               metodo: str = "POST") -> Dict[str, Any]:
        if not self.base or not self.token:
            raise RuntimeError("Falta servidor o token en la configuración.")
        datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
        peticion = urllib.request.Request(f"{self.base}{ruta}", data=datos, method=metodo)
        peticion.add_header("Content-Type", "application/json")
        peticion.add_header("X-Alpez-Caja-Token", self.token)
        peticion.add_header("User-Agent", f"AlpezCaja/{VERSION}")
        with urllib.request.urlopen(peticion, timeout=TIMEOUT_HTTP) as respuesta:
            return json.loads(respuesta.read().decode("utf-8"))

    def latido(self, pendientes: int) -> Dict[str, Any]:
        respuesta = self._pedir("/api/v1/alpez/cajas/latido", {
            "version": VERSION,
            "equipo": f"{platform.node()} · {platform.system()} {platform.release()}",
            "pendientes": pendientes,
        })
        self.ultimo_error = ""
        return respuesta

    def precios_firmados(self) -> Dict[str, Any]:
        return self._pedir("/api/v1/alpez/cajas/precios", metodo="GET")

    def enviar_ventas(self, ventas: List[Dict[str, Any]]) -> Dict[str, Any]:
        limpias = [{k: v for k, v in venta.items() if not k.startswith("_")} for venta in ventas]
        return self._pedir("/api/v1/alpez/cajas/ventas", {"ventas": limpias})

    def enviar_eventos(self, eventos: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self._pedir("/api/v1/alpez/cajas/eventos", {"eventos": [
            {"tipo": e["tipo"], "detalle": e["detalle"], "cuando": e["cuando"]} for e in eventos
        ]})

    def verificar_firma(self, paquete: Dict[str, Any]) -> bool:
        """Si un precio cambió en el camino, la firma no cuadra y no se cachea nada."""
        if not self.secreto_precios:
            return False
        cuerpo = json.dumps(paquete["precios"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        esperada = hmac.new(self.secreto_precios.encode("utf-8"), cuerpo.encode("utf-8"),
                            hashlib.sha256).hexdigest()
        return hmac.compare_digest(esperada, str(paquete.get("firma") or ""))


class AgenteCaja:
    def __init__(self, config: Dict[str, Any], ruta_base: Path):
        self.config = config
        self.ruta_base = ruta_base
        self.datos = ruta_base / (config.get("directorio_datos") or "datos")
        self.almacen = Almacen(self.datos / "alpez_caja.db")
        self.servidor = Servidor(config)
        self.online = False
        self.ultimo_latido = 0.0
        self.ultima_lectura = 0.0
        self.ultima_sincronia = 0.0
        self.token_rechazado = False
        self.mensaje = "Arrancando…"
        self.fuente = construir_fuente(config, self.almacen.estado_meta(), base=ruta_base)

    def leer_fuente(self) -> int:
        if not getattr(self.fuente, "catalogo", True):
            # El modo simulado vende con los precios vigentes ya cacheados.
            self.fuente.catalogo = self.almacen.precios()
        try:
            nuevas = self.fuente.nuevas_ventas() or []
        except Exception as error:  # una fuente rota no puede tumbar la caja
            self.almacen.guardar_evento("ERROR_IMPRESORA", f"La fuente de ventas falló: {error}")
            self.mensaje = f"Fuente de ventas con error: {error}"
            return 0
        agregadas = sum(1 for venta in nuevas if self.almacen.encolar_venta(venta))
        if hasattr(self.fuente, "estado"):
            self.almacen.guardar_estado_meta(self.fuente.estado)
        return agregadas

    def latir(self) -> bool:
        try:
            respuesta = self.servidor.latido(self.almacen.contar("PENDIENTE"))
        except urllib.error.HTTPError as error:
            self.online = False
            if error.code in (401, 403):
                self.token_rechazado = True
                self.mensaje = "El servidor rechazó el token de esta caja. Pide uno nuevo a gerencia."
                self.almacen.guardar_evento("TOKEN_RECHAZADO", "Token de caja rechazado por el servidor.")
            else:
                self.mensaje = f"Servidor con error {error.code}."
            return False
        except Exception as error:
            self.online = False
            self.mensaje = f"Sin conexión: {error}"
            return False
        self.online = True
        self.token_rechazado = False
        self.ultimo_latido = time.time()
        if "precios" in respuesta:
            if self.servidor.verificar_firma(respuesta):
                self.almacen.guardar_precios(respuesta["precios"], respuesta.get("firma", ""))
                self.mensaje = "En línea. Precios firmados por gerencia."
            else:
                self.almacen.guardar_evento(
                    "PRECIOS_NO_CONFIABLES",
                    "La lista de precios no cuadra con la firma; se mantiene la última buena.",
                )
                self.mensaje = "Atención: la lista de precios llegó alterada. No se aplicó."
        return True

    def sincronizar(self) -> int:
        enviadas = 0
        pendientes = self.almacen.pendientes(100)
        if pendientes:
            try:
                respuesta = self.servidor.enviar_ventas(pendientes)
            except urllib.error.HTTPError as error:
                if error.code == 401:
                    self.token_rechazado = True
                    self.mensaje = "Token de caja rechazado: no se pueden subir ventas."
                else:
                    for venta in pendientes:
                        self.almacen.fallo(venta["venta_id"])
                    self.mensaje = f"El servidor no aceptó el lote ({error.code}); se reintenta."
                return 0
            except Exception:
                for venta in pendientes:
                    self.almacen.fallo(venta["venta_id"])
                return 0
            for resultado in respuesta.get("resultados", []):
                estado = resultado.get("status")
                if estado in ("YA_REGISTRADA", "RECORDED_IN_IMMUTABLE_LEDGER", "REGISTRADA", "ANULADA"):
                    self.almacen.marcar(resultado["venta_id"], "ENVIADA")
                    enviadas += 1
                elif estado == "FRAUD_BLOCKED":
                    self.almacen.marcar(resultado["venta_id"], "BLOQUEADA")
                else:
                    self.almacen.fallo(resultado["venta_id"])
            self.online = True
        eventos = self.almacen.eventos_pendientes()
        if eventos:
            try:
                self.servidor.enviar_eventos(eventos)
                self.almacen.marcar_eventos([e["id"] for e in eventos])
            except Exception:
                pass
        if enviadas:
            self.mensaje = f"En línea. {enviadas} venta(s) subida(s)."
        return enviadas

    def venta_manual(self, datos: Dict[str, Any]) -> Dict[str, Any]:
        venta = venta_manual(
            sku=datos.get("sku", ""),
            cantidad=int(datos.get("cantidad", 1) or 1),
            precio_usd=float(datos.get("precio_usd", 0) or 0),
            metodo=datos.get("metodo_pago", "EFECTIVO"),
            banco=datos.get("banco_codigo", ""),
            referencia=datos.get("referencia", ""),
            factura=datos.get("numero_factura", ""),
            control=datos.get("numero_control", ""),
            cajero=datos.get("cajero_cedula", ""),
        )
        if not venta["items"][0]["sku"] or venta["total_usd"] <= 0:
            return {"status": "ERROR", "detalle": "Falta el SKU o el precio."}
        self.almacen.encolar_venta(venta)
        return {"status": "EN_COLA", "venta": venta}

    def evento(self, tipo: str, detalle: str) -> None:
        self.almacen.guardar_evento(tipo, detalle)

    def ciclo(self, forzar: bool = False) -> None:
        ahora = time.time()
        if forzar or ahora - self.ultima_lectura >= SEG_LECTURA:
            self.ultima_lectura = ahora
            self.leer_fuente()
        if forzar or ahora - self.ultimo_latido >= SEG_LATIDO:
            self.latir()
        if not self.token_rechazado and (forzar or ahora - self.ultima_sincronia >= SEG_SINCRONIA):
            self.ultima_sincronia = ahora
            self.sincronizar()

    def bucle(self) -> None:
        while True:
            try:
                self.ciclo()
            except Exception as error:
                self.mensaje = f"Error inesperado: {error}"
            time.sleep(1)

    def resumen(self) -> Dict[str, Any]:
        return {
            "version": VERSION,
            "caja_id": self.servidor.caja_id,
            "online": self.online,
            "token_rechazado": self.token_rechazado,
            "mensaje": self.mensaje,
            "ultimo_latido": datetime.utcfromtimestamp(self.ultimo_latido).isoformat()
            if self.ultimo_latido else "",
            "pendientes": self.almacen.contar("PENDIENTE"),
            "enviadas": self.almacen.contar("ENVIADA"),
            "dia": self.almacen.total_dia(),
            "precios": self.almacen.precios(),
            "precios_actualizados": self.almacen.meta("precios_vistos") or "",
            "ultimas": self.almacen.ultimas(15),
            "impresora": (self.config.get("impresora") or {}).get("modo", "archivo"),
            "error_fuente": getattr(self.fuente, "error", ""),
        }


PAGINA = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>Alpez Caja {caja}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 body{{margin:0;font-family:system-ui,Segoe UI,Arial,sans-serif;background:#F3F4F6;color:#1F2937}}
 header{{background:#F26522;color:#fff;padding:14px 18px}}
 header h1{{margin:0;font-size:1.1rem}} header p{{margin:2px 0 0;font-size:.8rem;opacity:.9}}
 main{{max-width:960px;margin:0 auto;padding:16px;display:grid;gap:14px}}
 .card{{background:#fff;border-radius:12px;padding:14px 16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
 .card h2{{margin:0 0 10px;font-size:.95rem;text-transform:uppercase;letter-spacing:.04em;color:#6B7280}}
 .fila{{display:flex;gap:10px;flex-wrap:wrap;align-items:center}}
 .pill{{border-radius:999px;padding:3px 10px;font-size:.72rem;font-weight:600}}
 .ok{{background:#DCFCE7;color:#166534}} .mal{{background:#FEE2E2;color:#991B1B}}
 .warn{{background:#FEF3C7;color:#92400E}}
 table{{width:100%;border-collapse:collapse;font-size:.8rem}}
 th,td{{text-align:left;padding:6px 4px;border-bottom:1px solid #E5E7EB}}
 input,select{{padding:7px 9px;border:1px solid #D1D5DB;border-radius:8px;font-size:.85rem;width:100%}}
 label{{font-size:.72rem;color:#6B7280;display:block;margin-bottom:3px}}
 button{{background:#F26522;color:#fff;border:0;border-radius:8px;padding:9px 14px;
        font-weight:600;cursor:pointer}}
 .num{{font-variant-numeric:tabular-nums}}
</style></head><body>
<header><h1>Alpez Caja · {caja}</h1><p>{tienda}</p></header>
<main>
  <div class="card"><h2>Estado</h2><div class="fila" id="estado"></div></div>
  <div class="card"><h2>Venta rápida</h2>
    <div class="fila">
      <div style="flex:2"><label>SKU</label><input id="sku" placeholder="ACE-VEG-1L"></div>
      <div style="flex:1"><label>Cantidad</label><input id="cantidad" type="number" value="1" min="1"></div>
      <div style="flex:1"><label>Precio USD</label><input id="precio_usd" type="number" step="0.01" value="0"></div>
    </div>
    <div class="fila" style="margin-top:8px">
      <div style="flex:1"><label>Método</label><select id="metodo_pago">
        <option>EFECTIVO</option><option>PAGO_MOVIL</option><option>PUNTO</option>
        <option>TRANSFERENCIA</option><option>BIOPAGO</option><option>ZELLE</option><option>USDT</option>
      </select></div>
      <div style="flex:1"><label>Banco</label><input id="banco_codigo" placeholder="0102"></div>
      <div style="flex:1"><label>Referencia</label><input id="referencia" placeholder="88492015"></div>
    </div>
    <div class="fila" style="margin-top:8px">
      <div style="flex:1"><label>Factura fiscal</label><input id="numero_factura" placeholder="00000123"></div>
      <div style="flex:1"><label>Número de control</label><input id="numero_control" placeholder="00-000123"></div>
      <div style="flex:1"><label>&nbsp;</label><button id="cobrar">Cobrar</button></div>
    </div>
  </div>
  <div class="card"><h2>Últimas ventas</h2><table id="ventas"></table></div>
  <div class="card"><h2>Precios vigentes</h2><table id="precios"></table></div>
</main>
<script>
const dinero = v => "$" + Number(v || 0).toFixed(2);
async function pintar(){{
  const r = await fetch('/estado'); const d = await r.json();
  document.getElementById('estado').innerHTML = `
    <span class="pill ${{d.online ? 'ok' : 'mal'}}">${{d.online ? 'EN LÍNEA' : 'SIN CONEXIÓN'}}</span>
    <span class="pill ${{d.pendientes ? 'warn' : 'ok'}}">${{d.pendientes}} venta(s) en cola</span>
    <span class="pill">Día: ${{d.dia.ventas}} ventas · ${{dinero(d.dia.total_usd)}}</span>
    <span class="pill">Subidas: ${{d.enviadas}}</span>
    <span>${{d.mensaje}}</span>`;
  document.getElementById('ventas').innerHTML =
    '<tr><th>Venta</th><th>Total</th><th>Método</th><th>Estado</th></tr>' +
    d.ultimas.map(v => `<tr><td>${{v.venta_id}}</td><td class="num">${{dinero(v.total_usd)}}</td>
      <td>${{v.metodo_pago}}</td><td>${{v.estado}}</td></tr>`).join('');
  document.getElementById('precios').innerHTML =
    '<tr><th>SKU</th><th>Producto</th><th>Bulto</th><th>Unidad</th></tr>' +
    d.precios.map(p => `<tr><td>${{p.sku}}</td><td>${{p.nombre}}</td>
      <td class="num">${{dinero(p.precio_bulto)}}</td>
      <td class="num">${{dinero(p.precio_unidad)}}</td></tr>`).join('');
}}
document.getElementById('cobrar').onclick = async () => {{
  const cuerpo = {{}};
  ['sku','cantidad','precio_usd','metodo_pago','banco_codigo','referencia','numero_factura','numero_control']
    .forEach(k => cuerpo[k] = document.getElementById(k).value);
  const r = await fetch('/venta', {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(cuerpo)}});
  const d = await r.json();
  if (d.status !== 'EN_COLA') alert(d.detalle || 'No se pudo cobrar');
  pintar();
}};
pintar(); setInterval(pintar, 4000);
</script></body></html>"""


class ManejadorCaja(BaseHTTPRequestHandler):
    agente: AgenteCaja

    def log_message(self, formato, *args):
        return

    def _responder(self, codigo: int, cuerpo: Any, tipo: str = "application/json") -> None:
        crudo = (cuerpo.encode("utf-8") if isinstance(cuerpo, str)
                 else json.dumps(cuerpo, ensure_ascii=False).encode())
        self.send_response(codigo)
        self.send_header("Content-Type", f"{tipo}; charset=utf-8")
        self.send_header("Content-Length", str(len(crudo)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(crudo)

    def do_GET(self) -> None:
        ruta = urllib.parse.urlparse(self.path).path
        if ruta in ("/", "/index.html"):
            config = self.agente.config
            self._responder(200, PAGINA.format(
                caja=html.escape(config.get("caja_id", "caja")),
                tienda=html.escape(config.get("tienda", "")),
            ), "text/html")
        elif ruta == "/estado":
            self._responder(200, self.agente.resumen())
        elif ruta == "/salud":
            self._responder(200, {"status": "OK", "version": VERSION})
        else:
            self._responder(404, {"detail": "No existe."})

    def do_POST(self) -> None:
        ruta = urllib.parse.urlparse(self.path).path
        largo = int(self.headers.get("Content-Length") or 0)
        try:
            cuerpo = json.loads(self.rfile.read(largo).decode("utf-8")) if largo else {}
        except ValueError:
            self._responder(400, {"detail": "Cuerpo inválido."})
            return
        if ruta == "/venta":
            self._responder(200, self.agente.venta_manual(cuerpo))
        elif ruta == "/sincronizar":
            self._responder(200, {"enviadas": self.agente.sincronizar(), "estado": self.agente.resumen()})
        elif ruta == "/evento":
            self.agente.evento(cuerpo.get("tipo", "OTRO"), cuerpo.get("detalle", ""))
            self._responder(200, {"status": "REGISTRADO"})
        else:
            self._responder(404, {"detail": "No existe."})


def cargar_config(ruta: Path) -> Dict[str, Any]:
    if not ruta.exists():
        raise SystemExit(
            f"No encuentro {ruta}.\nCopia alpez_caja_config.ejemplo.json como {ruta.name} y complétalo "
            "con el token que entrega el panel de gerencia."
        )
    config = json.loads(ruta.read_text(encoding="utf-8"))
    faltan = [c for c in ("servidor", "caja_id", "token") if not config.get(c)]
    if faltan:
        raise SystemExit(f"Faltan datos en la configuración: {', '.join(faltan)}")
    return config


def main() -> int:
    analizador = argparse.ArgumentParser(description="Alpez Caja · agente de caja registradora")
    analizador.add_argument("--config", default="alpez_caja.config.json")
    analizador.add_argument("--puerto", type=int, default=0)
    analizador.add_argument("--sin-ui", action="store_true")
    analizador.add_argument("--una-vez", action="store_true", help="un ciclo y termina (pruebas)")
    argumentos = analizador.parse_args()

    ruta_config = Path(argumentos.config).expanduser().resolve()
    config = cargar_config(ruta_config)
    agente = AgenteCaja(config, ruta_config.parent)

    if argumentos.una_vez:
        agente.ciclo(forzar=True)
        agente.sincronizar()
        print(json.dumps(agente.resumen(), ensure_ascii=False, indent=2))
        return 0 if agente.online else 1

    threading.Thread(target=agente.bucle, daemon=True).start()

    if not argumentos.sin_ui:
        puerto = argumentos.puerto or int(config.get("puerto_local") or 8090)
        ManejadorCaja.agente = agente
        servidor = ThreadingHTTPServer(("127.0.0.1", puerto), ManejadorCaja)
        print(f"Alpez Caja {VERSION} · caja {config.get('caja_id')} · http://127.0.0.1:{puerto}")
        try:
            servidor.serve_forever()
        except KeyboardInterrupt:
            print("\nCerrando Alpez Caja…")
        return 0

    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
