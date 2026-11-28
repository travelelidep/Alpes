import asyncio
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from typing import List
from alpez_app_system_v4_agents_orchestrator import (
    SistemaNobAdapter,
    SistemaSeguridadInvulnerable,
    AgenteAdministracion,
    AgenteTiendaConsumidor,
    AgenteReferidos,
    AgentePosteo,
    AgenteComprasAlpez,
    AgenteAnalistaPosteoRutas,
    AgenteDistribucionDespacho,
    AgenteCajaArqueoMultiTienda,
    AgenteCuentasBancariasAuditor,
    BANCOS_VENEZUELA,
    METODOS_PAGO_VZLA,
    METODOS_PAGO_CONSUMIDOR
)
from alpez_state_store import StateStore, dsn_from_env

app = FastAPI(title="Alpez App v4 - Ecosistema Integral Conectado a Sistema NOB", version="4.0.0")

nob = SistemaNobAdapter()
sec = SistemaSeguridadInvulnerable()
admin_agent = AgenteAdministracion()
posteo_agent = AgentePosteo()
compras_agent = AgenteComprasAlpez()
analista_agent = AgenteAnalistaPosteoRutas()
distribucion_agent = AgenteDistribucionDespacho()
caja_agent = AgenteCajaArqueoMultiTienda(sec)
auditor_agent = AgenteCuentasBancariasAuditor()
tienda_agent = AgenteTiendaConsumidor()
referidos_agent = AgenteReferidos()

APPROVED_DISPATCH_QUEUE = []
GENERATED_MANIFESTS = []
MIN_DELIVERY_ORDER_USD = 80.00
FRONTEND_PATH = Path(__file__).with_name("alpez_app_system_v4_frontend_index.html")
MANIFEST_PATH = Path(__file__).with_name("manifest.json")
SW_PATH = Path(__file__).with_name("sw.js")
TIENDA_PATH = Path(__file__).with_name("alpez_tienda_consumidor.html")
MANIFEST_TIENDA_PATH = Path(__file__).with_name("manifest-tienda.json")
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
VENTANA_LIMITE_SEG = 600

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
    }


def _restore_state(snapshot):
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
    for sku, valores in INVENTARIO_ESQUEMA.items():
        normalizado.setdefault(sku, dict(valores))
    nob.inventario_nob = normalizado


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
        "brand": "Alpez App",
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

class TiendaItemIn(BaseModel):
    sku: str
    qty: int

class TiendaOrderIn(BaseModel):
    customer_name: str
    customer_phone: str
    customer_address: str
    zone: str
    payment_method: str
    bank_code: str = ""
    pay_ref: str = ""
    note: str = ""
    idempotency_key: str = ""
    referral_code: str = ""
    items: List[TiendaItemIn]

METODOS_PAGO_CONTRA_ENTREGA = {"EFECTIVO_USD", "EFECTIVO_VES"}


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


@app.get("/tienda", include_in_schema=False)
def serve_tienda_consumidor():
    if not TIENDA_PATH.exists():
        raise HTTPException(status_code=500, detail="Tienda del consumidor no instalada.")
    return FileResponse(TIENDA_PATH, media_type="text/html")


@app.get("/api/v1/alpez/tienda/catalog")
def consumer_catalog():
    """Catálogo público: precio por unidad y sin costos ni márgenes."""
    return {
        "empresa": "Alpez Distribuidora",
        "marca": "Alpez Market",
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

    nombre = payload.customer_name.strip()
    telefono = "".join(c for c in payload.customer_phone if c.isdigit())
    direccion = payload.customer_address.strip()

    if len(nombre) < 3:
        raise HTTPException(status_code=422, detail="Escribe tu nombre completo.")
    if len(telefono) < 10:
        raise HTTPException(status_code=422, detail="Escribe un teléfono válido con código de área.")
    if len(direccion) < 8:
        raise HTTPException(status_code=422, detail="Escribe la dirección de entrega.")
    referido = referidos_agent.resolver(payload.referral_code)
    zona = ZONAS_CONSUMIDOR.get(payload.zone)
    if zona is None:
        raise HTTPException(status_code=422, detail="Zona de entrega no cubierta.")
    if payload.payment_method not in METODOS_PAGO_VZLA:
        raise HTTPException(status_code=422, detail="Método de pago no soportado.")

    ref = payload.pay_ref.strip()
    if payload.payment_method not in METODOS_PAGO_CONTRA_ENTREGA and len(ref) < 4:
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
    _LIMITE_PEDIDOS[ip] = recientes + [ahora]

    return {
        "status": "PEDIDO_RECIBIDO",
        "order_id": order_id,
        "nob_factura": pedido["nob_doc_number"],
        "total_usd": pedido["subtotal_usd"],
        "total_ves": pedido["total_ves"],
        "estado": "RECIBIDO_EN_ALMACEN",
        "zona": zona["label"],
        "mensaje": "Verificamos tu pago y despachamos el pedido hoy.",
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
    }


@app.post("/api/v1/alpez/dispatch/{manifest_id}/deliver/{order_id}")
def mark_order_delivered(manifest_id: str, order_id: str):
    for manifest in GENERATED_MANIFESTS:
        if manifest.get("manifest_id") != manifest_id:
            continue
        for parada in manifest.get("hoja_ruta_paradas", []):
            if parada["order_id"] == order_id:
                parada["estado_entrega"] = "ENTREGADO"
                return {"status": "ENTREGADO", "order_id": order_id, "manifest_id": manifest_id}
    raise HTTPException(status_code=404, detail="Pedido no encontrado en ese manifiesto.")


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
        GENERATED_MANIFESTS.append(manifest)
    return manifest

@app.get("/api/v1/alpez/audit/global")
def audit_global():
    return auditor_agent.auditar_operacion_global(caja_agent, sec)

@app.get("/", include_in_schema=False)
def serve_frontend():
    return FileResponse(FRONTEND_PATH)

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

@app.get("/{icon_name}", include_in_schema=False)
def serve_icon(icon_name: str):
    ruta = ICONS.get(icon_name)
    if ruta is None:
        raise HTTPException(status_code=404, detail="Icono no encontrado")
    return FileResponse(ruta, media_type="image/png")
