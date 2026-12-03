import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
import unicodedata
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel
from typing import Any, Dict, Optional
from starlette.concurrency import run_in_threadpool
from typing import List
from alpez_app_system_v4_agents_orchestrator import (
    SistemaNobAdapter,
    SistemaSeguridadInvulnerable,
    AgenteAdministracion,
    AgenteTiendaConsumidor,
    AgenteReferidos,
    AgenteApps,
    AgenteRastreo,
    AgentePosteo,
    AgenteComprasAlpes,
    AgenteAnalistaPosteoRutas,
    AgenteDistribucionDespacho,
    AgenteCajaArqueoMultiTienda,
    AgenteCuentasBancariasAuditor,
    BANCOS_VENEZUELA,
    METODOS_PAGO_VZLA,
    METODOS_PAGO_CONSUMIDOR
)
from alpez_state_store import StateStore, dsn_from_env

app = FastAPI(title="Alpes App v4 - Ecosistema Integral Conectado a Sistema NOB", version="4.0.0")

nob = SistemaNobAdapter()
sec = SistemaSeguridadInvulnerable()
admin_agent = AgenteAdministracion()
posteo_agent = AgentePosteo()
compras_agent = AgenteComprasAlpes()
analista_agent = AgenteAnalistaPosteoRutas()
distribucion_agent = AgenteDistribucionDespacho()
caja_agent = AgenteCajaArqueoMultiTienda(sec)
auditor_agent = AgenteCuentasBancariasAuditor()
tienda_agent = AgenteTiendaConsumidor()
referidos_agent = AgenteReferidos()
apps_agent = AgenteApps()
rastreo_agent = AgenteRastreo()
# En producción se fija ALPEZ_APPS_SECRETO para que los links del equipo sobrevivan
# a los reinicios; sin ella se genera uno nuevo en cada arranque.
APPS_SECRETO = os.environ.get("ALPEZ_APPS_SECRETO") or secrets.token_hex(24)
POSICIONES = {}

APPROVED_DISPATCH_QUEUE = []
GENERATED_MANIFESTS = []
MIN_DELIVERY_ORDER_USD = 80.00
FRONTEND_PATH = Path(__file__).with_name("alpez_app_system_v4_frontend_index.html")
MANIFEST_PATH = Path(__file__).with_name("manifest.json")
SW_PATH = Path(__file__).with_name("sw.js")
TIENDA_PATH = Path(__file__).with_name("alpez_tienda_consumidor.html")
PRESENTACION_PATH = Path(__file__).with_name("alpez_presentacion.html")
PRESENTACION_PDF = Path(__file__).with_name("alpez_presentacion.pdf")
MANIFEST_TIENDA_PATH = Path(__file__).with_name("manifest-tienda.json")
EMBLEMA_PATH = Path(__file__).with_name("emblema.svg")
FOTOS_DIR = Path(__file__).with_name("fotos")
PAGINAS_APP = {
    "carga": Path(__file__).with_name("alpez_app_carga.html"),
    "despacho": Path(__file__).with_name("alpez_app_despacho.html"),
    "ruta": Path(__file__).with_name("alpez_app_ruta.html"),
}
CARRITO_ANDROID_PATH = Path(__file__).with_name("carrito_y_pago_android.html")
ICONS = {
    "icon-192.png": Path(__file__).with_name("icon-192.png"),
    "icon-512.png": Path(__file__).with_name("icon-512.png"),
}

ZONAS_CONSUMIDOR = {
    "MARACAIBO_NORTE": {"label": "Maracaibo Norte · Bella Vista", "route_id": "RUTA-NORTE"},
    "MARACAIBO_SUR": {"label": "Maracaibo Sur · San Francisco", "route_id": "RUTA-SUR"},
}
INVENTARIO_ESQUEMA = {sku: dict(v) for sku, v in SistemaNobAdapter().inventario_nob.items()}
_LIMITE_PEDIDOS = {}  # ip -> marcas de tiempo de los pedidos recientes
MAX_PEDIDOS_POR_IP = 8
MAX_REGISTROS_POR_IP = 12
VENTANA_LIMITE_SEG = 600

CARGOS = {
    "GERENTE": {"etiqueta": "Gerente", "apps": ["carga", "despacho", "ruta", "auditor"], "precios": True},
    "ADMINISTRADOR": {"etiqueta": "Administrador", "apps": ["carga", "despacho", "auditor"], "precios": True},
    "ALMACENISTA": {"etiqueta": "Almacenista", "apps": ["carga", "despacho"], "precios": False},
    "DESPACHADOR": {"etiqueta": "Despachador", "apps": ["despacho"], "precios": False},
    "CHOFER": {"etiqueta": "Chofer", "apps": ["ruta"], "precios": False},
    "CAJERO": {"etiqueta": "Cajero", "apps": ["auditor"], "precios": False},
    "AUDITOR": {"etiqueta": "Auditor", "apps": ["auditor", "despacho"], "precios": False},
}
# Personal de la distribuidora: cédula -> ficha con el PIN ya hasheado. Se puebla con
# ALPEZ_TRABAJADORES (JSON) o alpez_trabajadores.json, y sobrevive en el snapshot.
TRABAJADORES: Dict[str, Dict[str, Any]] = {}
AUDITORIA_PRECIOS: List[Dict[str, Any]] = []
_INTENTOS_PIN: Dict[str, List[float]] = {}
_LIMITE_SESIONES: Dict[str, List[float]] = {}
MAX_SESIONES_POR_IP = 15
MAX_PIN_FALLOS = 5
BLOQUEO_PIN_SEG = 900
VARIACION_ALERTA_PCT = 25.0
MAX_CAMBIOS_PRECIO_VENTANA = 3
VENTANA_PRECIOS_SEG = 600

# Tiendas registradas por el propio cliente: documento (RIF o cédula), nombre de la
# tienda, teléfono y dirección. El despacho necesita el nombre y la dirección para
# saber a dónde llevar la mercancía, así que el pedido sale de este registro.
CLIENTES_TIENDA: Dict[str, Dict[str, Any]] = {}
_LIMITE_REGISTROS: Dict[str, List[float]] = {}
_DOC_RIF = re.compile(r"^[JVEGPC]-\d{8}-\d$")
_DOC_CEDULA = re.compile(r"^[VE]-\d{6,9}$")

_DSN = dsn_from_env(os.environ)
STORE = StateStore(_DSN) if _DSN else None


def _capture_state():
    return {
        "ledger_chain": sec.chain,
        "ledger_alerts": sec.alertas_seguridad,
        "cajas": caja_agent.cajas,
        "referencias_usadas": sorted(caja_agent.referencias_usadas),
        "dispatch_queue": APPROVED_DISPATCH_QUEUE,
        "manifests": GENERATED_MANIFESTS,
        "nob_documentos": nob.documentos_creados,
        "inventario_nob": nob.inventario_nob,
        "posiciones": POSICIONES,
        "apps_secreto": APPS_SECRETO,
        "clientes_tienda": CLIENTES_TIENDA,
        "trabajadores": TRABAJADORES,
        "auditoria_precios": AUDITORIA_PRECIOS,
        "cajas_agente": CAJAS_AGENTE,
        "auditoria_cajas": AUDITORIA_CAJAS,
    }


def _restore_state(snapshot):
    global APPS_SECRETO
    if snapshot.get("apps_secreto"):
        APPS_SECRETO = snapshot["apps_secreto"]
    POSICIONES.clear()
    POSICIONES.update(snapshot.get("posiciones") or {})
    CLIENTES_TIENDA.clear()
    CLIENTES_TIENDA.update(snapshot.get("clientes_tienda") or {})
    for cedula, ficha in (snapshot.get("trabajadores") or {}).items():
        TRABAJADORES.setdefault(cedula, ficha)
    AUDITORIA_PRECIOS.clear()
    AUDITORIA_PRECIOS.extend(snapshot.get("auditoria_precios") or [])
    CAJAS_AGENTE.clear()
    CAJAS_AGENTE.update(snapshot.get("cajas_agente") or {})
    AUDITORIA_CAJAS.clear()
    AUDITORIA_CAJAS.extend(snapshot.get("auditoria_cajas") or [])
    sec.chain[:] = snapshot.get("ledger_chain", sec.chain)
    sec.alertas_seguridad[:] = snapshot.get("ledger_alerts", sec.alertas_seguridad)
    caja_agent.cajas = snapshot.get("cajas", caja_agent.cajas)
    caja_agent.referencias_usadas = set(snapshot.get("referencias_usadas", caja_agent.referencias_usadas))
    APPROVED_DISPATCH_QUEUE[:] = snapshot.get("dispatch_queue", APPROVED_DISPATCH_QUEUE)
    GENERATED_MANIFESTS[:] = snapshot.get("manifests", GENERATED_MANIFESTS)
    nob.documentos_creados[:] = snapshot.get("nob_documentos", nob.documentos_creados)
    # El inventario guardado puede venir de una versión anterior sin los campos de la
    # tienda en línea; se completa con el esquema actual en vez de romper el catálogo.
    guardado = snapshot.get("inventario_nob") or {}
    normalizado = {}
    for sku, valores in guardado.items():
        normalizado[sku] = {**INVENTARIO_ESQUEMA.get(sku, {}), **valores}
        if not normalizado[sku].get("imagen"):
            normalizado[sku]["imagen"] = INVENTARIO_ESQUEMA.get(sku, {}).get("imagen", "")
    for sku, valores in INVENTARIO_ESQUEMA.items():
        normalizado.setdefault(sku, dict(valores))
    nob.inventario_nob = normalizado


@app.middleware("http")
async def cabeceras_seguridad(request: Request, call_next):
    """Cabeceras mínimas contra clickjacking, sniffing y abuso de permisos del navegador."""
    respuesta = await call_next(request)
    respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
    respuesta.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    respuesta.headers.setdefault("Referrer-Policy", "same-origin")
    respuesta.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
    respuesta.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.path.startswith("/api/"):
        respuesta.headers.setdefault("Cache-Control", "no-store")
    return respuesta


# El estado es global del proceso: serializar peticiones evita que dos de ellas
# partan del mismo snapshot y se pisen los cambios. El lock es asyncio, nunca uno
# de base de datos sostenido durante el handler, que bloquearía el event loop.
_STATE_LOCK = asyncio.Lock()


@app.middleware("http")
async def cargar_y_guardar_estado(request: Request, call_next):
    """Sin esto, cada instancia serverless arrancaría con cajas y bitácora vacías."""
    if STORE is None:
        return await call_next(request)
    async with _STATE_LOCK:
        _restore_state(await run_in_threadpool(STORE.load))
        try:
            return await call_next(request)
        finally:
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                await run_in_threadpool(STORE.save, _capture_state())

ALPEZ_ROUTES = [
    {"route_id": "RUTA-NORTE", "zone_name": "Maracaibo Norte / Bella Vista", "vendor_name": "Carlos Méndez",
     "dispatcher_name": "José Gregorio Pirela", "driver_name": "Ramón Villalobos", "target_truck_load_kg": 1500.0},
    {"route_id": "RUTA-SUR", "zone_name": "San Francisco / La Coromoto", "vendor_name": "Luisana Rivas",
     "dispatcher_name": "José Gregorio Pirela", "driver_name": "Ramón Villalobos", "target_truck_load_kg": 1500.0},
]

DEFAULT_ROUTE_INFO = {
    "zone_name": "Zona sin definir",
    "dispatcher_name": "José Gregorio Pirela",
    "dispatcher_phone": "+58 414-6001122",
    "driver_name": "Ramón Villalobos",
    "vehicle_plate": "A45BC8D",
}

class OrderItemIn(BaseModel):
    sku: str
    qty: int

class OrderIn(BaseModel):
    order_id: str
    idempotency_key: str
    customer_id: str
    customer_name: str
    customer_phone: str
    customer_address: str
    route_id: str
    channel: str
    payment_method: str
    items: List[OrderItemIn]

class CashMovementIn(BaseModel):
    register_id: str
    direction: str
    metodo_pago: str
    banco_codigo: str
    referencia: str
    monto_usd: float
    tasa_ves: float = 46.50
    concepto: str

class ArqueoIn(BaseModel):
    register_id: str
    conteo_fisico_usd: float
    conteo_fisico_ves: float

@app.get("/api/v1/alpez/catalog")
def get_catalog():
    return {
        "brand": "Alpes App",
        "exchange_rate_ves": nob.tasa_bcv_operativa,
        "min_delivery_order_usd": MIN_DELIVERY_ORDER_USD,
        "products": posteo_agent.generar_catalogo_alpez(nob)
    }

@app.get("/api/v1/alpez/config")
def get_app_config():
    """Ajustes de la tienda que el vendedor necesita en el teléfono."""
    return {
        "whatsapp_despacho": os.environ.get("ALPEZ_WHATSAPP_DESPACHO", ""),
        "exchange_rate_ves": nob.tasa_bcv_operativa,
        "min_delivery_order_usd": MIN_DELIVERY_ORDER_USD,
    }

def _normalizar_documento(tipo_documento: str, documento: str) -> Dict[str, str]:
    """RIF para empresas, cédula para personas: devuelve el documento canónico."""
    tipo = (tipo_documento or "").strip().upper()
    if tipo in ("RIF", "JURIDICO", "JURÍDICO", "EMPRESA"):
        tipo = "RIF"
    elif tipo in ("CEDULA", "CÉDULA", "CI", "PERSONA"):
        tipo = "CEDULA"
    else:
        raise HTTPException(
            status_code=422,
            detail="Elige el tipo de documento: RIF de la empresa o cédula de la persona.",
        )
    limpio = re.sub(r"[\s.]", "", (documento or "").upper())
    if tipo == "RIF":
        if not _DOC_RIF.match(limpio):
            raise HTTPException(status_code=422, detail="El RIF debe tener la forma J-12345678-9.")
    else:
        if re.fullmatch(r"\d{6,9}", limpio):
            limpio = f"V-{limpio}"
        if not _DOC_CEDULA.match(limpio):
            raise HTTPException(status_code=422, detail="La cédula debe tener la forma V-12345678 o E-12345678.")
    return {"tipo_documento": tipo, "documento": limpio}


def _hash_pin(pin: str, sal: str) -> str:
    return hashlib.sha256(f"{sal}:{pin}".encode("utf-8")).hexdigest()


def _ficha_trabajador(entrada: Dict[str, Any]) -> Dict[str, Any]:
    """Valida una ficha de personal y la deja con el PIN hasheado, nunca en claro."""
    cedula = _normalizar_documento("CEDULA", str(entrada.get("cedula", "")))["documento"]
    nombre = " ".join(str(entrada.get("nombre", "")).split())
    if len(nombre) < 5:
        raise ValueError("Cada trabajador necesita nombre y apellido.")
    cargo = str(entrada.get("cargo", "")).strip().upper()
    if cargo not in CARGOS:
        raise ValueError(f"Cargo desconocido para {nombre}: {cargo}. Usa {', '.join(CARGOS)}.")
    pin = str(entrada.get("pin", "")).strip()
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise ValueError(f"El PIN de {nombre} debe tener entre 4 y 8 dígitos.")
    sal = entrada.get("sal") or secrets.token_hex(8)
    return {
        "cedula": cedula,
        "nombre": nombre,
        "cargo": cargo,
        "activo": bool(entrada.get("activo", True)),
        "sal": sal,
        "pin_hash": entrada.get("pin_hash") or _hash_pin(pin, sal),
        "creado_en": entrada.get("creado_en") or datetime.utcnow().isoformat(),
        "cambios_precio": int(entrada.get("cambios_precio", 0)),
        "alertas": int(entrada.get("alertas", 0)),
        "ultima_sesion": entrada.get("ultima_sesion", ""),
        "ultima_ip": entrada.get("ultima_ip", ""),
    }


def cargar_trabajadores() -> Dict[str, Dict[str, Any]]:
    """Lee el personal de ALPEZ_TRABAJADORES (JSON) o de alpez_trabajadores.json."""
    crudo = os.environ.get("ALPEZ_TRABAJADORES", "").strip()
    if not crudo:
        ruta = Path(os.environ.get("ALPEZ_TRABAJADORES_ARCHIVO", "alpez_trabajadores.json"))
        if ruta.exists():
            crudo = ruta.read_text(encoding="utf-8")
    if not crudo:
        return {}
    try:
        datos = json.loads(crudo)
    except json.JSONDecodeError as exc:
        print(f"[alpez] ALPEZ_TRABAJADORES no es JSON válido ({exc}); no se carga personal.")
        return {}
    if isinstance(datos, dict):
        datos = datos.get("trabajadores", [])
    fichas = {}
    for entrada in datos:
        try:
            ficha = _ficha_trabajador(entrada)
        except ValueError as exc:
            print(f"[alpez] trabajador ignorado: {exc}")
            continue
        fichas[ficha["cedula"]] = ficha
    return fichas


def _cabecera_alpes(request: Request, sufijo: str) -> str:
    """Acepta el nombre viejo y el nuevo de las cabeceras propias.

    Las apps ya desplegadas (y el agente de caja instalado) mandan `X-Alpez-*`;
    el nombre de la marca cambió a Alpes, así que se aceptan las dos grafías.
    """
    for prefijo in ("x-alpes", "x-alpez"):
        valor = request.headers.get(f"{prefijo}-{sufijo}", "")
        if valor:
            return valor.strip()
    return ""


def _firmar_sesion(cedula: str, rol: str, horas: int = 12) -> str:
    expira = int(time.time()) + horas * 3600
    cuerpo = f"{cedula}|{rol}|{expira}"
    firma = hmac.new(APPS_SECRETO.encode("utf-8"), cuerpo.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{cuerpo}|{firma}"


def _validar_sesion(token: str, rol: str = "") -> Dict[str, Any]:
    partes = (token or "").split("|")
    if len(partes) != 4:
        raise HTTPException(status_code=401, detail="Entra con tu cédula y PIN para hacer esto.")
    cedula, rol_token, expira, firma = partes
    cuerpo = f"{cedula}|{rol_token}|{expira}"
    esperado = hmac.new(APPS_SECRETO.encode("utf-8"), cuerpo.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(firma, esperado):
        raise HTTPException(status_code=401, detail="La sesión no es válida. Vuelve a entrar con tu cédula y PIN.")
    if not expira.isdigit() or int(expira) < time.time():
        raise HTTPException(status_code=401, detail="La sesión venció. Vuelve a entrar con tu cédula y PIN.")
    if rol and rol_token != rol:
        raise HTTPException(status_code=401, detail="Esta sesión no es para esta app.")
    trabajador = TRABAJADORES.get(cedula)
    if trabajador is None or not trabajador.get("activo", True):
        raise HTTPException(status_code=401, detail="Ese trabajador ya no está activo en la distribuidora.")
    if rol and rol not in CARGOS[trabajador["cargo"]]["apps"]:
        raise HTTPException(status_code=403, detail="Tu cargo no tiene acceso a esta app.")
    return trabajador


def _sesion_opcional(request: Request, rol: str) -> Optional[Dict[str, Any]]:
    token = _cabecera_alpes(request, "sesion")
    if not token:
        return None
    return _validar_sesion(token, rol)


def _exigir_sesion(request: Request, rol: str) -> Dict[str, Any]:
    trabajador = _sesion_opcional(request, rol)
    if trabajador is None:
        raise HTTPException(
            status_code=401,
            detail="Entra con tu cédula y PIN: así queda registrado quién cambió el precio.",
        )
    return trabajador


def _permisos(trabajador: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if trabajador is None:
        return {"precios": False, "apps": [], "cargo": "", "etiqueta": ""}
    cargo = CARGOS[trabajador["cargo"]]
    return {"precios": cargo["precios"], "apps": cargo["apps"], "cargo": trabajador["cargo"],
            "etiqueta": cargo["etiqueta"]}


def _trabajador_publico(trabajador: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in trabajador.items() if k not in ("pin_hash", "sal")}


def _registrar_auditoria_precio(trabajador, sku: str, producto: str, antes: float, despues: float,
                                ip: str, origen: str) -> Dict[str, Any]:
    """Deja rastro del cambio y marca la alerta cuando la variación es sospechosa."""
    variacion = round((despues - antes) / antes * 100, 2) if antes else 100.0
    ahora = time.time()
    previos = [c for c in AUDITORIA_PRECIOS
               if c["cedula"] == trabajador["cedula"] and c["sku"] == sku
               and ahora - c["_marca"] < VENTANA_PRECIOS_SEG]
    alertas = []
    if despues < antes:
        alertas.append({
            "tipo": "BAJA_DE_PRECIO",
            "severidad": "ALTA",
            "detalle": f"Bajó el costo {abs(variacion):.0f}% (${antes:.2f} → ${despues:.2f}).",
        })
    if despues < antes * 0.5:
        alertas.append({
            "tipo": "BAJA_MAYOR_AL_50",
            "severidad": "CRITICA",
            "detalle": "El costo nuevo es menos de la mitad del anterior: revisar antes de vender.",
        })
    if abs(variacion) >= VARIACION_ALERTA_PCT:
        alertas.append({
            "tipo": "VARIACION_FUERA_DE_RANGO",
            "severidad": "ALTA",
            "detalle": f"Variación de {variacion:+.1f}% supera el {VARIACION_ALERTA_PCT:.0f}% permitido sin revisión.",
        })
    if len(previos) + 1 >= MAX_CAMBIOS_PRECIO_VENTANA:
        alertas.append({
            "tipo": "RAFAGA_DE_CAMBIOS",
            "severidad": "MEDIA",
            "detalle": f"{len(previos) + 1} cambios de precio del mismo producto en menos de 10 minutos.",
        })

    registro = {
        "id": f"PRECIO-{uuid.uuid4().hex[:6].upper()}",
        "sku": sku,
        "producto": producto,
        "costo_antes": round(antes, 2),
        "costo_despues": round(despues, 2),
        "variacion_pct": variacion,
        "cedula": trabajador["cedula"],
        "trabajador": trabajador["nombre"],
        "cargo": trabajador["cargo"],
        "ip": ip,
        "origen": origen,
        "cuando": datetime.utcnow().isoformat(),
        "alertas": alertas,
        "_marca": ahora,
    }
    AUDITORIA_PRECIOS.append(registro)
    del AUDITORIA_PRECIOS[:-400]
    trabajador["cambios_precio"] = trabajador.get("cambios_precio", 0) + 1
    if alertas:
        trabajador["alertas"] = trabajador.get("alertas", 0) + len(alertas)
        for alerta in alertas:
            sec.alertas_seguridad.append({
                "severity": alerta["severidad"],
                "reason": f"{alerta['detalle']} Producto {producto} ({sku}).",
                "trabajador": trabajador["nombre"],
                "cedula": trabajador["cedula"],
                "timestamp": datetime.utcnow().isoformat(),
            })
    sec.registrar_evento_blindado({
        "evento": "CAMBIO_PRECIO",
        "sku": sku,
        "costo_antes": round(antes, 2),
        "costo_despues": round(despues, 2),
        "variacion_pct": variacion,
        "trabajador": trabajador["nombre"],
        "cedula": trabajador["cedula"],
        "cargo": trabajador["cargo"],
        "ip": ip,
        "alertas": [a["tipo"] for a in alertas],
    })
    return registro


TRABAJADORES.update(cargar_trabajadores())


class TiendaGeoIn(BaseModel):
    lat: float
    lon: float


class TiendaItemIn(BaseModel):
    sku: str
    qty: int

class SesionIn(BaseModel):
    cedula: str
    pin: str


class TrabajadorIn(BaseModel):
    cedula: str
    nombre: str
    cargo: str
    pin: str
    activo: bool = True


class ClienteTiendaIn(BaseModel):
    tipo_documento: str
    documento: str
    nombre_tienda: str
    telefono: str
    direccion: str
    zone: str
    contacto: str = ""


class TiendaOrderIn(BaseModel):
    # El nombre, teléfono y dirección salen del registro de la tienda; estos campos
    # quedan por compatibilidad y solo aportan el nombre del encargado que recibe.
    customer_name: str = ""
    customer_phone: str = ""
    customer_address: str = ""
    zone: str = ""
    payment_method: str
    bank_code: str = ""
    pay_ref: str = ""
    note: str = ""
    idempotency_key: str = ""
    referral_code: str = ""
    geo: Optional[TiendaGeoIn] = None
    cliente_id: str = ""
    items: List[TiendaItemIn]

class CargaProductoPatch(BaseModel):
    costo: Optional[float] = None
    stock: Optional[int] = None
    unidades_bulto: Optional[int] = None
    pasillo: Optional[str] = None
    reorder: Optional[int] = None
    publicado: Optional[bool] = None
    imagen: Optional[str] = None


class CargaProductoNuevo(BaseModel):
    nombre: str
    costo: float
    unidades_bulto: int
    stock: int = 0
    peso_kg: float = 0.0
    pasillo: str = "P1-A"
    reorder: int = 20
    publicado: bool = True
    imagen: str = ""


class ManifiestoIn(BaseModel):
    route_id: str


class ChoferIn(BaseModel):
    chofer: str
    telefono: str = ""
    placa: str = ""


class PosicionIn(BaseModel):
    lat: float
    lon: float
    precision: float = 0.0


class EntregaIn(BaseModel):
    receptor: str = ""
    nota: str = ""


class NovedadIn(BaseModel):
    motivo: str


def _paga_al_recibir(metodo: str) -> bool:
    """Efectivo en divisas o bolívares se cobra al entregar: no tiene referencia bancaria."""
    return (metodo or "").upper().startswith("EFECTIVO")


def _exigir_app(request: Request, rol: str) -> None:
    """El link trae el rol firmado; sin eso la app no abre."""
    token = _cabecera_alpes(request, "token") or request.query_params.get("t", "")
    if not apps_agent.validar(token, APPS_SECRETO, rol):
        raise HTTPException(
            status_code=401,
            detail="Este link no sirve para esta app o venció. Pídele uno nuevo a Alpes Distribuidora.",
        )


def _folio_nob() -> str:
    usados = {d.get("nob_code") for d in nob.inventario_nob.values()}
    numero = 1
    while f"NOB-{numero:03d}" in usados:
        numero += 1
    return f"NOB-{numero:03d}"


def _sku_libre(nombre: str) -> str:
    limpio = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode().upper()
    palabras = re.findall(r"[A-Z0-9]+", limpio)[:2]
    base = "-".join(palabras)[:16] or "PROD"
    candidato, n = base, 2
    while candidato in nob.inventario_nob:
        candidato = f"{base}-{n}"
        n += 1
    return candidato


IMAGEN_MAX_CARACTERES = 400_000  # ~300 KB de foto; el navegador la comprime antes de subirla
_IMAGEN_DATA_URL = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=\s]+$")


def _validar_imagen(valor: str) -> str:
    """Acepta un link https o una foto PNG/JPG/WebP ya comprimida en el navegador."""
    valor = (valor or "").strip()
    if not valor:
        return ""
    if len(valor) > IMAGEN_MAX_CARACTERES:
        raise HTTPException(status_code=400, detail="La foto pesa demasiado (máximo 300 KB).")
    if valor.startswith("data:"):
        if not _IMAGEN_DATA_URL.match(valor):
            raise HTTPException(status_code=400, detail="La foto tiene que ser PNG, JPG o WebP.")
        return valor
    if valor.startswith("https://") or valor.startswith("http://"):
        return valor
    raise HTTPException(status_code=400, detail="La foto tiene que ser una imagen o un link https.")


def _cambios_para_bitacora(cambios: dict) -> dict:
    """La foto no se copia entera a la cadena de bloques: hincharía la bitácora."""
    resumen = {}
    for campo, valor in cambios.items():
        if campo == "imagen":
            resumen[campo] = f"foto {len(valor) // 1024} KB" if valor else "sin foto"
        else:
            resumen[campo] = valor
    return resumen


def _fila_carga(sku: str, data: dict) -> dict:
    tasa = nob.tasa_bcv_operativa
    unidades = data["unidades_bulto"]
    precio_unidad = round(data["costo"] * tienda_agent.MARGEN_DETAL / unidades, 2)
    return {
        "sku": sku,
        "nombre": data["nombre"],
        "nob_code": data["nob_code"],
        "pasillo": data["pasillo"],
        "costo": data["costo"],
        "stock": data["stock"],
        "reorder": data["reorder"],
        "unidades_bulto": unidades,
        "unidades_vendidas": data.get("unidades_vendidas", 0),
        "disponible_unidades": tienda_agent.unidades_disponibles(nob, sku),
        "peso_kg": data["peso_kg"],
        "publicado": data.get("publicado", True),
        "imagen": data.get("imagen", ""),
        "precio_detal": round(data["costo"] * 1.24, 2),
        "precio_mayor": round(data["costo"] * 1.17, 2),
        "precio_vip": round(data["costo"] * 1.14, 2),
        "precio_detal_ves": round(data["costo"] * 1.24 * tasa, 2),
        "precio_unidad": precio_unidad,
    }


def _generar_manifiesto(route_id: str):
    ruta_cfg = next((r for r in ALPEZ_ROUTES if r["route_id"] == route_id), None)
    pedidos_ruta = [p for p in APPROVED_DISPATCH_QUEUE if p["route_id"] == route_id]
    ruta_info = {"route_id": route_id, **(ruta_cfg or DEFAULT_ROUTE_INFO)}
    ruta_info.setdefault("dispatcher_phone", DEFAULT_ROUTE_INFO["dispatcher_phone"])
    ruta_info.setdefault("vehicle_plate", DEFAULT_ROUTE_INFO["vehicle_plate"])
    ruta_info["zone_name"] = (ruta_cfg or DEFAULT_ROUTE_INFO)["zone_name"]

    manifest = distribucion_agent.generar_orden_despacho_encargado(nob, ruta_info, pedidos_ruta)
    if manifest.get("manifest_id"):
        for pedido in pedidos_ruta:
            pedido["dispatch_manifest_id"] = manifest["manifest_id"]
            APPROVED_DISPATCH_QUEUE.remove(pedido)
        manifest.setdefault("chofer_telefono", "")
        manifest["estado"] = "ARMADO"
        GENERATED_MANIFESTS.append(manifest)
    return manifest


def _manifest(manifest_id: str):
    for manifest in GENERATED_MANIFESTS:
        if manifest.get("manifest_id") == manifest_id:
            return manifest
    return None


def _marcar_entrega(manifest_id: str, order_id: str, receptor: str = "", nota: str = "",
                    trabajador: Optional[Dict[str, Any]] = None) -> dict:
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    for parada in manifest.get("hoja_ruta_paradas", []):
        if parada["order_id"] != order_id:
            continue
        parada["estado_entrega"] = "ENTREGADO"
        parada["entregado_en"] = datetime.utcnow().isoformat()
        parada["receptor"] = receptor
        parada["nota_entrega"] = nota
        parada["entregado_por"] = trabajador["nombre"] if trabajador else ""
        parada["entregado_por_cedula"] = trabajador["cedula"] if trabajador else ""
        sec.registrar_evento_blindado({
            "evento": "ENTREGA_CONFIRMADA",
            "manifest_id": manifest_id,
            "order_id": order_id,
            "receptor": receptor,
            "trabajador": trabajador["nombre"] if trabajador else "",
            "cedula": trabajador["cedula"] if trabajador else "",
            "cargo": trabajador["cargo"] if trabajador else "",
            "timestamp": datetime.utcnow().isoformat(),
        })
        return {"status": "ENTREGADO", "order_id": order_id, "manifest_id": manifest_id,
                "parada": parada, "resumen": _resumen_manifiesto(manifest)}
    raise HTTPException(status_code=404, detail="Pedido no encontrado en ese manifiesto.")


def _resumen_manifiesto(manifest: dict) -> dict:
    paradas = manifest.get("hoja_ruta_paradas", [])
    entregadas = [p for p in paradas if p.get("estado_entrega") == "ENTREGADO"]
    pendientes = [p for p in paradas if p.get("estado_entrega") != "ENTREGADO"]
    return {
        "total": len(paradas),
        "entregadas": len(entregadas),
        "pendientes": len(pendientes),
        "estado": "COMPLETO" if paradas and not pendientes else manifest.get("estado", "ARMADO"),
    }


def _pedido_por_id(order_id: str):
    for pedido in APPROVED_DISPATCH_QUEUE:
        if pedido["order_id"] == order_id:
            return pedido, "RECIBIDO_EN_ALMACEN"
    for manifest in GENERATED_MANIFESTS:
        for parada in manifest.get("hoja_ruta_paradas", []):
            if parada["order_id"] == order_id:
                estado = "ENTREGADO" if parada.get("estado_entrega") == "ENTREGADO" else "EN_RUTA_DE_ENTREGA"
                return parada, estado
    return None, None


def _pedido_idempotente(key: str):
    """Un doble toque en el botón de pagar no debe crear dos pedidos."""
    if not key:
        return None
    for pedido in APPROVED_DISPATCH_QUEUE:
        if pedido.get("idempotency_key") == key:
            return pedido
    for manifest in GENERATED_MANIFESTS:
        for parada in manifest.get("hoja_ruta_paradas", []):
            if parada.get("idempotency_key") == key:
                return parada
    return None


def _referencia_repetida(bank_code: str, ref: str) -> bool:
    """La referencia sigue disponible para la caja: aquí solo se consulta, no se consume."""
    if not ref or ref.upper() in ("EFECTIVO", "N/A", "CONTRA_ENTREGA"):
        return False
    if f"{bank_code}:{ref}" in caja_agent.referencias_usadas:
        return True
    return any(
        pedido.get("pay_ref") == ref and pedido.get("bank_code") == bank_code
        for pedido in APPROVED_DISPATCH_QUEUE
    )


@app.get("/android/carrito", include_in_schema=False)
def serve_carrito_android():
    """Carrito y pago de la app Android: la misma tienda, en pantalla de teléfono."""
    if not CARRITO_ANDROID_PATH.exists():
        raise HTTPException(404, "La pantalla de carrito Android no está instalada.")
    return FileResponse(CARRITO_ANDROID_PATH, media_type="text/html")


@app.get("/tienda", include_in_schema=False)
def serve_tienda_consumidor():
    if not TIENDA_PATH.exists():
        raise HTTPException(status_code=500, detail="Tienda del consumidor no instalada.")
    return FileResponse(TIENDA_PATH, media_type="text/html")


@app.get("/api/v1/alpez/tienda/catalog")
def consumer_catalog():
    """Catálogo público: precio por unidad y sin costos ni márgenes."""
    return {
        "empresa": "Alpes Distribuidora",
        "marca": "Alpes Market",
        "exchange_rate_ves": nob.tasa_bcv_operativa,
        "min_order_usd": tienda_agent.MIN_ORDER_USD,
        "zonas": [{"id": k, "label": v["label"]} for k, v in ZONAS_CONSUMIDOR.items()],
        "bancos": BANCOS_VENEZUELA,
        "metodos_pago": [{"code": c, "label": l} for c, l in METODOS_PAGO_CONSUMIDOR],
        "products": [p for p in tienda_agent.generar_catalogo(nob) if p["stock_unidades"] > 0],
    }


@app.get("/r/{codigo}", include_in_schema=False)
def compartir_tienda(codigo: str):
    """Enlace de marketing: siempre abre la tienda, jamás el panel interno."""
    limpio = referidos_agent.normalizar(codigo)
    return RedirectResponse(url=f"/tienda?ref={limpio or 'ALPEZ'}", status_code=307)


@app.get("/api/v1/alpez/tienda/referido/{codigo}")
def consumer_referral(codigo: str):
    referido = referidos_agent.resolver(codigo)
    if referido is None:
        return {"valido": False}
    return {
        "valido": True,
        "codigo": referido["codigo"],
        "nombre": referido["nombre"],
        "rol": referido["rol"],
        "zona_sugerida": referido["zona"],
    }


def _url_publica(request: Request) -> str:
    """Los links que se comparten por WhatsApp no pueden salir en http ni con el host interno."""
    forzada = os.environ.get("ALPEZ_PUBLIC_URL", "").strip()
    if forzada:
        return forzada.rstrip("/")
    esquema = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    if esquema == "http" and not host.startswith(("127.0.0.1", "localhost")):
        esquema = "https"
    return f"{esquema}://{host}"


@app.get("/api/v1/alpez/referidos")
def referral_summary(request: Request):
    base_url = _url_publica(request)
    pedidos = list(APPROVED_DISPATCH_QUEUE)
    for manifest in GENERATED_MANIFESTS:
        pedidos.extend(manifest.get("hoja_ruta_paradas", []))
    return {"base_url": base_url, "referidos": referidos_agent.resumen(base_url, pedidos)}


def _clave_gerencia() -> str:
    return os.environ.get("ALPEZ_CLAVE_GERENCIA", "").strip()


def _exigir_clave_gerencia(request: Request) -> None:
    clave = _clave_gerencia()
    if not clave:
        raise HTTPException(
            status_code=503,
            detail="Define ALPEZ_CLAVE_GERENCIA en el servidor para poder administrar el personal.",
        )
    if not hmac.compare_digest(_cabecera_alpes(request, "clave"), clave):
        ip = request.client.host if request.client else "desconocida"
        sec.registrar_evento_blindado({"evento": "CLAVE_GERENCIA_RECHAZADA", "ip": ip})
        sec.alertas_seguridad.append({
            "severity": "CRITICA",
            "reason": f"Intento de tocar el personal sin la clave de gerencia desde {ip}.",
            "timestamp": datetime.utcnow().isoformat(),
        })
        raise HTTPException(status_code=401, detail="La clave de gerencia no coincide.")


@app.post("/api/v1/alpez/apps/{rol}/sesion")
def abrir_sesion(rol: str, payload: SesionIn, request: Request):
    """Cada trabajador entra con su cédula y PIN; la sesión firmada dice quién hizo qué."""
    if rol not in ("carga", "despacho", "ruta", "auditor"):
        raise HTTPException(status_code=404, detail="Esa app no existe.")
    ip = request.client.host if request.client else "desconocida"
    ahora = time.time()
    recientes = [t for t in _LIMITE_SESIONES.get(ip, []) if ahora - t < VENTANA_LIMITE_SEG]
    if len(recientes) >= MAX_SESIONES_POR_IP:
        raise HTTPException(status_code=429, detail="Demasiados intentos desde este dispositivo. Espera unos minutos.")
    _LIMITE_SESIONES[ip] = recientes + [ahora]

    try:
        cedula = _normalizar_documento("CEDULA", payload.cedula)["documento"]
    except HTTPException:
        raise HTTPException(status_code=401, detail="Cédula o PIN incorrecto.")

    intentos = [t for t in _INTENTOS_PIN.get(cedula, []) if ahora - t < BLOQUEO_PIN_SEG]
    if len(intentos) >= MAX_PIN_FALLOS:
        sec.registrar_evento_blindado({
            "evento": "ACCESO_BLOQUEADO",
            "cedula": cedula,
            "app": rol,
            "ip": ip,
            "intentos": len(intentos),
        })
        raise HTTPException(
            status_code=429,
            detail="Demasiados PIN incorrectos. Por seguridad, espera 15 minutos antes de intentar otra vez.",
        )

    trabajador = TRABAJADORES.get(cedula)
    if trabajador is None or not trabajador.get("activo", True) or not hmac.compare_digest(
            trabajador["pin_hash"], _hash_pin(payload.pin.strip(), trabajador["sal"])):
        _INTENTOS_PIN[cedula] = intentos + [ahora]
        sec.registrar_evento_blindado({
            "evento": "ACCESO_RECHAZADO",
            "cedula": cedula,
            "app": rol,
            "ip": ip,
            "intentos": len(intentos) + 1,
        })
        sec.alertas_seguridad.append({
            "severity": "ALTA" if len(intentos) + 1 >= 3 else "MEDIA",
            "reason": f"PIN incorrecto en la app {rol} para la cédula {cedula}.",
            "timestamp": datetime.utcnow().isoformat(),
        })
        raise HTTPException(status_code=401, detail="Cédula o PIN incorrecto.")

    if rol not in CARGOS[trabajador["cargo"]]["apps"]:
        raise HTTPException(
            status_code=403,
            detail=f"Tu cargo ({CARGOS[trabajador['cargo']]['etiqueta']}) no tiene acceso a esta app.",
        )

    _INTENTOS_PIN[cedula] = []
    trabajador["ultima_sesion"] = datetime.utcnow().isoformat()
    trabajador["ultima_ip"] = ip
    sec.registrar_evento_blindado({
        "evento": "SESION_ABIERTA",
        "trabajador": trabajador["nombre"],
        "cedula": cedula,
        "cargo": trabajador["cargo"],
        "app": rol,
        "ip": ip,
    })
    return {
        "sesion": _firmar_sesion(cedula, rol),
        "trabajador": _trabajador_publico(trabajador),
        "permisos": _permisos(trabajador),
        "vence_en_horas": 12,
    }


@app.get("/api/v1/alpez/sesion")
def ver_sesion(request: Request):
    token = _cabecera_alpes(request, "sesion")
    if not token:
        return {"activa": False, "trabajador": None, "permisos": _permisos(None)}
    trabajador = _validar_sesion(token)
    return {"activa": True, "trabajador": _trabajador_publico(trabajador), "permisos": _permisos(trabajador)}


@app.get("/api/v1/alpez/trabajadores")
def listar_trabajadores():
    """Personal con su actividad: la gerencia ve quién tocó precios y cuántas alertas lleva."""
    return {
        "trabajadores": sorted(
            (_trabajador_publico(t) for t in TRABAJADORES.values()),
            key=lambda t: (t["cargo"], t["nombre"]),
        ),
        "cargos": [{"codigo": k, **v} for k, v in CARGOS.items()],
        "clave_configurada": bool(_clave_gerencia()),
        "reglas_precio": {
            "variacion_alerta_pct": VARIACION_ALERTA_PCT,
            "cambios_en_ventana": MAX_CAMBIOS_PRECIO_VENTANA,
            "ventana_seg": VENTANA_PRECIOS_SEG,
            "pin_fallos_para_bloqueo": MAX_PIN_FALLOS,
            "bloqueo_seg": BLOQUEO_PIN_SEG,
        },
    }


@app.post("/api/v1/alpez/trabajadores")
def guardar_trabajador(payload: TrabajadorIn, request: Request):
    """Alta o cambio de personal. Exige la clave de gerencia: sin ella no se toca el registro."""
    _exigir_clave_gerencia(request)
    try:
        ficha = _ficha_trabajador(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    existente = TRABAJADORES.get(ficha["cedula"])
    if existente:
        ficha.update({
            "creado_en": existente.get("creado_en", ficha["creado_en"]),
            "cambios_precio": existente.get("cambios_precio", 0),
            "alertas": existente.get("alertas", 0),
            "ultima_sesion": existente.get("ultima_sesion", ""),
            "ultima_ip": existente.get("ultima_ip", ""),
        })
    TRABAJADORES[ficha["cedula"]] = ficha
    sec.registrar_evento_blindado({
        "evento": "PERSONAL_GUARDADO",
        "cedula": ficha["cedula"],
        "nombre": ficha["nombre"],
        "cargo": ficha["cargo"],
        "activo": ficha["activo"],
    })
    return {"status": "TRABAJADOR_GUARDADO", "trabajador": _trabajador_publico(ficha)}


@app.delete("/api/v1/alpez/trabajadores/{cedula}")
def dar_baja_trabajador(cedula: str, request: Request):
    """Baja de personal: deja de poder entrar y sus cambios viejos siguen en la auditoría."""
    _exigir_clave_gerencia(request)
    documento = _normalizar_documento("CEDULA", cedula)["documento"]
    ficha = TRABAJADORES.pop(documento, None)
    if ficha is None:
        raise HTTPException(status_code=404, detail="Ese trabajador no está registrado.")
    ficha["activo"] = False
    sec.registrar_evento_blindado({
        "evento": "PERSONAL_BAJA",
        "cedula": documento,
        "nombre": ficha["nombre"],
        "cargo": ficha["cargo"],
        "cambios_precio": ficha.get("cambios_precio", 0),
    })
    return {"status": "TRABAJADOR_DADO_DE_BAJA", "trabajador": _trabajador_publico(ficha)}


@app.get("/api/v1/alpez/auditoria/precios")
def auditoria_precios():
    """Cambios de costo con nombre y cédula de quien los hizo, más las alertas."""
    por_trabajador = {}
    for cambio in AUDITORIA_PRECIOS:
        fila = por_trabajador.setdefault(cambio["cedula"], {
            "cedula": cambio["cedula"],
            "trabajador": cambio["trabajador"],
            "cargo": cambio["cargo"],
            "cambios": 0,
            "alertas": 0,
            "mayor_variacion_pct": 0.0,
            "ultimo_cambio": "",
        })
        fila["cambios"] += 1
        fila["alertas"] += len(cambio["alertas"])
        fila["mayor_variacion_pct"] = max(fila["mayor_variacion_pct"], abs(cambio["variacion_pct"]))
        fila["ultimo_cambio"] = cambio["cuando"]
    return {
        "cambios": [{k: v for k, v in c.items() if k != "_marca"} for c in reversed(AUDITORIA_PRECIOS[-60:])],
        "por_trabajador": sorted(por_trabajador.values(), key=lambda f: f["alertas"], reverse=True),
        "alertas": sec.alertas_seguridad[-30:],
        "reglas": {
            "variacion_alerta_pct": VARIACION_ALERTA_PCT,
            "cambios_en_ventana": MAX_CAMBIOS_PRECIO_VENTANA,
            "ventana_seg": VENTANA_PRECIOS_SEG,
        },
    }


@app.get("/api/v1/alpez/seguridad")
def estado_seguridad():
    """Lo que el sistema sí controla, sin promesas de marketing."""
    integridad = sec.verificar_integridad_total()
    return {
        "integridad": integridad,
        "bloques": len(sec.chain),
        "alertas": sec.alertas_seguridad[-15:],
        "controles": [
            "Cada trabajador entra con cédula y PIN; el PIN se guarda con sal y SHA-256, nunca en claro.",
            "La sesión va firmada con HMAC-SHA256 y vence a las 12 horas; otra app o otro rol no la aceptan.",
            f"{MAX_PIN_FALLOS} PIN incorrectos bloquean la cédula {BLOQUEO_PIN_SEG // 60} minutos.",
            "Solo gerencia y administración cambian costos; los demás cargos reciben 403 y queda el intento en la bitácora.",
            "Cada cambio de precio queda encadenado en la bitácora SHA-256 con nombre, cédula, cargo, IP y variación.",
            f"Alertas automáticas por baja de precio, variación mayor al {VARIACION_ALERTA_PCT:.0f}% o ráfaga de cambios.",
            "Cabeceras anti clickjacking y anti sniffing en todas las respuestas; las API no se cachean.",
            "Límite de pedidos y de intentos de sesión por IP para frenar fuerza bruta y pedidos masivos.",
        ],
        "limites_conocidos": [
            "El panel de gerencia no pide clave para ver y muestra nombres y cédulas del personal: "
            "protégelo con red privada o proxy con login.",
            "El límite por IP vive en memoria del proceso; con varios procesos cada uno cuenta aparte.",
        ],
    }


# --- Cajas registradoras: el agente de cada caja se identifica con su propio token ---
CAJAS_AGENTE: Dict[str, Dict[str, Any]] = {}
AUDITORIA_CAJAS: List[Dict[str, Any]] = []
LATIDO_TOLERANCIA_SEG = 180
VENTA_DIFERIDA_ALERTA_SEG = 900
TOLERANCIA_PRECIO_PCT = 0.5
MAX_VENTAS_POR_LOTE = 200


class CajaIn(BaseModel):
    register_id: str
    nombre: str
    tienda: str
    cajero: str = ""


class LatidoIn(BaseModel):
    version: str = ""
    equipo: str = ""
    pendientes: int = 0


class VentaCajaIn(BaseModel):
    venta_id: str
    fecha: str = ""
    cajero_cedula: str = ""
    items: List[Dict[str, Any]] = []
    total_usd: float = 0.0
    metodo_pago: str = "EFECTIVO"
    banco_codigo: str = ""
    referencia: str = ""
    numero_factura: str = ""
    numero_control: str = ""
    anulada: bool = False


class LoteVentasIn(BaseModel):
    ventas: List[VentaCajaIn] = []


class EventoCajaIn(BaseModel):
    tipo: str
    detalle: str = ""
    cuando: str = ""


class LoteEventosIn(BaseModel):
    eventos: List[EventoCajaIn] = []


def _hash_token_caja(token: str, sal: str) -> str:
    return hashlib.sha256(f"{sal}{token}".encode("utf-8")).hexdigest()


def _caja_publica(caja: Dict[str, Any]) -> Dict[str, Any]:
    ultimo = caja.get("ultimo_latido") or 0
    seg = int(time.time() - ultimo) if ultimo else None
    return {
        "register_id": caja["register_id"],
        "nombre": caja["nombre"],
        "tienda": caja["tienda"],
        "cajero": caja.get("cajero", ""),
        "activo": caja.get("activo", True),
        "creado_en": caja.get("creado_en", ""),
        "ultimo_latido": datetime.utcfromtimestamp(ultimo).isoformat() if ultimo else "",
        "seg_sin_latido": seg,
        "conectada": seg is not None and seg <= LATIDO_TOLERANCIA_SEG,
        "ip": caja.get("ip", ""),
        "version": caja.get("version", ""),
        "equipo": caja.get("equipo", ""),
        "pendientes": caja.get("pendientes", 0),
        "ventas": caja.get("ventas", 0),
        "monto_usd": round(caja.get("monto_usd", 0.0), 2),
        "alertas": caja.get("alertas", 0),
    }


def _exigir_caja(request: Request) -> Dict[str, Any]:
    """Cada caja trae su token; sin él no manda ventas ni recibe precios."""
    token = _cabecera_alpes(request, "caja-token")
    if not token:
        raise HTTPException(401, "Falta el token de la caja.")
    for caja in CAJAS_AGENTE.values():
        if not caja.get("activo", True):
            continue
        if hmac.compare_digest(caja["token_hash"], _hash_token_caja(token, caja["sal"])):
            caja["ip"] = request.client.host if request.client else ""
            return caja
    raise HTTPException(401, "Token de caja no válido o caja dada de baja.")


def _alerta_caja(caja: Dict[str, Any], tipo: str, severidad: str, detalle: str,
                 datos: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    alerta = {
        "tipo": tipo,
        "severidad": severidad,
        "detalle": detalle,
        "caja": caja.get("register_id", ""),
        "tienda": caja.get("tienda", ""),
        "cuando": datetime.utcnow().isoformat(),
        **(datos or {}),
    }
    AUDITORIA_CAJAS.append(alerta)
    del AUDITORIA_CAJAS[:-400]
    caja["alertas"] = caja.get("alertas", 0) + 1
    sec.alertas_seguridad.append({
        "severity": severidad,
        "reason": f"{detalle} Caja {caja.get('register_id','')} ({caja.get('tienda','')}).",
        "timestamp": alerta["cuando"],
    })
    return alerta


METODOS_CAJA_ALIAS = {
    "EFECTIVO": "EFECTIVO_DIVISAS_USD",
    "EFECTIVO_USD": "EFECTIVO_DIVISAS_USD",
    "EFECTIVO_BS": "EFECTIVO_BOLIVARES_VES",
    "EFECTIVO_VES": "EFECTIVO_BOLIVARES_VES",
    "PAGO_MOVIL": "PAGO_MOVIL_INTERBANCARIO",
    "PAGO_MOVIL_INTERBANCARIO": "PAGO_MOVIL_INTERBANCARIO",
    "TRANSFERENCIA": "TRANSFERENCIA_MISMO_BANCO",
    "TRANSFERENCIA_MISMO_BANCO": "TRANSFERENCIA_MISMO_BANCO",
    "PUNTO": "PUNTO_VENTA_DEBITO_CREDITO",
    "PUNTO_DE_VENTA": "PUNTO_VENTA_DEBITO_CREDITO",
    "PUNTO_VENTA_DEBITO_CREDITO": "PUNTO_VENTA_DEBITO_CREDITO",
    "BIOPAGO": "BIOPAGO_BDV",
    "BIOPAGO_BDV": "BIOPAGO_BDV",
    "ZELLE": "ZELLE_USD",
    "ZELLE_USD": "ZELLE_USD",
    "USDT": "USDT_BINANCE",
    "USDT_BINANCE": "USDT_BINANCE",
}


def _metodo_caja(valor: str) -> str:
    """La caja escribe el método como lo dice el cajero; el sistema usa su catálogo."""
    clave = str(valor or "").strip().upper().replace(" ", "_").replace("-", "_")
    return METODOS_CAJA_ALIAS.get(clave, clave)


def _precios_para_caja() -> List[Dict[str, Any]]:
    """Lista mínima que necesita la caja: qué vende, a cuánto y en qué presentación."""
    precios = []
    for sku, data in nob.inventario_nob.items():
        if not data.get("publicado", True):
            continue
        unidades = data["unidades_bulto"]
        precios.append({
            "sku": sku,
            "nombre": data["nombre"],
            "barcode": data["nob_code"],
            "unidades_bulto": unidades,
            "precio_bulto": round(data["costo"] * tienda_agent.MARGEN_DETAL, 2),
            "precio_unidad": round(data["costo"] * tienda_agent.MARGEN_DETAL / unidades, 2),
        })
    precios.sort(key=lambda p: p["sku"])
    return precios


def _firmar_precios(precios: List[Dict[str, Any]], caja: Dict[str, Any]) -> Dict[str, Any]:
    """La caja verifica esta firma con su propio secreto: si alguien cambia un precio, se nota."""
    cuerpo = json.dumps(precios, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    clave = caja["secreto_precios"].encode("utf-8")
    firma = hmac.new(clave, cuerpo.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "precios": precios,
        "firma": firma,
        "algoritmo": "HMAC-SHA256",
        "emitido": datetime.utcnow().isoformat(),
        "tasa_ves": nob.tasa_bcv_operativa,
    }


@app.get("/api/v1/alpez/cajas")
def listar_cajas():
    """Estado de cada caja: si está conectada, cuántas ventas lleva y qué alertas tiene."""
    cajas = [_caja_publica(c) for c in CAJAS_AGENTE.values()]
    cajas.sort(key=lambda c: (c["tienda"], c["register_id"]))
    return {
        "cajas": cajas,
        "tolerancia_latido_seg": LATIDO_TOLERANCIA_SEG,
        "alertas": AUDITORIA_CAJAS[-40:],
        "descarga_agente": os.environ.get(
            "ALPEZ_CAJA_DESCARGA",
            "https://github.com/travelelidep/Alpez/releases/latest/download/AlpezCaja.exe",
        ),
        "descarga_paquete": "/api/v1/alpez/cajas/agente/paquete.zip",
    }


@app.post("/api/v1/alpez/cajas")
def alta_caja(payload: CajaIn, request: Request):
    """Da de alta una caja y entrega su token una sola vez. Solo con la clave de gerencia."""
    _exigir_clave_gerencia(request)
    register_id = payload.register_id.strip().upper()
    if not re.match(r"^[A-Z0-9\-]{4,40}$", register_id):
        raise HTTPException(400, "Código de caja inválido: usa letras, números y guiones (4 a 40).")
    if register_id in CAJAS_AGENTE and CAJAS_AGENTE[register_id].get("activo", True):
        raise HTTPException(409, "Esa caja ya existe. Pide un token nuevo si el anterior se perdió.")
    token = secrets.token_urlsafe(32)
    secreto_precios = secrets.token_hex(32)
    sal = secrets.token_hex(8)
    CAJAS_AGENTE[register_id] = {
        "register_id": register_id,
        "nombre": payload.nombre.strip()[:60],
        "tienda": payload.tienda.strip()[:60],
        "cajero": payload.cajero.strip()[:60],
        "sal": sal,
        "token_hash": _hash_token_caja(token, sal),
        "secreto_precios": secreto_precios,
        "activo": True,
        "creado_en": datetime.utcnow().isoformat(),
        "ultimo_latido": 0,
        "ip": "",
        "version": "",
        "equipo": "",
        "pendientes": 0,
        "ventas": 0,
        "monto_usd": 0.0,
        "alertas": 0,
        "facturas": [],
    }
    # La caja también existe para el arqueo, así sus movimientos caen en el mismo sitio.
    caja_agent.cajas[register_id] = {
        "tienda": payload.tienda.strip() or "Sin tienda",
        "cajero": payload.cajero.strip() or payload.nombre.strip() or "Caja",
        "estado": "ABIERTA",
        "saldo_usd": 0.0,
        "saldo_ves": 0.0,
        "entradas_usd": 0.0,
        "salidas_usd": 0.0,
    }
    sec.registrar_evento_blindado({
        "evento": "CAJA_REGISTRADA",
        "register_id": register_id,
        "tienda": payload.tienda.strip(),
        "nombre": payload.nombre.strip(),
        "ip": request.client.host if request.client else "",
    })
    return {
        "status": "CAJA_REGISTRADA",
        "caja": _caja_publica(CAJAS_AGENTE[register_id]),
        "token": token,
        "secreto_precios": secreto_precios,
        "aviso": "Copia token y secreto_precios en alpez_caja.config.json: no se vuelven a mostrar.",
    }


@app.post("/api/v1/alpez/cajas/{register_id}/token")
def renovar_token_caja(register_id: str, request: Request):
    """Si el token se filtró o se perdió el pendrive, se rota sin perder el historial."""
    _exigir_clave_gerencia(request)
    caja = CAJAS_AGENTE.get(register_id.upper())
    if not caja:
        raise HTTPException(404, "Caja no registrada.")
    token = secrets.token_urlsafe(32)
    caja["sal"] = secrets.token_hex(8)
    caja["token_hash"] = _hash_token_caja(token, caja["sal"])
    caja["secreto_precios"] = secrets.token_hex(32)
    caja["activo"] = True
    sec.registrar_evento_blindado({"evento": "TOKEN_CAJA_ROTADO", "register_id": caja["register_id"]})
    return {
        "status": "TOKEN_ROTADO",
        "register_id": caja["register_id"],
        "token": token,
        "secreto_precios": caja["secreto_precios"],
    }


@app.delete("/api/v1/alpez/cajas/{register_id}")
def baja_caja(register_id: str, request: Request):
    _exigir_clave_gerencia(request)
    caja = CAJAS_AGENTE.get(register_id.upper())
    if not caja:
        raise HTTPException(404, "Caja no registrada.")
    caja["activo"] = False
    sec.registrar_evento_blindado({"evento": "CAJA_DADA_DE_BAJA", "register_id": caja["register_id"]})
    return {"status": "CAJA_DADA_DE_BAJA", "register_id": caja["register_id"]}


@app.post("/api/v1/alpez/cajas/latido")
def latido_caja(payload: LatidoIn, request: Request):
    """El agente avisa que está vivo y se lleva los precios firmados del día."""
    caja = _exigir_caja(request)
    antes = caja.get("ultimo_latido") or 0
    ahora = time.time()
    if antes and ahora - antes > VENTA_DIFERIDA_ALERTA_SEG:
        _alerta_caja(caja, "CAJA_ESTUVO_DESCONECTADA", "MEDIA",
                     f"La caja estuvo {int((ahora - antes) // 60)} minutos sin reportar.",
                     {"minutos": int((ahora - antes) // 60)})
    caja["ultimo_latido"] = ahora
    caja["version"] = payload.version[:20]
    caja["equipo"] = payload.equipo[:80]
    caja["pendientes"] = max(0, min(payload.pendientes, 100000))
    return {
        "status": "LATIDO_OK",
        "caja": _caja_publica(caja),
        "hora_servidor": datetime.utcnow().isoformat(),
        **(_firmar_precios(_precios_para_caja(), caja)),
    }


@app.post("/api/v1/alpez/cajas/ventas")
def ventas_de_caja(payload: LoteVentasIn, request: Request):
    """Recibe las ventas cobradas en la caja, aunque hayan llegado tarde por falta de internet."""
    caja = _exigir_caja(request)
    if len(payload.ventas) > MAX_VENTAS_POR_LOTE:
        raise HTTPException(413, f"Máximo {MAX_VENTAS_POR_LOTE} ventas por lote.")
    precios = {p["sku"]: p for p in _precios_para_caja()}
    ahora = time.time()
    resultados = []
    for venta in payload.ventas:
        if venta.venta_id in caja.setdefault("ventas_ids", []):
            resultados.append({"venta_id": venta.venta_id, "status": "YA_REGISTRADA"})
            continue
        total_servidor = 0.0
        descuadre = 0.0
        detalle = []
        for item in venta.items:
            sku = str(item.get("sku", "")).upper()
            cantidad = int(item.get("cantidad", 0) or 0)
            precio_caja = float(item.get("precio_usd", 0) or 0)
            producto = precios.get(sku)
            if not producto or cantidad <= 0:
                continue
            referencia = producto["precio_unidad"] if cantidad < producto["unidades_bulto"] else producto["precio_bulto"]
            total_servidor += referencia * cantidad
            if precio_caja and abs(precio_caja - referencia) / referencia * 100 > TOLERANCIA_PRECIO_PCT:
                descuadre += (precio_caja - referencia) * cantidad
                detalle.append(f"{sku}: caja ${precio_caja:.2f} vs lista ${referencia:.2f}")
        if detalle:
            _alerta_caja(caja, "PRECIO_FUERA_DE_LISTA", "ALTA",
                         f"Venta {venta.venta_id} con precio distinto al de la lista.",
                         {"venta_id": venta.venta_id, "detalle": detalle[:5],
                          "descuadre_usd": round(descuadre, 2)})
        if venta.numero_factura:
            if venta.numero_factura in caja["facturas"]:
                _alerta_caja(caja, "FACTURA_FISCAL_REPETIDA", "CRITICA",
                             f"El número de factura {venta.numero_factura} ya estaba registrado.",
                             {"venta_id": venta.venta_id, "factura": venta.numero_factura})
            else:
                caja["facturas"].append(venta.numero_factura)
                del caja["facturas"][:-500]
        if venta.fecha:
            try:
                cuando = datetime.fromisoformat(venta.fecha.replace("Z", ""))
                retraso = (datetime.utcnow() - cuando).total_seconds()
            except ValueError:
                retraso = 0
            if retraso > VENTA_DIFERIDA_ALERTA_SEG:
                _alerta_caja(caja, "VENTA_DIFERIDA", "MEDIA",
                             f"Venta {venta.venta_id} llegó {int(retraso // 60)} minutos después de cobrada.",
                             {"venta_id": venta.venta_id, "minutos": int(retraso // 60)})
        monto = round(float(venta.total_usd or total_servidor), 2)
        if not venta.anulada:
            caja["ventas"] = caja.get("ventas", 0) + 1
            caja["monto_usd"] = round(caja.get("monto_usd", 0.0) + monto, 2)
            resultado_caja = caja_agent.registrar_movimiento_caja(
                caja["register_id"], "IN", _metodo_caja(venta.metodo_pago),
                venta.banco_codigo, venta.referencia or venta.venta_id,
                monto, nob.tasa_bcv_operativa,
                f"Venta caja {venta.numero_factura or venta.venta_id}",
            )
        else:
            resultado_caja = {"status": "ANULADA"}
            _alerta_caja(caja, "VENTA_ANULADA", "MEDIA",
                         f"La caja reportó la anulación de la venta {venta.venta_id}.",
                         {"venta_id": venta.venta_id})
        caja.setdefault("ventas_ids", []).append(venta.venta_id)
        del caja["ventas_ids"][:-2000]
        sec.registrar_evento_blindado({
            "evento": "VENTA_CAJA",
            "register_id": caja["register_id"],
            "venta_id": venta.venta_id,
            "total_usd": monto,
            "numero_factura": venta.numero_factura,
            "numero_control": venta.numero_control,
            "metodo_pago": venta.metodo_pago,
            "descuadre_usd": round(descuadre, 2),
            "recibida": datetime.utcnow().isoformat(),
        })
        resultados.append({
            "venta_id": venta.venta_id,
            "status": resultado_caja.get("status", "REGISTRADA"),
            "total_usd": monto,
            "total_lista_usd": round(total_servidor, 2),
            "descuadre_usd": round(descuadre, 2),
        })
    caja["ultimo_latido"] = ahora
    return {"status": "LOTE_PROCESADO", "resultados": resultados, "caja": _caja_publica(caja)}


@app.post("/api/v1/alpez/cajas/eventos")
def eventos_de_caja(payload: LoteEventosIn, request: Request):
    """Lo que pasa en el mostrador y no es una venta: gaveta, anulaciones, descuentos."""
    caja = _exigir_caja(request)
    tipos = {
        "GAVETA_SIN_VENTA": ("ALTA", "Abrieron la gaveta sin una venta que lo justifique."),
        "ANULACION": ("ALTA", "Anularon una venta después de cobrarla."),
        "DESCUENTO": ("MEDIA", "Aplicaron un descuento que no viene de la lista."),
        "SIN_INTERNET": ("BAJA", "La caja perdió internet y siguió vendiendo en cola."),
        "CAMBIO_PRECIO_LOCAL": ("CRITICA", "Cambiaron un precio en la caja sin pasar por gerencia."),
        "ERROR_IMPRESORA": ("MEDIA", "La impresora fiscal falló."),
    }
    registrados = []
    for evento in payload.eventos[:100]:
        severidad, texto = tipos.get(evento.tipo, ("MEDIA", "Evento reportado por la caja."))
        registrados.append(_alerta_caja(
            caja, evento.tipo, severidad,
            f"{texto} {evento.detalle}"[:300],
            {"cuando_caja": evento.cuando},
        ))
    return {"status": "EVENTOS_REGISTRADOS", "total": len(registrados), "eventos": registrados}


@app.get("/api/v1/alpez/cajas/precios")
def precios_de_caja(request: Request):
    """Lista de precios firmada. La caja la cachea para seguir vendiendo sin internet."""
    _exigir_caja(request)
    return _firmar_precios(_precios_para_caja(), _exigir_caja(request))


AGENTE_CAJA_DIR = Path(__file__).resolve().parent / "caja_agent"


@app.get("/api/v1/alpez/cajas/agente/paquete.zip")
def descargar_agente_caja():
    """Paquete listo para la PC del mostrador, servido por la propia app."""
    if not AGENTE_CAJA_DIR.exists():
        raise HTTPException(404, "El agente no está disponible en este servidor.")
    piezas = [
        "alpez_caja_agente.py", "alpez_caja_fuentes.py", "alpez_marcas_fiscales.json",
        "alpez_caja_config.ejemplo.json", "puente_ejemplo.py", "LEEME.md",
        "arrancar_caja.bat", "arrancar_caja.sh", "construir_exe.bat",
    ]
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w", zipfile.ZIP_DEFLATED) as paquete:
        for nombre in piezas:
            ruta = AGENTE_CAJA_DIR / nombre
            if ruta.exists():
                paquete.write(ruta, arcname=f"AlpezCaja/{nombre}")
    return Response(
        content=memoria.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="AlpezCaja-portable.zip"'},
    )


@app.get("/api/v1/alpez/cajas/auditoria")
def auditoria_de_cajas():
    return {
        "cajas": [_caja_publica(c) for c in CAJAS_AGENTE.values()],
        "alertas": AUDITORIA_CAJAS[-60:],
        "reglas": {
            "tolerancia_latido_seg": LATIDO_TOLERANCIA_SEG,
            "venta_diferida_alerta_seg": VENTA_DIFERIDA_ALERTA_SEG,
            "tolerancia_precio_pct": TOLERANCIA_PRECIO_PCT,
        },
    }


@app.post("/api/v1/alpez/tienda/clientes")
def registrar_tienda(payload: ClienteTiendaIn, request: Request):
    """Registro de la tienda que compra: RIF o cédula, nombre, teléfono y dirección."""
    ip = request.client.host if request.client else "desconocida"
    ahora = time.time()
    recientes = [t for t in _LIMITE_REGISTROS.get(ip, []) if ahora - t < VENTANA_LIMITE_SEG]
    if len(recientes) >= MAX_REGISTROS_POR_IP:
        raise HTTPException(status_code=429, detail="Demasiados registros desde este dispositivo. Intenta más tarde.")

    doc = _normalizar_documento(payload.tipo_documento, payload.documento)
    nombre_tienda = " ".join(payload.nombre_tienda.split())
    if len(nombre_tienda) < 3:
        raise HTTPException(status_code=422, detail="Escribe el nombre de la tienda.")
    telefono = "".join(c for c in payload.telefono if c.isdigit())
    if len(telefono) < 10:
        raise HTTPException(status_code=422, detail="Escribe un teléfono válido con código de área.")
    direccion = " ".join(payload.direccion.split())
    if len(direccion) < 8:
        raise HTTPException(status_code=422, detail="Escribe la dirección donde llevamos la mercancía.")
    zona = ZONAS_CONSUMIDOR.get(payload.zone)
    if zona is None:
        raise HTTPException(status_code=422, detail="Zona de entrega no cubierta.")

    existente = next(
        (c for c in CLIENTES_TIENDA.values() if c["documento"] == doc["documento"]), None)
    if existente is not None and existente["telefono"] != telefono:
        raise HTTPException(
            status_code=409,
            detail="Ese documento ya está registrado con otro teléfono. Escríbenos para corregirlo.",
        )

    campos = {
        "tipo_documento": doc["tipo_documento"],
        "documento": doc["documento"],
        "nombre_tienda": nombre_tienda,
        "telefono": telefono,
        "direccion": direccion,
        "zone": payload.zone,
        "route_id": zona["route_id"],
        "zona": zona["label"],
        "contacto": " ".join(payload.contacto.split()),
    }
    if existente is None:
        registro = {
            "cliente_id": f"TIENDA-{uuid.uuid4().hex[:6].upper()}",
            **campos,
            "pedidos": 0,
            "creado_en": datetime.utcnow().isoformat(),
        }
    else:
        registro = existente
        registro.update(campos)
    registro["actualizado_en"] = datetime.utcnow().isoformat()
    CLIENTES_TIENDA[registro["cliente_id"]] = registro
    _LIMITE_REGISTROS[ip] = recientes + [ahora]

    return {
        "status": "TIENDA_REGISTRADA",
        "actualizado": existente is not None,
        "cliente": registro,
        "mensaje": f"Listo, {registro['nombre_tienda']}. Tus pedidos llegarán a {registro['direccion']}.",
    }


@app.get("/api/v1/alpez/tienda/clientes/{cliente_id}")
def consultar_tienda(cliente_id: str, phone: str = ""):
    """Consulta los datos de la tienda: exige el teléfono registrado, como el rastreo."""
    cliente = CLIENTES_TIENDA.get(cliente_id.strip().upper())
    if cliente is None or "".join(c for c in phone if c.isdigit()) != cliente["telefono"]:
        raise HTTPException(status_code=404, detail="No encontramos esa tienda con ese teléfono.")
    return {"cliente": cliente}


@app.post("/api/v1/alpez/tienda/orders")
def consumer_create_order(payload: TiendaOrderIn, request: Request):
    repetido = _pedido_idempotente(payload.idempotency_key.strip())
    if repetido is not None:
        return {
            "status": "PEDIDO_RECIBIDO",
            "order_id": repetido["order_id"],
            "nob_factura": repetido.get("nob_doc_number") or repetido.get("nob_factura"),
            "total_usd": repetido.get("subtotal_usd", repetido.get("monto_usd")),
            "total_ves": repetido.get("total_ves", 0),
            "estado": "RECIBIDO_EN_ALMACEN",
            "repetido": True,
        }

    ip = request.client.host if request.client else "desconocida"
    ahora = time.time()
    recientes = [t for t in _LIMITE_PEDIDOS.get(ip, []) if ahora - t < VENTANA_LIMITE_SEG]
    if len(recientes) >= MAX_PEDIDOS_POR_IP:
        raise HTTPException(status_code=429, detail="Demasiados pedidos desde este dispositivo. Intenta más tarde.")
    _LIMITE_PEDIDOS[ip] = recientes

    cliente = CLIENTES_TIENDA.get(payload.cliente_id.strip().upper())
    if cliente is None:
        raise HTTPException(
            status_code=422,
            detail="Registra primero tu tienda: RIF o cédula, nombre, teléfono y dirección.",
        )
    telefono_payload = "".join(c for c in payload.customer_phone if c.isdigit())
    if telefono_payload and telefono_payload != cliente["telefono"]:
        raise HTTPException(status_code=403, detail="El teléfono no coincide con la tienda registrada.")

    nombre = payload.customer_name.strip() or cliente.get("contacto") or cliente["nombre_tienda"]
    telefono = cliente["telefono"]
    direccion = cliente["direccion"]
    referido = referidos_agent.resolver(payload.referral_code)
    zona = ZONAS_CONSUMIDOR.get(cliente["zone"])
    if zona is None:
        raise HTTPException(status_code=422, detail="La tienda registrada no tiene una zona cubierta.")
    if payload.payment_method not in METODOS_PAGO_VZLA:
        raise HTTPException(status_code=422, detail="Método de pago no soportado.")

    ref = payload.pay_ref.strip()
    if not _paga_al_recibir(payload.payment_method) and len(ref) < 4:
        raise HTTPException(status_code=422, detail="Falta el número de referencia del pago.")
    if _referencia_repetida(payload.bank_code, ref):
        raise HTTPException(status_code=409, detail=f"La referencia {ref} ya fue usada en otro pedido.")

    preciado = tienda_agent.preciar_pedido(nob, [i.model_dump() for i in payload.items])
    if not preciado["ok"]:
        raise HTTPException(status_code=400, detail=preciado["reason"])
    if preciado["subtotal_usd"] < tienda_agent.MIN_ORDER_USD:
        faltante = round(tienda_agent.MIN_ORDER_USD - preciado["subtotal_usd"], 2)
        raise HTTPException(
            status_code=400,
            detail=f"El mínimo de la tienda es ${tienda_agent.MIN_ORDER_USD:.2f}. Agrega ${faltante:.2f} más.",
        )

    order_id = f"WEB-{uuid.uuid4().hex[:6].upper()}"
    pedido = {
        "order_id": order_id,
        "channel": "TIENDA_EN_LINEA",
        "route_id": zona["route_id"],
        "customer_name": nombre,
        "customer_phone": telefono,
        "customer_address": direccion,
        "cliente_id": cliente["cliente_id"],
        "nombre_tienda": cliente["nombre_tienda"],
        "tipo_documento": cliente["tipo_documento"],
        "cliente_documento": cliente["documento"],
        "payment_method": payload.payment_method,
        "bank_code": payload.bank_code,
        "pay_ref": ref,
        "nota_cliente": payload.note.strip()[:200],
        "subtotal_usd": preciado["subtotal_usd"],
        "total_ves": round(preciado["subtotal_usd"] * nob.tasa_bcv_operativa, 2),
        "total_weight_kg": preciado["peso_kg"],
        "items": preciado["items"],
        "created_at": datetime.utcnow().isoformat(),
        "idempotency_key": payload.idempotency_key.strip(),
        "geo_destino": {"lat": payload.geo.lat, "lon": payload.geo.lon} if payload.geo else None,
        "referral_code": referido["codigo"] if referido else "",
        "referral_nombre": referido["nombre"] if referido else "",
        "estado_cobro": "PENDIENTE_VERIFICACION",
    }

    sync_res = nob.sync_to_nob("SALES_ORDER", {
        "order_id": order_id,
        "canal": "TIENDA_EN_LINEA",
        "total_usd": pedido["subtotal_usd"],
    })
    pedido["nob_doc_number"] = sync_res["nob_doc_number"]
    tienda_agent.reservar_stock(nob, preciado["items"])
    APPROVED_DISPATCH_QUEUE.append(pedido)
    cliente["pedidos"] = cliente.get("pedidos", 0) + 1
    _LIMITE_PEDIDOS[ip] = recientes + [ahora]

    return {
        "status": "PEDIDO_RECIBIDO",
        "order_id": order_id,
        "nob_factura": pedido["nob_doc_number"],
        "total_usd": pedido["subtotal_usd"],
        "total_ves": pedido["total_ves"],
        "estado": "RECIBIDO_EN_ALMACEN",
        "zona": zona["label"],
        "tienda": cliente["nombre_tienda"],
        "mensaje": f"Verificamos tu pago y despachamos a {cliente['nombre_tienda']} hoy.",
    }


@app.get("/api/v1/alpez/tienda/orders/{order_id}")
def consumer_track_order(order_id: str, phone: str = ""):
    tel = "".join(c for c in phone if c.isdigit())
    pedido, estado = _pedido_por_id(order_id.strip().upper())
    if pedido is None:
        raise HTTPException(status_code=404, detail="No encontramos ese pedido. Revisa el número.")
    telefono_guardado = "".join(c for c in pedido.get("customer_phone") or pedido.get("telefono", "") if c.isdigit())
    if tel[-10:] != telefono_guardado[-10:]:
        raise HTTPException(status_code=403, detail="El teléfono no coincide con el del pedido.")

    pasos = [
        {"paso": "Pedido recibido", "hecho": True},
        {"paso": "Pago verificado", "hecho": estado in ("EN_RUTA_DE_ENTREGA", "ENTREGADO")},
        {"paso": "En ruta de entrega", "hecho": estado in ("EN_RUTA_DE_ENTREGA", "ENTREGADO")},
        {"paso": "Entregado", "hecho": estado == "ENTREGADO"},
    ]
    return {
        "order_id": pedido["order_id"],
        "estado": estado,
        "pasos": pasos,
        "tienda": pedido.get("nombre_tienda") or pedido.get("customer_name") or pedido.get("cliente"),
        "cliente": pedido.get("customer_name") or pedido.get("cliente"),
        "direccion": pedido.get("customer_address") or pedido.get("direccion"),
        "total_usd": pedido.get("subtotal_usd", pedido.get("monto_usd")),
        "items": [
            {
                "sku": item.get("sku"),
                "qty": item.get("qty"),
                "unit_price_usd": item.get("unit_price_usd"),
                "line_total_usd": item.get("line_total_usd"),
            }
            for item in pedido.get("items", [])
        ],
        "nob_factura": pedido.get("nob_doc_number") or pedido.get("nob_factura"),
        "seguimiento": _seguimiento_cliente(pedido),
    }


def _seguimiento_cliente(pedido: dict) -> dict:
    """Lo que el comprador puede ver del camión: quién lleva el pedido y por dónde va."""
    manifest = _manifiesto_del_pedido(pedido)
    if manifest is None:
        return {"asignado": False, "detalle": "En almacén, aún sin camión asignado."}
    estado = rastreo_agent.estado(POSICIONES, manifest["manifest_id"], pedido.get("geo_destino"))
    if estado.get("disponible"):
        estado["mapa"] = _mapa_embed(estado["lat"], estado["lon"])
    return {
        "asignado": True,
        "chofer": manifest.get("chofer"),
        "placa": manifest.get("vehiculo_placa"),
        "telefono_chofer": manifest.get("chofer_telefono", ""),
        "estado_entrega": pedido.get("estado_entrega", "ASIGNADO_A_CAMION"),
        "posicion": estado,
    }


@app.post("/api/v1/alpez/dispatch/{manifest_id}/deliver/{order_id}")
def mark_order_delivered(manifest_id: str, order_id: str):
    return _marcar_entrega(manifest_id, order_id)


@app.post("/api/v1/alpez/orders")
def create_order(payload: OrderIn):
    catalogo = {p["sku"]: p for p in posteo_agent.generar_catalogo_alpez(nob)}
    items_eval = []
    subtotal = 0.0
    total_weight_kg = 0.0

    for item in payload.items:
        if item.qty <= 0:
            raise HTTPException(status_code=400, detail=f"Cantidad inválida para SKU {item.sku}")
        prod = catalogo.get(item.sku)
        if not prod:
            raise HTTPException(status_code=404, detail=f"SKU {item.sku} no encontrado")
        if item.qty >= 15:
            price = prod["precios_usd"]["vip_15_mas"]
            tier = "ALPEZ_VIP"
        elif item.qty >= 5:
            price = prod["precios_usd"]["mayor_5_14"]
            tier = "ALPEZ_MAYOR"
        else:
            price = prod["precios_usd"]["detal_1_4"]
            tier = "RETAIL"

        costo = nob.inventario_nob[item.sku]["costo"]
        line_total = round(price * item.qty, 2)
        subtotal += line_total
        total_weight_kg += prod["peso_kg"] * item.qty
        items_eval.append({
            "sku": item.sku,
            "qty": item.qty,
            "tier": tier,
            "unit_price_usd": price,
            "unit_cost_usd": costo,
            "line_total_usd": line_total
        })

    order_dict = {
        "order_id": payload.order_id,
        "route_id": payload.route_id,
        "customer_name": payload.customer_name,
        "customer_phone": payload.customer_phone,
        "customer_address": payload.customer_address,
        "channel": payload.channel,
        "payment_method": payload.payment_method,
        "subtotal_usd": round(subtotal, 2),
        "total_weight_kg": round(total_weight_kg, 2),
        "items": items_eval
    }

    ruta_cfg = {"route_id": payload.route_id, "zone_name": payload.route_id, "min_order_usd": 80.0}
    cliente_cfg = {"customer_id": payload.customer_id, "credit_limit_usd": 1000.0, "current_debt_usd": 200.0}

    validacion = admin_agent.validar_pedido(order_dict, ruta_cfg, cliente_cfg)
    if not validacion["approved"]:
        return {"status": "BLOCKED_BY_ADMIN_AGENT", "reason": validacion["reason"], "order": order_dict}

    sync_res = nob.sync_to_nob("SALES_ORDER", order_dict)
    order_dict["nob_doc_number"] = sync_res["nob_doc_number"]
    APPROVED_DISPATCH_QUEUE.append(order_dict)

    return {"status": "APPROVED_AND_SENT_TO_DISPATCH", "nob": sync_res, "order": order_dict}

@app.get("/api/v1/alpez/payments/venezuela-methods")
def get_vzla_payment_methods():
    return {"bancos": BANCOS_VENEZUELA, "metodos": METODOS_PAGO_VZLA}

@app.get("/api/v1/alpez/payments/recommend-account")
def recommend_bank_account(metodo_pago: str, banco_cliente: str, monto_usd: float):
    return auditor_agent.indicar_cuenta_acreditacion(metodo_pago, banco_cliente, monto_usd)

@app.post("/api/v1/alpez/cash/movement")
def register_cash_movement(payload: CashMovementIn):
    return caja_agent.registrar_movimiento_caja(
        payload.register_id,
        payload.direction,
        payload.metodo_pago,
        payload.banco_codigo,
        payload.referencia,
        payload.monto_usd,
        payload.tasa_ves,
        payload.concepto
    )

@app.post("/api/v1/alpez/cash/arqueo")
def run_cash_arqueo(payload: ArqueoIn):
    return caja_agent.ejecutar_arqueo_ciego(payload.register_id, payload.conteo_fisico_usd, payload.conteo_fisico_ves)

@app.get("/api/v1/alpez/stores/registers")
def get_registers():
    return {
        "registers": [
            {"register_id": register_id, **data} for register_id, data in caja_agent.cajas.items()
        ]
    }

@app.get("/api/v1/alpez/bank-accounts")
def get_bank_accounts():
    return {"accounts": auditor_agent.cuentas_empresa}

@app.get("/api/v1/alpez/ledger")
def get_ledger():
    return {
        "blocks": sec.chain,
        "integrity": sec.verificar_integridad_total(),
        "alerts": sec.alertas_seguridad
    }

@app.get("/api/v1/alpez/routes/analysis")
def get_routes_analysis():
    return analista_agent.analizar_rutas_y_posteo(ALPEZ_ROUTES, APPROVED_DISPATCH_QUEUE)

@app.get("/api/v1/alpez/purchases/proposal")
def get_purchase_proposal():
    return compras_agent.evaluar_reposicion(nob, {})

@app.get("/api/v1/alpez/dispatch/pending")
def get_pending_dispatch():
    return {"orders": APPROVED_DISPATCH_QUEUE, "manifests": GENERATED_MANIFESTS}

@app.post("/api/v1/alpez/dispatch/{route_id}/generate-manifest")
def generate_dispatch_manifest(route_id: str):
    return _generar_manifiesto(route_id)

@app.get("/api/v1/alpez/audit/global")
def audit_global():
    return auditor_agent.auditar_operacion_global(caja_agent, sec)

# ---------------------------------------------------------------------------
# Apps por rol: la app principal reparte estos links, cada uno con su token
# ---------------------------------------------------------------------------

@app.get("/api/v1/alpez/apps")
def listar_apps(request: Request):
    return {"apps": apps_agent.enlaces(_url_publica(request), APPS_SECRETO)}


@app.get("/api/v1/alpez/apps/{rol}/manifest.json", include_in_schema=False)
def manifest_app(rol: str, request: Request):
    """Manifiesto PWA del rol. Lleva el token adentro para que el ícono del teléfono abra la app."""
    _exigir_app(request, rol)
    meta = apps_agent.ROLES.get(rol)
    if meta is None:
        raise HTTPException(status_code=404, detail="Esa app no existe.")
    token = _cabecera_alpes(request, "token") or request.query_params.get("t", "")
    return {
        "id": f"/{rol}",
        "name": f"{meta['nombre']} · {meta['para']}",
        "short_name": meta["nombre"],
        "description": meta["descripcion"],
        "start_url": f"/{rol}?t={token}",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#FFF7F0",
        "theme_color": "#E4572E",
        "lang": "es-VE",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }


@app.get("/carga", include_in_schema=False)
def serve_carga():
    return FileResponse(PAGINAS_APP["carga"], media_type="text/html")


@app.get("/despacho", include_in_schema=False)
def serve_despacho():
    return FileResponse(PAGINAS_APP["despacho"], media_type="text/html")


@app.get("/ruta", include_in_schema=False)
def serve_ruta():
    return FileResponse(PAGINAS_APP["ruta"], media_type="text/html")


@app.post("/api/v1/alpez/apps/{rol}/sesion")
def abrir_app(rol: str, request: Request):
    _exigir_app(request, rol)
    meta = apps_agent.ROLES.get(rol)
    if meta is None:
        raise HTTPException(status_code=404, detail="Esa app no existe.")
    return {"ok": True, "app": meta, "tasa": nob.tasa_bcv_operativa}


# --- Alpes Carga: productos y precios -------------------------------------

@app.get("/api/v1/alpez/apps/carga/catalogo")
def carga_catalogo(request: Request):
    _exigir_app(request, "carga")
    return {
        "productos": [_fila_carga(sku, data) for sku, data in nob.inventario_nob.items()],
        "tasa": nob.tasa_bcv_operativa,
        "publicados": sum(1 for d in nob.inventario_nob.values() if d.get("publicado", True)),
    }


@app.patch("/api/v1/alpez/apps/carga/productos/{sku}")
def carga_actualizar(sku: str, payload: CargaProductoPatch, request: Request):
    _exigir_app(request, "carga")
    data = nob.inventario_nob.get(sku)
    if data is None:
        raise HTTPException(status_code=404, detail=f"El producto {sku} no existe.")

    cambios = payload.model_dump(exclude_none=True)
    if not cambios:
        raise HTTPException(status_code=400, detail="No hay cambios que guardar.")
    if "costo" in cambios and cambios["costo"] <= 0:
        raise HTTPException(status_code=400, detail="El costo debe ser mayor que cero.")
    if "stock" in cambios and cambios["stock"] < 0:
        raise HTTPException(status_code=400, detail="El stock no puede ser negativo.")
    if "unidades_bulto" in cambios and cambios["unidades_bulto"] < 1:
        raise HTTPException(status_code=400, detail="El bulto debe traer al menos una unidad.")
    if "reorder" in cambios and cambios["reorder"] < 0:
        raise HTTPException(status_code=400, detail="El punto de reorden no puede ser negativo.")
    if "imagen" in cambios:
        cambios["imagen"] = _validar_imagen(cambios["imagen"])

    ip = request.client.host if request.client else "desconocida"
    trabajador = _sesion_opcional(request, "carga")
    if "costo" in cambios:
        trabajador = _exigir_sesion(request, "carga")
        if not CARGOS[trabajador["cargo"]]["precios"]:
            sec.registrar_evento_blindado({
                "evento": "CAMBIO_PRECIO_RECHAZADO",
                "sku": sku,
                "trabajador": trabajador["nombre"],
                "cedula": trabajador["cedula"],
                "cargo": trabajador["cargo"],
                "ip": ip,
            })
            sec.alertas_seguridad.append({
                "severity": "ALTA",
                "reason": f"{trabajador['nombre']} ({trabajador['cargo']}) intentó cambiar el costo de {sku}.",
                "timestamp": datetime.utcnow().isoformat(),
            })
            raise HTTPException(
                status_code=403,
                detail="Tu cargo no puede cambiar costos. Pídeselo a gerencia: el intento quedó registrado.",
            )

    costo_antes = float(data["costo"])
    for campo, valor in cambios.items():
        data[campo] = valor
    resumen = _cambios_para_bitacora(cambios)
    sec.registrar_evento_blindado({
        "evento": "CAMBIO_PRODUCTO_APP_CARGA",
        "sku": sku,
        "cambios": resumen,
        "trabajador": trabajador["nombre"] if trabajador else "",
        "cedula": trabajador["cedula"] if trabajador else "",
        "cargo": trabajador["cargo"] if trabajador else "",
        "ip": ip,
        "timestamp": datetime.utcnow().isoformat(),
    })
    if "costo" in cambios:
        _registrar_auditoria_precio(trabajador, sku, data["nombre"], costo_antes,
                                    float(cambios["costo"]), ip, "APP_CARGA")
    nob.sync_to_nob("ACTUALIZACION_PRODUCTO", {"sku": sku, "cambios": resumen})
    return {"producto": _fila_carga(sku, data)}


@app.post("/api/v1/alpez/apps/carga/productos")
def carga_crear(payload: CargaProductoNuevo, request: Request):
    _exigir_app(request, "carga")
    if not payload.nombre.strip():
        raise HTTPException(status_code=400, detail="El producto necesita un nombre.")
    if payload.costo <= 0 or payload.unidades_bulto < 1:
        raise HTTPException(status_code=400, detail="Costo y unidades por bulto deben ser mayores que cero.")

    ip = request.client.host if request.client else "desconocida"
    trabajador = _exigir_sesion(request, "carga")
    if not CARGOS[trabajador["cargo"]]["precios"]:
        raise HTTPException(
            status_code=403,
            detail="Tu cargo no puede fijar el costo de un producto nuevo. Pídeselo a gerencia.",
        )

    imagen = _validar_imagen(payload.imagen)
    sku = _sku_libre(payload.nombre)
    nob.inventario_nob[sku] = {
        "nob_code": _folio_nob(),
        "nombre": payload.nombre.strip(),
        "pasillo": payload.pasillo.strip().upper() or "P1-A",
        "costo": round(payload.costo, 2),
        "stock": payload.stock,
        "reorder": payload.reorder,
        "peso_kg": round(payload.peso_kg, 2),
        "unidades_bulto": payload.unidades_bulto,
        "unidades_vendidas": 0,
        "publicado": payload.publicado,
        "imagen": imagen,
    }
    sec.registrar_evento_blindado({
        "evento": "ALTA_PRODUCTO_APP_CARGA",
        "sku": sku,
        "nombre": payload.nombre,
        "costo": payload.costo,
        "trabajador": trabajador["nombre"],
        "cedula": trabajador["cedula"],
        "cargo": trabajador["cargo"],
        "ip": ip,
        "timestamp": datetime.utcnow().isoformat(),
    })
    AUDITORIA_PRECIOS.append({
        "id": f"PRECIO-{uuid.uuid4().hex[:6].upper()}",
        "sku": sku,
        "producto": payload.nombre.strip(),
        "costo_antes": 0.0,
        "costo_despues": round(payload.costo, 2),
        "variacion_pct": 100.0,
        "cedula": trabajador["cedula"],
        "trabajador": trabajador["nombre"],
        "cargo": trabajador["cargo"],
        "ip": ip,
        "origen": "ALTA_PRODUCTO",
        "cuando": datetime.utcnow().isoformat(),
        "alertas": [],
        "_marca": time.time(),
    })
    trabajador["cambios_precio"] = trabajador.get("cambios_precio", 0) + 1
    nob.sync_to_nob("ALTA_PRODUCTO", {"sku": sku, "nombre": payload.nombre})
    return {"producto": _fila_carga(sku, nob.inventario_nob[sku])}


# --- Alpes Despacho: manifiestos por ruta ----------------------------------

@app.get("/api/v1/alpez/apps/despacho/clientes")
def despacho_tiendas(request: Request):
    """Las tiendas registradas: a dónde hay que llevar la mercancía."""
    _exigir_app(request, "despacho")
    return {"clientes": sorted(CLIENTES_TIENDA.values(), key=lambda c: c["nombre_tienda"].lower())}


@app.get("/api/v1/alpez/apps/despacho/cola")
def despacho_cola(request: Request):
    _exigir_app(request, "despacho")
    rutas = []
    for ruta in ALPEZ_ROUTES:
        pedidos = [p for p in APPROVED_DISPATCH_QUEUE if p["route_id"] == ruta["route_id"]]
        rutas.append({
            "route_id": ruta["route_id"],
            "zona": ruta["zone_name"],
            "vendedor": ruta["vendor_name"],
            "chofer": ruta["driver_name"],
            "pedidos": [
                {
                    "order_id": p["order_id"],
                    "cliente": p.get("customer_name"),
                    "direccion": p.get("customer_address"),
                    "telefono": p.get("customer_phone"),
                    "canal": p.get("channel", "ALPEZ_APP"),
                    "monto_usd": p.get("subtotal_usd"),
                    "peso_kg": p.get("total_weight_kg"),
                    "items": len(p.get("items", [])),
                }
                for p in pedidos
            ],
            "total_pedidos": len(pedidos),
            "total_usd": round(sum(p.get("subtotal_usd", 0) for p in pedidos), 2),
        })
    manifiestos = [
        {
            "manifest_id": m["manifest_id"],
            "route_id": m["route_id"],
            "zona": m.get("zona_destino"),
            "chofer": m.get("chofer"),
            "chofer_telefono": m.get("chofer_telefono", ""),
            "vehiculo_placa": m.get("vehiculo_placa"),
            "nob_guia": m.get("nob_guia_despacho"),
            "resumen": _resumen_manifiesto(m),
            "carga": m.get("resumen_carga"),
        }
        for m in GENERATED_MANIFESTS
    ]
    return {"rutas": rutas, "manifiestos": manifiestos}


@app.post("/api/v1/alpez/apps/despacho/manifiestos")
def despacho_crear_manifiesto(payload: ManifiestoIn, request: Request):
    _exigir_app(request, "despacho")
    trabajador = _sesion_opcional(request, "despacho")
    manifest = _generar_manifiesto(payload.route_id)
    if trabajador:
        manifest["armado_por"] = trabajador["nombre"]
        manifest["armado_por_cedula"] = trabajador["cedula"]
    if manifest.get("status") == "NO_ORDERS":
        raise HTTPException(status_code=409, detail="Esa ruta no tiene pedidos aprobados esperando camión.")
    return manifest


@app.get("/api/v1/alpez/apps/despacho/manifiestos/{manifest_id}")
def despacho_manifiesto(manifest_id: str, request: Request):
    _exigir_app(request, "despacho")
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    return {**manifest, "resumen": _resumen_manifiesto(manifest)}


@app.post("/api/v1/alpez/apps/despacho/manifiestos/{manifest_id}/chofer")
def despacho_asignar_chofer(manifest_id: str, payload: ChoferIn, request: Request):
    _exigir_app(request, "despacho")
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    manifest["chofer"] = payload.chofer.strip() or manifest.get("chofer")
    manifest["chofer_telefono"] = payload.telefono.strip()
    manifest["vehiculo_placa"] = (payload.placa.strip() or manifest.get("vehiculo_placa", "")).upper()
    manifest["estado"] = "ASIGNADO"
    sec.registrar_evento_blindado({
        "evento": "CHOFER_ASIGNADO",
        "manifest_id": manifest_id,
        "chofer": manifest["chofer"],
        "placa": manifest["vehiculo_placa"],
        "timestamp": datetime.utcnow().isoformat(),
    })
    return {"ok": True, "manifiesto": {**manifest, "resumen": _resumen_manifiesto(manifest)}}


@app.post("/api/v1/alpez/apps/despacho/manifiestos/{manifest_id}/entregar/{order_id}")
def despacho_entregar(manifest_id: str, order_id: str, payload: EntregaIn, request: Request):
    _exigir_app(request, "despacho")
    return _marcar_entrega(manifest_id, order_id, payload.receptor, payload.nota,
                           _sesion_opcional(request, "despacho"))


# --- Alpes Camión: hoja de ruta, GPS y entregas ----------------------------

def _mapa_google(*partes: str) -> str:
    consulta = " ".join(p for p in partes if p).replace(" ", "+")
    return f"https://www.google.com/maps/search/?api=1&query={consulta}" if consulta else ""


def _paradas_para_chofer(manifest: dict) -> List[dict]:
    salida = []
    for parada in manifest.get("hoja_ruta_paradas", []):
        destino = parada.get("geo_destino") or {}
        punto = f"{destino['lat']},{destino['lon']}" if destino.get("lat") is not None else ""
        salida.append({
            **parada,
            "mapa": _mapa_google(parada.get("direccion", "")),
            "mapa_punto": _mapa_google(punto),
        })
    return salida


@app.get("/api/v1/alpez/apps/ruta/manifiestos")
def ruta_manifiestos(request: Request):
    _exigir_app(request, "ruta")
    salida = []
    for manifest in GENERATED_MANIFESTS:
        salida.append({
            "manifest_id": manifest["manifest_id"],
            "route_id": manifest["route_id"],
            "zona": manifest.get("zona_destino"),
            "chofer": manifest.get("chofer"),
            "vehiculo_placa": manifest.get("vehiculo_placa"),
            "resumen": _resumen_manifiesto(manifest),
            "posicion": rastreo_agent.estado(POSICIONES, manifest["manifest_id"]),
        })
    return {"manifiestos": salida}


@app.get("/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}")
def ruta_manifiesto(manifest_id: str, request: Request):
    _exigir_app(request, "ruta")
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    return {
        **manifest,
        "paradas": _paradas_para_chofer(manifest),
        "resumen": _resumen_manifiesto(manifest),
        "posicion": rastreo_agent.estado(POSICIONES, manifest_id),
    }


@app.post("/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}/posicion")
def ruta_posicion(manifest_id: str, payload: PosicionIn, request: Request):
    _exigir_app(request, "ruta")
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    if not (-90 <= payload.lat <= 90 and -180 <= payload.lon <= 180):
        raise HTTPException(status_code=400, detail="Coordenadas fuera de rango.")

    lectura = rastreo_agent.registrar(
        POSICIONES, manifest_id, payload.lat, payload.lon,
        manifest.get("chofer", ""), manifest.get("vehiculo_placa", ""), payload.precision,
    )
    if manifest.get("estado") in ("ARMADO", "ASIGNADO"):
        manifest["estado"] = "EN_RUTA"
        for parada in manifest.get("hoja_ruta_paradas", []):
            if parada.get("estado_entrega") == "ASIGNADO_A_CAMION":
                parada["estado_entrega"] = "EN_CAMINO"
    return {"ok": True, "posicion": lectura, "estado": manifest.get("estado")}


@app.post("/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}/entregar/{order_id}")
def ruta_entregar(manifest_id: str, order_id: str, payload: EntregaIn, request: Request):
    _exigir_app(request, "ruta")
    return _marcar_entrega(manifest_id, order_id, payload.receptor, payload.nota,
                           _sesion_opcional(request, "ruta"))


@app.post("/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}/novedad/{order_id}")
def ruta_novedad(manifest_id: str, order_id: str, payload: NovedadIn, request: Request):
    _exigir_app(request, "ruta")
    manifest = _manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Manifiesto no encontrado.")
    if not payload.motivo.strip():
        raise HTTPException(status_code=400, detail="Escribe el motivo de la novedad.")
    trabajador = _sesion_opcional(request, "ruta")
    for parada in manifest.get("hoja_ruta_paradas", []):
        if parada["order_id"] != order_id:
            continue
        parada["estado_entrega"] = "NO_ENTREGADO"
        parada["motivo_novedad"] = payload.motivo.strip()
        parada["novedad_en"] = datetime.utcnow().isoformat()
        parada["novedad_por"] = trabajador["nombre"] if trabajador else ""
        parada["novedad_por_cedula"] = trabajador["cedula"] if trabajador else ""
        sec.registrar_evento_blindado({
            "evento": "NOVEDAD_ENTREGA",
            "manifest_id": manifest_id,
            "order_id": order_id,
            "motivo": payload.motivo,
            "trabajador": trabajador["nombre"] if trabajador else "",
            "cedula": trabajador["cedula"] if trabajador else "",
            "cargo": trabajador["cargo"] if trabajador else "",
            "timestamp": datetime.utcnow().isoformat(),
        })
        return {"status": "NO_ENTREGADO", "order_id": order_id, "motivo": payload.motivo}
    raise HTTPException(status_code=404, detail="Pedido no encontrado en ese manifiesto.")


# --- Rastreo del camión para el comprador ----------------------------------

def _mapa_embed(lat: float, lon: float) -> str:
    d = 0.012
    return (
        "https://www.openstreetmap.org/export/embed.html"
        f"?bbox={lon - d}%2C{lat - d}%2C{lon + d}%2C{lat + d}&layer=mapnik&marker={lat}%2C{lon}"
    )


def _normalizar_telefono(tel: str) -> str:
    return re.sub(r"\D", "", (tel or ""))


def _telefono_pedido(pedido: dict) -> str:
    """En la cola el campo se llama customer_phone; en la parada del manifiesto, telefono."""
    return _normalizar_telefono(pedido.get("customer_phone") or pedido.get("telefono", ""))


def _manifiesto_del_pedido(pedido: dict) -> Optional[dict]:
    directo = _manifest(pedido.get("dispatch_manifest_id") or "")
    if directo is not None:
        return directo
    for manifest in GENERATED_MANIFESTS:
        for parada in manifest.get("hoja_ruta_paradas", []):
            if parada.get("order_id") == pedido.get("order_id"):
                return manifest
    return None


@app.get("/api/v1/alpez/tienda/orders/{order_id}/posicion")
def consumer_position(order_id: str, phone: str = ""):
    pedido, _ = _pedido_por_id(order_id)
    if pedido is None:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if _normalizar_telefono(phone)[-10:] != _telefono_pedido(pedido)[-10:]:
        raise HTTPException(status_code=403, detail="El teléfono no coincide con el pedido.")

    manifest = _manifiesto_del_pedido(pedido)
    if manifest is None:
        return {"disponible": False, "detalle": "Tu pedido todavía está en el almacén."}

    estado = rastreo_agent.estado(POSICIONES, manifest["manifest_id"], pedido.get("geo_destino"))
    salida = {
        **estado,
        "estado_entrega": pedido.get("estado_entrega", "ASIGNADO_A_CAMION"),
        "zona": manifest.get("zona_destino"),
        "telefono_chofer": manifest.get("chofer_telefono", ""),
    }
    if estado.get("disponible"):
        salida["mapa"] = _mapa_embed(estado["lat"], estado["lon"])
    return salida


@app.get("/", include_in_schema=False)
def serve_frontend():
    return FileResponse(FRONTEND_PATH)

@app.get("/presentacion", include_in_schema=False)
def serve_presentacion():
    if not PRESENTACION_PATH.exists():
        raise HTTPException(404, "La presentación no está disponible.")
    return FileResponse(PRESENTACION_PATH, media_type="text/html")


@app.get("/presentacion.pdf", include_in_schema=False)
def serve_presentacion_pdf():
    if not PRESENTACION_PDF.exists():
        raise HTTPException(404, "El PDF no está disponible.")
    return FileResponse(PRESENTACION_PDF, media_type="application/pdf")


@app.get("/manifest.json", include_in_schema=False)
def serve_manifest():
    return FileResponse(MANIFEST_PATH, media_type="application/manifest+json")


@app.get("/robots.txt", include_in_schema=False)
def serve_robots():
    cuerpo = "User-agent: *\nAllow: /tienda\nDisallow: /\n"
    return Response(content=cuerpo, media_type="text/plain")


@app.get("/manifest-tienda.json", include_in_schema=False)
def serve_manifest_tienda():
    return FileResponse(MANIFEST_TIENDA_PATH, media_type="application/manifest+json")

@app.get("/sw.js", include_in_schema=False)
def serve_service_worker():
    return FileResponse(SW_PATH, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

@app.get("/fotos/{archivo}", include_in_schema=False)
def serve_foto_producto(archivo: str):
    if not re.fullmatch(r"[a-z0-9\-]+\.svg", archivo):
        raise HTTPException(status_code=404, detail="Foto no encontrada")
    ruta = FOTOS_DIR / archivo
    if not ruta.is_file():
        raise HTTPException(status_code=404, detail="Foto no encontrada")
    return FileResponse(ruta, media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=604800"})

@app.get("/emblema.svg", include_in_schema=False)
def serve_emblema():
    return FileResponse(EMBLEMA_PATH, media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=604800"})

@app.get("/{icon_name}", include_in_schema=False)
def serve_icon(icon_name: str):
    ruta = ICONS.get(icon_name)
    if ruta is None:
        raise HTTPException(status_code=404, detail="Icono no encontrado")
    return FileResponse(ruta, media_type="image/png")
