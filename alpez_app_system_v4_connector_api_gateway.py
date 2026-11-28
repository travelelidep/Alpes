import asyncio
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from typing import List
from alpez_app_system_v4_agents_orchestrator import (
    SistemaNobAdapter,
    SistemaSeguridadInvulnerable,
    AgenteAdministracion,
    AgentePosteo,
    AgenteComprasAlpez,
    AgenteAnalistaPosteoRutas,
    AgenteDistribucionDespacho,
    AgenteCajaArqueoMultiTienda,
    AgenteCuentasBancariasAuditor,
    BANCOS_VENEZUELA,
    METODOS_PAGO_VZLA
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

APPROVED_DISPATCH_QUEUE = []
GENERATED_MANIFESTS = []
MIN_DELIVERY_ORDER_USD = 80.00
FRONTEND_PATH = Path(__file__).with_name("alpez_app_system_v4_frontend_index.html")
MANIFEST_PATH = Path(__file__).with_name("manifest.json")
SW_PATH = Path(__file__).with_name("sw.js")
ICONS = {
    "icon-192.png": Path(__file__).with_name("icon-192.png"),
    "icon-512.png": Path(__file__).with_name("icon-512.png"),
}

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
    nob.inventario_nob = snapshot.get("inventario_nob", nob.inventario_nob)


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

@app.get("/sw.js", include_in_schema=False)
def serve_service_worker():
    return FileResponse(SW_PATH, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

@app.get("/{icon_name}", include_in_schema=False)
def serve_icon(icon_name: str):
    ruta = ICONS.get(icon_name)
    if ruta is None:
        raise HTTPException(status_code=404, detail="Icono no encontrado")
    return FileResponse(ruta, media_type="image/png")
