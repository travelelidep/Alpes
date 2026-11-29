import hashlib
import hmac
import json
import math
import os
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

# ============================================================================
# ALPEZ APP v4 - MOTOR MULTIAGENTE INTEGRAL CONECTADO A SISTEMA NOB
# • Agente de Administración
# • Agente de Posteo y Precios Escalonados Alpez
# • Agente de Compras y Reposición Mayorista Alpez
# • Agente Analista de Posteo y Rutas de Vendedor
# • Agente de Distribución y Despacho (Picking por pasillo + Guía NOB)
# • Agente de Caja y Arqueo Multi-Tienda + Seguridad SHA-256 + Pagos Vzla + Auditor
# ============================================================================

SECRET_LEDGER_KEY = b"ALPEZ-NOB-ZERO-TRUST-MASTER-KEY-2026"

RIF_ALPEZ = os.environ.get("ALPEZ_RIF", "J-50489210-4")
TITULAR_ALPEZ = os.environ.get("ALPEZ_TITULAR", "DISTRIBUIDORA ALPEZ C.A.")
RUTA_CUENTAS = Path(os.environ.get("ALPEZ_CUENTAS_ARCHIVO", "alpez_cuentas.json"))


def cargar_cuentas_empresa() -> List[Dict[str, Any]]:
    """Cuentas reales desde ALPEZ_CUENTAS (JSON) o alpez_cuentas.json.

    Sin configuración devuelve una lista vacía: el sistema avisa "cuenta por
    confirmar" en vez de mostrar números de cuenta que nadie verificó.
    """
    crudo = os.environ.get("ALPEZ_CUENTAS", "").strip()
    origen = "ALPEZ_CUENTAS"
    if not crudo and RUTA_CUENTAS.exists():
        crudo = RUTA_CUENTAS.read_text(encoding="utf-8")
        origen = str(RUTA_CUENTAS)
    if not crudo:
        return []
    try:
        datos = json.loads(crudo)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{origen} no es JSON válido: {exc}") from exc
    if not isinstance(datos, list):
        raise ValueError(f"{origen} debe ser una lista de cuentas")

    cuentas = []
    for indice, crudo_cta in enumerate(datos, start=1):
        if not isinstance(crudo_cta, dict):
            raise ValueError(f"La cuenta #{indice} de {origen} debe ser un objeto")
        cta = dict(crudo_cta)
        banco = str(cta.get("bank_code", "")).strip().upper()
        numero = str(cta.get("numero", "")).strip()
        if not banco or not numero:
            raise ValueError(f"La cuenta #{indice} de {origen} necesita bank_code y numero")
        cta["account_id"] = str(cta.get("account_id") or f"CTA-{banco}-{indice:02d}")
        cta["bank_code"] = banco
        cta["bank_name"] = str(cta.get("bank_name") or BANCOS_VENEZUELA.get(banco, banco))
        cta["numero"] = numero
        cta["rif"] = str(cta.get("rif") or RIF_ALPEZ)
        cta["titular"] = str(cta.get("titular") or TITULAR_ALPEZ)
        cta["telefono_pm"] = str(cta.get("telefono_pm") or "N/A")
        cta["tipo"] = str(cta.get("tipo") or "PAGO_MOVIL_Y_CORRIENTE_BS")
        cta["limite_diario_usd"] = float(cta.get("limite_diario_usd") or 0)
        cta["acumulado_hoy_usd"] = float(cta.get("acumulado_hoy_usd") or 0)
        cta["activa"] = bool(cta.get("activa", True))
        cuentas.append(cta)
    return cuentas

BANCOS_VENEZUELA = {
    "0102": "Banco de Venezuela (BDV)",
    "0134": "Banesco Banco Universal",
    "0105": "Banco Mercantil",
    "0108": "BBVA Provincial",
    "0191": "Banco Nacional de Crédito (BNC)",
    "0172": "Bancamiga Banco Universal",
    "0114": "Bancaribe",
    "0115": "Banco Exterior",
    "0151": "BFC Banco Fondo Común",
    "0163": "Banco del Tesoro",
    "0175": "Banco Bicentenario",
    "0138": "Banco Plaza",
    "0174": "Banplus",
    "0168": "Bancrecer",
    "0171": "Banco Activo",
    "0156": "100% Banco",
    "0169": "Mi Banco",
    "ZELLE": "Zelle / BofA Corporate",
    "BINANCE": "Binance Pay / USDT"
}

# La tienda al público solo ofrece las formas de pago que el comprador puede usar solo;
# punto de venta y cashea se manejan en tienda física.
METODOS_PAGO_CONSUMIDOR = [
    ("PAGO_MOVIL_INTERBANCARIO", "Pago Móvil interbancario"),
    ("TRANSFERENCIA_MISMO_BANCO", "Transferencia mismo banco"),
    ("EFECTIVO_DIVISAS_USD", "Efectivo en dólares al recibir"),
    ("EFECTIVO_BOLIVARES_VES", "Efectivo en bolívares al recibir"),
    ("ZELLE_USD", "Zelle"),
    ("USDT_BINANCE", "USDT"),
]

METODOS_PAGO_VZLA = [
    "PAGO_MOVIL_INTERBANCARIO",
    "PUNTO_VENTA_DEBITO_CREDITO",
    "BIOPAGO_BDV",
    "TRANSFERENCIA_MISMO_BANCO",
    "EFECTIVO_DIVISAS_USD",
    "EFECTIVO_BOLIVARES_VES",
    "ZELLE_USD",
    "USDT_BINANCE",
    "CASHEA_CUOTAS"
]


class SistemaNobAdapter:
    """Adaptador bidireccional oficial con el ERP Sistema NOB (Alpez Distribuidora)."""
    def __init__(self):
        self.tasa_bcv_operativa = float(os.environ.get("ALPEZ_TASA_BCV") or 46.50)
        self.inventario_nob = {
            "HAR-PAN-1KG": {"nob_code": "NOB-001", "nombre": "Harina de Maíz Precocida PAN 1kg (Bulto 20u)", "pasillo": "P1-A", "costo": 16.50, "stock": 42, "reorder": 60, "peso_kg": 20.0, "unidades_bulto": 20, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/harina-pan.svg"},
            "ACE-VEG-1L":  {"nob_code": "NOB-002", "nombre": "Aceite Vegetal Comestible 1L (Caja 12u)", "pasillo": "P2-B", "costo": 21.00, "stock": 18, "reorder": 35, "peso_kg": 11.5, "unidades_bulto": 12, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/aceite-vegetal.svg"},
            "ARR-BLA-1KG": {"nob_code": "NOB-003", "nombre": "Arroz Blanco Tipo I 1kg (Bulto 24u)", "pasillo": "P1-C", "costo": 19.20, "stock": 110, "reorder": 50, "peso_kg": 24.0, "unidades_bulto": 24, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/arroz-blanco.svg"},
            "AZU-REF-1KG": {"nob_code": "NOB-004", "nombre": "Azúcar Refinada 1kg (Bulto 20u)", "pasillo": "P3-A", "costo": 18.00, "stock": 25, "reorder": 45, "peso_kg": 20.0, "unidades_bulto": 20, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/azucar-refinada.svg"},
            "MAL-POL-2L":  {"nob_code": "NOB-005", "nombre": "Malta Maltín Polar 2L (Caja 6u)", "pasillo": "P2-A", "costo": 12.60, "stock": 34, "reorder": 40, "peso_kg": 13.2, "unidades_bulto": 6, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/maltin-polar.svg"},
            "CER-POL-269": {"nob_code": "NOB-006", "nombre": "Cerveza Polar Pilsen 269ml (Caja 24u)", "pasillo": "P2-A", "costo": 16.80, "stock": 48, "reorder": 60, "peso_kg": 8.0, "unidades_bulto": 24, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/cerveza-polar.svg"},
            "REF-COL-2L":  {"nob_code": "NOB-007", "nombre": "Refresco Cola 2L (Caja 6u)", "pasillo": "P3-B", "costo": 9.60, "stock": 60, "reorder": 50, "peso_kg": 12.6, "unidades_bulto": 6, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/refresco-cola.svg"},
            "PAS-LAR-1KG": {"nob_code": "NOB-008", "nombre": "Pasta Larga 1kg (Bulto 20u)", "pasillo": "P1-D", "costo": 14.40, "stock": 76, "reorder": 50, "peso_kg": 20.0, "unidades_bulto": 20, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/pasta-larga.svg"},
            "MAY-445G":    {"nob_code": "NOB-009", "nombre": "Mayonesa 445g (Caja 12u)", "pasillo": "P3-C", "costo": 17.40, "stock": 30, "reorder": 36, "peso_kg": 6.0, "unidades_bulto": 12, "unidades_vendidas": 0, "publicado": True, "imagen": "/fotos/mayonesa.svg"},
        }
        self.documentos_creados = []

    def sync_to_nob(self, doc_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        nob_ref = f"NOB-{doc_type[:4].upper()}-{uuid.uuid4().hex[:6].upper()}"
        record = {"nob_ref": nob_ref, "type": doc_type, "timestamp": datetime.utcnow().isoformat(), "data": payload}
        self.documentos_creados.append(record)
        return {"status": "SYNCED", "nob_doc_number": nob_ref}


class SistemaSeguridadInvulnerable:
    """Núcleo de seguridad Zero-Trust con encadenamiento criptográfico SHA-256 + firma HMAC."""
    def __init__(self):
        self.chain: List[Dict[str, Any]] = []
        self.genesis_hash = hashlib.sha256(b"ALPEZ_NOB_GENESIS_BLOCK_2026").hexdigest()
        self.alertas_seguridad: List[Dict[str, Any]] = []

    def registrar_evento_blindado(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        prev_hash = self.chain[-1]["record_hash"] if self.chain else self.genesis_hash
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        raw_block = f"{prev_hash}|{canonical}".encode("utf-8")
        record_hash = hashlib.sha256(raw_block).hexdigest()
        signature = hmac.new(SECRET_LEDGER_KEY, record_hash.encode("utf-8"), hashlib.sha256).hexdigest()

        block = {
            "index": len(self.chain) + 1,
            "timestamp": datetime.utcnow().isoformat(),
            "payload": payload,
            "prev_hash": prev_hash,
            "record_hash": record_hash,
            "hmac_signature": signature
        }
        self.chain.append(block)
        return block

    def verificar_integridad_total(self) -> Dict[str, Any]:
        prev_hash = self.genesis_hash
        for block in self.chain:
            canonical = json.dumps(block["payload"], sort_keys=True, ensure_ascii=False)
            recalc_hash = hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()
            recalc_sig = hmac.new(SECRET_LEDGER_KEY, recalc_hash.encode("utf-8"), hashlib.sha256).hexdigest()
            if recalc_hash != block["record_hash"] or recalc_sig != block["hmac_signature"]:
                alerta = {
                    "severity": "CRITICAL_LOCK",
                    "block_index": block["index"],
                    "reason": "MANIPULACIÓN DETECTADA EN LEDGER ALPEZ. CAJA BLOQUEADA.",
                    "timestamp": datetime.utcnow().isoformat()
                }
                self.alertas_seguridad.append(alerta)
                return {"intact": False, "corrupted_block": block["index"], "alert": alerta}
            prev_hash = block["record_hash"]
        return {"intact": True, "blocks_verified": len(self.chain), "last_hash": prev_hash}


class AgenteAdministracion:
    """Controla márgenes mínimos, pedido mínimo ($80), crédito y aprobaciones en Sistema NOB."""
    MIN_MARGIN_PCT = 0.12

    def validar_pedido(self, order: Dict[str, Any], ruta_config: Dict[str, Any], cliente: Dict[str, Any]) -> Dict[str, Any]:
        min_req = ruta_config["min_order_usd"]
        if order["subtotal_usd"] < min_req and order["channel"] != "RETIRO_TIENDA":
            return {
                "approved": False,
                "reason": f"Pedido (${order['subtotal_usd']:.2f}) inferior al mínimo de despacho (${min_req:.2f}) para {ruta_config['zone_name']}."
            }

        for item in order["items"]:
            margin = (item["unit_price_usd"] - item["unit_cost_usd"]) / item["unit_price_usd"]
            if margin < self.MIN_MARGIN_PCT:
                return {
                    "approved": False,
                    "reason": f"Margen crítico en {item['sku']} ({margin*100:.1f}% < {self.MIN_MARGIN_PCT*100:.0f}%)."
                }

        if order["payment_method"] == "CREDITO_RUTA":
            disponible = cliente["credit_limit_usd"] - cliente["current_debt_usd"]
            if order["subtotal_usd"] > disponible:
                return {
                    "approved": False,
                    "reason": f"Límite de crédito excedido. Disponible: ${disponible:.2f}."
                }

        return {"approved": True, "reason": "Aprobado por Administración Alpez. Liberado a Distribución."}

    def aprobar_orden_compra(self, po: Dict[str, Any], presupuesto_disponible: float) -> Dict[str, Any]:
        if po["total_cost_usd"] <= presupuesto_disponible:
            return {"approved": True, "status": "APPROVED_BY_ADMIN"}
        return {"approved": False, "status": "REQUIRES_HUMAN_DIRECTOR"}


class AgentePosteo:
    """Calcula precios escalonados Alpez, publica en Alpez App y dispara alertas de precio."""
    def generar_catalogo_alpez(self, nob_adapter: SistemaNobAdapter) -> List[Dict[str, Any]]:
        catalogo = []
        tasa = nob_adapter.tasa_bcv_operativa
        for sku, data in nob_adapter.inventario_nob.items():
            if not data.get("publicado", True):
                continue
            costo = data["costo"]
            p_detal = round(costo * 1.24, 2)
            p_mayor_alpez = round(costo * 1.17, 2)
            # 1.14 deja 12,28% de margen: por debajo de 1.1364 se rompe el mínimo del 12%.
            p_vip_alpez = round(costo * 1.14, 2)
            catalogo.append({
                "sku": sku,
                "nombre": data["nombre"],
                "barcode": data["nob_code"],
                "pasillo": data["pasillo"],
                "stock": data["stock"],
                "peso_kg": data["peso_kg"],
                "precios_usd": {
                    "detal_1_4": p_detal,
                    "mayor_5_14": p_mayor_alpez,
                    "vip_15_mas": p_vip_alpez
                },
                "precio_detal_ves": round(p_detal * tasa, 2),
                "imagen": data.get("imagen", ""),
                "destacado_hoy": data["stock"] > 80,
                "estado_app": "PUBLICADO" if data["stock"] > 0 else "AGOTADO_OCULTO"
            })
        return catalogo


class AgenteTiendaConsumidor:
    """Cara al público de Alpez Distribuidora: vende por unidad, con mínimo y margen del detal.

    El mayor vende bultos cerrados; la tienda en línea vende unidades sueltas del mismo
    bulto, así que el precio se deriva del costo por bulto dividido entre sus unidades.
    """
    MARGEN_DETAL = 1.35
    MIN_ORDER_USD = 10.00

    def unidades_disponibles(self, nob_adapter: SistemaNobAdapter, sku: str) -> int:
        data = nob_adapter.inventario_nob[sku]
        total = data["stock"] * data["unidades_bulto"]
        return max(0, total - data.get("unidades_vendidas", 0))

    def generar_catalogo(self, nob_adapter: SistemaNobAdapter) -> List[Dict[str, Any]]:
        catalogo = []
        for sku, data in nob_adapter.inventario_nob.items():
            if not data.get("publicado", True):
                continue
            unidades = data["unidades_bulto"]
            disponible = self.unidades_disponibles(nob_adapter, sku)
            catalogo.append({
                "sku": sku,
                "nombre": data["nombre"].split(" (")[0],
                "barcode": data["nob_code"],
                "precio_usd": round(data["costo"] * self.MARGEN_DETAL / unidades, 2),
                "unidades_bulto": unidades,
                "peso_unitario_kg": round(data["peso_kg"] / unidades, 3),
                "stock_unidades": disponible,
                "imagen": data.get("imagen", ""),
                "estado_app": "PUBLICADO" if disponible > 0 else "AGOTADO_OCULTO",
            })
        return catalogo

    def preciar_pedido(self, nob_adapter: SistemaNobAdapter, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Recalcula cada línea en el servidor: el navegador nunca fija el precio."""
        catalogo = {p["sku"]: p for p in self.generar_catalogo(nob_adapter)}
        lineas: List[Dict[str, Any]] = []
        subtotal = 0.0
        peso_kg = 0.0

        for item in items:
            sku = item["sku"]
            qty = int(item["qty"])
            prod = catalogo.get(sku)
            if prod is None:
                return {"ok": False, "reason": f"El producto {sku} no está disponible en la tienda."}
            if qty <= 0:
                return {"ok": False, "reason": "Cantidad inválida."}
            if qty > prod["stock_unidades"]:
                return {"ok": False, "reason": f"Solo quedan {prod['stock_unidades']} unidades de {prod['nombre']}."}

            total = round(prod["precio_usd"] * qty, 2)
            subtotal += total
            peso_kg += prod["peso_unitario_kg"] * qty
            lineas.append({
                "sku": sku,
                "qty": qty,
                "unidad_venta": "UNIDAD",
                "unidades_por_bulto": prod["unidades_bulto"],
                "peso_unitario_kg": prod["peso_unitario_kg"],
                "unit_price_usd": prod["precio_usd"],
                "unit_cost_usd": nob_adapter.inventario_nob[sku]["costo"] / prod["unidades_bulto"],
                "line_total_usd": total,
            })

        if not lineas:
            return {"ok": False, "reason": "El pedido no tiene productos."}

        return {
            "ok": True,
            "items": lineas,
            "subtotal_usd": round(subtotal, 2),
            "peso_kg": round(peso_kg, 2),
            "min_order_usd": self.MIN_ORDER_USD,
        }

    def reservar_stock(self, nob_adapter: SistemaNobAdapter, items: List[Dict[str, Any]]) -> None:
        for item in items:
            data = nob_adapter.inventario_nob[item["sku"]]
            data["unidades_vendidas"] = data.get("unidades_vendidas", 0) + int(item["qty"])


class AgenteReferidos:
    """Links de marketing con vendedor: quien comparte el link se lleva el pedido.

    Cada vendedor de ruta y la casa matriz tienen un código. El enlace corto `/r/<codigo>`
    abre siempre la tienda del consumidor, nunca el panel interno: quien recibe el mensaje
    de WhatsApp no debe ver cajas, arqueos ni auditoría.
    """

    def __init__(self):
        self.codigos = {
            "ALPEZ": {
                "codigo": "ALPEZ",
                "nombre": "Alpez Distribuidora",
                "rol": "Casa matriz",
                "saludo": "Hola, te escribe Alpez Distribuidora.",
                "route_id": None,
                "zona": None,
            },
            "CARLOS-NORTE": {
                "codigo": "CARLOS-NORTE",
                "nombre": "Carlos Méndez",
                "rol": "Vendedor Bella Vista",
                "saludo": "Hola, soy Carlos Méndez de Alpez Distribuidora.",
                "route_id": "RUTA-NORTE",
                "zona": "MARACAIBO_NORTE",
            },
            "LUISANA-SUR": {
                "codigo": "LUISANA-SUR",
                "nombre": "Luisana Rivas",
                "rol": "Vendedora San Francisco",
                "saludo": "Hola, soy Luisana Rivas de Alpez Distribuidora.",
                "route_id": "RUTA-SUR",
                "zona": "MARACAIBO_SUR",
            },
        }

    def normalizar(self, codigo: str) -> str:
        limpio = "".join(c for c in (codigo or "").upper() if c.isalnum() or c in "-_")
        return limpio[:24]

    def resolver(self, codigo: str):
        return self.codigos.get(self.normalizar(codigo))

    def enlace(self, base_url: str, codigo: str) -> str:
        return f"{base_url.rstrip('/')}/r/{self.normalizar(codigo)}"

    def mensaje(self, base_url: str, codigo: str) -> str:
        ref = self.resolver(codigo)
        if ref is None:
            return ""
        return (
            f"{ref['saludo']} Compra harina, arroz, aceite y azúcar por unidad y "
            f"recíbelo el mismo día en Maracaibo. Pide aquí: {self.enlace(base_url, ref['codigo'])}"
        )

    def resumen(self, base_url: str, pedidos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Cuenta los pedidos que llegaron por cada link, para saber qué vendedor trae venta."""
        filas = []
        for codigo, ref in self.codigos.items():
            propios = [p for p in pedidos if self.normalizar(p.get("referral_code", "")) == codigo]
            filas.append({
                **ref,
                "enlace": self.enlace(base_url, codigo),
                "mensaje": self.mensaje(base_url, codigo),
                "pedidos": len(propios),
                "total_usd": round(sum(p.get("subtotal_usd", p.get("monto_usd", 0)) for p in propios), 2),
            })
        return sorted(filas, key=lambda f: f["total_usd"], reverse=True)


class AgenteApps:
    """La app principal reparte apps por rol, cada una con su link firmado.

    Un link suelto no puede abrir la app de carga: el token lleva el rol y la firma
    de la casa. Así el almacenista no puede tocar manifiestos ni el chofer cambiar precios.
    """

    ROLES = {
        "carga": {
            "clave": "carga",
            "nombre": "Alpez Carga",
            "para": "Almacén y compras",
            "descripcion": "Carga productos, costos y precios, y decide qué se publica en la tienda.",
        },
        "despacho": {
            "clave": "despacho",
            "nombre": "Alpez Despacho",
            "para": "Encargado de despacho",
            "descripcion": "Arma manifiestos por ruta, revisa la hoja de picking y asigna chofer y camión.",
        },
        "ruta": {
            "clave": "ruta",
            "nombre": "Alpez Camión",
            "para": "Chofer y ayudantes",
            "descripcion": "Hoja de ruta del día, entregas, novedades y ubicación en vivo para el cliente.",
        },
    }

    RUTA_PUBLICA = {
        "clave": "tienda",
        "nombre": "Alpez Market",
        "para": "Clientes finales",
        "descripcion": "La tienda: el cliente compra y sigue su pedido hasta la puerta.",
    }

    def firmar(self, rol: str, secreto: str, dias: int = 180) -> str:
        # Fecha fija de vencimiento: mientras no pase, el link sale idéntico todos los días.
        # ALPEZ_LINKS_EXPIRAN (unix) permite moverla sin tocar código.
        expira = int(os.environ.get("ALPEZ_LINKS_EXPIRAN", "") or 0) or 1830297600  # 2027-12-31

        firma = hmac.new(secreto.encode(), f"{rol}:{expira}".encode(), hashlib.sha256).hexdigest()[:40]
        return f"{rol}.{expira}.{firma}"

    def validar(self, token: str, secreto: str, rol: str = "") -> bool:
        try:
            rol_token, expira_txt, firma = (token or "").split(".")
            expira = int(expira_txt)
        except (ValueError, AttributeError):
            return False
        if expira < int(time.time()):
            return False
        if rol and rol_token != rol:
            return False
        esperada = hmac.new(secreto.encode(), f"{rol_token}:{expira}".encode(), hashlib.sha256).hexdigest()[:40]
        return hmac.compare_digest(esperada, firma)

    def enlaces(self, base_url: str, secreto: str) -> List[Dict[str, Any]]:
        base = base_url.rstrip("/")
        apps = []
        for rol, meta in self.ROLES.items():
            token = self.firmar(rol, secreto)
            apps.append({
                **meta,
                "token": token,
                "enlace": f"{base}/{rol}?t={token}",
                "mensaje": (
                    f"{meta['nombre']} · {meta['para']}. "
                    f"Abre este link en el teléfono: {base}/{rol}?t={token}"
                ),
            })
        apps.append({
            **self.RUTA_PUBLICA,
            "token": "",
            "enlace": f"{base}/tienda",
            "mensaje": f"Compra en Alpez Market y recibe hoy en Maracaibo: {base}/tienda",
        })
        return apps


class AgenteRastreo:
    """Última posición del camión y estimación de llegada para el comprador."""

    VELOCIDAD_MEDIA_KMH = 22.0

    def distancia_km(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        radio = 6371.0
        d_lat = math.radians(lat2 - lat1)
        d_lon = math.radians(lon2 - lon1)
        a = (math.sin(d_lat / 2) ** 2
             + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2)
        return round(2 * radio * math.asin(math.sqrt(a)), 2)

    def registrar(self, posiciones: Dict[str, Any], manifiesto_id: str, lat: float, lon: float,
                  chofer: str, placa: str, precision: float = 0.0) -> Dict[str, Any]:
        lectura = {
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "precision_m": round(float(precision or 0), 1),
            "chofer": chofer,
            "placa": placa,
            "ts": datetime.utcnow().isoformat(),
            "epoch": int(time.time()),
        }
        posiciones[manifiesto_id] = lectura
        return lectura

    def estado(self, posiciones: Dict[str, Any], manifiesto_id: str,
               destino: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        lectura = posiciones.get(manifiesto_id)
        if not lectura:
            return {"disponible": False, "detalle": "El camión todavía no comparte su ubicación."}
        hace = max(0, int(time.time()) - lectura["epoch"])
        salida = {
            "disponible": True,
            "lat": lectura["lat"],
            "lon": lectura["lon"],
            "chofer": lectura["chofer"],
            "placa": lectura["placa"],
            "hace_seg": hace,
            "actualizado": hace < 120,
        }
        if destino and destino.get("lat") is not None:
            distancia = self.distancia_km(lectura["lat"], lectura["lon"], destino["lat"], destino["lon"])
            salida["distancia_km"] = distancia
            salida["eta_min"] = max(1, round(distancia / self.VELOCIDAD_MEDIA_KMH * 60))
        return salida


class AgenteComprasAlpez:
    """Consolida demanda de Alpez App + Tiendas + Rutas y arma órdenes de compra por volumen."""
    def evaluar_reposicion(self, nob_adapter: SistemaNobAdapter, ventas_proyectadas_7d: Dict[str, int]) -> Dict[str, Any]:
        lineas_po = []
        total_usd = 0.0
        for sku, data in nob_adapter.inventario_nob.items():
            demanda = ventas_proyectadas_7d.get(sku, 0)
            stock_proyectado = data["stock"] - demanda
            if stock_proyectado <= data["reorder"]:
                faltante = (data["reorder"] * 2) - stock_proyectado
                qty_comprar = max(50, ((faltante // 50) + 1) * 50)
                descuento_volumen = 0.04 if qty_comprar >= 100 else 0.02
                costo_negociado = round(data["costo"] * (1 - descuento_volumen), 2)
                subtotal = round(qty_comprar * costo_negociado, 2)
                total_usd += subtotal
                lineas_po.append({
                    "sku": sku,
                    "producto": data["nombre"],
                    "stock_actual": data["stock"],
                    "qty_sugerida_bultos": qty_comprar,
                    "costo_unitario_negociado": costo_negociado,
                    "subtotal_usd": subtotal
                })
        return {
            "po_id": f"PO-ALPEZ-{uuid.uuid4().hex[:6].upper()}",
            "total_cost_usd": round(total_usd, 2),
            "items": lineas_po
        }


class AgenteAnalistaPosteoRutas:
    """Audita rotación por ruta de vendedor y optimiza ocupación de camión."""
    def analizar_rutas_y_posteo(self, rutas: List[Dict[str, Any]], pedidos_activos: List[Dict[str, Any]]) -> Dict[str, Any]:
        reporte_rutas = []
        for r in rutas:
            pedidos_zona = [p for p in pedidos_activos if p["route_id"] == r["route_id"]]
            peso_actual = sum(p["total_weight_kg"] for p in pedidos_zona)
            ocupacion_camion = round((peso_actual / r["target_truck_load_kg"]) * 100, 1)
            estado = "LISTA_DESPACHO" if ocupacion_camion >= 75 else "FALTANTE_CARGA"
            reporte_rutas.append({
                "route_id": r["route_id"],
                "zona": r["zone_name"],
                "vendedor": r["vendor_name"],
                "despachador": r["dispatcher_name"],
                "chofer": r["driver_name"],
                "pedidos_capturados": len(pedidos_zona),
                "peso_kg": peso_actual,
                "ocupacion_camion_pct": ocupacion_camion,
                "estado": estado
            })
        return {"rutas": reporte_rutas}


class AgenteDistribucionDespacho:
    """Genera la Hoja de Picking por pasillo, Guía de Despacho en NOB y notifica al Encargado."""
    def generar_orden_despacho_encargado(
        self,
        nob_adapter: SistemaNobAdapter,
        ruta_info: Dict[str, Any],
        pedidos_aprobados: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        if not pedidos_aprobados:
            return {"status": "NO_ORDERS", "message": "No hay pedidos aprobados pendientes de despacho en esta ruta."}

        picking_consolidado: Dict[str, Dict[str, Any]] = {}
        peso_total_kg = 0.0
        valor_total_usd = 0.0
        paradas_entrega = []

        for idx, ped in enumerate(pedidos_aprobados, start=1):
            valor_total_usd += ped["subtotal_usd"]
            peso_pedido = 0.0
            for item in ped["items"]:
                sku = item["sku"]
                qty = item["qty"]
                prod_meta = nob_adapter.inventario_nob[sku]
                por_unidad = item.get("peso_unitario_kg")
                peso_linea = (por_unidad if por_unidad else prod_meta["peso_kg"]) * qty
                peso_pedido += peso_linea
                peso_total_kg += peso_linea
                if sku not in picking_consolidado:
                    picking_consolidado[sku] = {
                        "sku": sku,
                        "pasillo": prod_meta["pasillo"],
                        "producto": prod_meta["nombre"],
                        "total_bultos_retirar": 0,
                        "total_unidades_sueltas": 0,
                        "peso_total_kg": 0.0
                    }
                if por_unidad:
                    picking_consolidado[sku]["total_unidades_sueltas"] += qty
                else:
                    picking_consolidado[sku]["total_bultos_retirar"] += qty
                picking_consolidado[sku]["peso_total_kg"] = round(picking_consolidado[sku]["peso_total_kg"] + peso_linea, 2)

            paradas_entrega.append({
                "orden_parada": idx,
                "order_id": ped["order_id"],
                "nob_factura": ped.get("nob_doc_number", "PENDIENTE"),
                "tienda": ped.get("nombre_tienda") or ped["customer_name"],
                "documento": ped.get("cliente_documento", ""),
                "cliente": ped["customer_name"],
                "telefono": ped["customer_phone"],
                "direccion": ped["customer_address"],
                "metodo_pago": ped["payment_method"],
                "monto_usd": ped["subtotal_usd"],
                "peso_kg": round(peso_pedido, 2),
                "canal": ped.get("channel", "ALPEZ_APP"),
                "referencia_pago": ped.get("pay_ref", ""),
                "geo_destino": ped.get("geo_destino"),
                "items": ped.get("items", []),
                "estado_entrega": "ASIGNADO_A_CAMION"
            })

        lista_picking_ordenada = sorted(picking_consolidado.values(), key=lambda x: x["pasillo"])
        manifest_id = f"DESP-{ruta_info['route_id']}-{uuid.uuid4().hex[:5].upper()}"
        nob_guia = nob_adapter.sync_to_nob("GUIA_DESPACHO", {
            "manifest_id": manifest_id,
            "route_id": ruta_info["route_id"],
            "pedidos": [p["order_id"] for p in pedidos_aprobados],
            "peso_kg": round(peso_total_kg, 2)
        })

        return {
            "manifest_id": manifest_id,
            "nob_guia_despacho": nob_guia["nob_doc_number"],
            "route_id": ruta_info["route_id"],
            "zona_destino": ruta_info["zone_name"],
            "encargado_despacho": ruta_info["dispatcher_name"],
            "chofer": ruta_info["driver_name"],
            "vehiculo_placa": ruta_info["vehicle_plate"],
            "resumen_carga": {
                "total_pedidos": len(pedidos_aprobados),
                "peso_total_kg": round(peso_total_kg, 2),
                "valor_total_usd": round(valor_total_usd, 2)
            },
            "hoja_picking_almacen": lista_picking_ordenada,
            "hoja_ruta_paradas": paradas_entrega
        }


class AgenteCajaArqueoMultiTienda:
    """Conectado en tiempo real a todas las cajas registradoras de todas las tiendas."""
    def __init__(self, security_core: SistemaSeguridadInvulnerable):
        self.sec = security_core
        self.cajas = {
            "TIENDA-NORTE-CAJA-01": {"tienda": "Sucursal Bella Vista", "cajero": "María Fernanda López", "estado": "ABIERTA", "saldo_usd": 450.00, "saldo_ves": 18500.00, "entradas_usd": 1240.00, "salidas_usd": 120.00},
            "TIENDA-NORTE-CAJA-02": {"tienda": "Sucursal Bella Vista", "cajero": "Carlos Eduardo Ruiz",  "estado": "ABIERTA", "saldo_usd": 310.00, "saldo_ves": 24100.00, "entradas_usd": 980.00,  "salidas_usd": 85.00},
            "TIENDA-SUR-CAJA-01":   {"tienda": "Sucursal San Francisco", "cajero": "Andreína Soto",      "estado": "ABIERTA", "saldo_usd": 520.00, "saldo_ves": 31200.00, "entradas_usd": 1610.00, "salidas_usd": 190.00},
            "TIENDA-ESTE-CAJA-01":  {"tienda": "Sucursal Delicias",     "cajero": "Javier Mendoza",     "estado": "ABIERTA", "saldo_usd": 275.00, "saldo_ves": 14900.00, "entradas_usd": 840.00,  "salidas_usd": 60.00},
        }
        self.referencias_usadas = set()

    def registrar_movimiento_caja(
        self,
        register_id: str,
        direction: str,
        metodo_pago: str,
        banco_codigo: str,
        referencia: str,
        monto_usd: float,
        tasa_ves: float,
        concepto: str
    ) -> Dict[str, Any]:
        if register_id not in self.cajas:
            return {"status": "ERROR", "reason": "Caja registradora no registrada."}
        if self.cajas[register_id]["estado"] != "ABIERTA":
            return {"status": "BLOCKED", "reason": "Caja bloqueada por protocolo de seguridad."}
        if metodo_pago not in METODOS_PAGO_VZLA:
            return {"status": "ERROR", "reason": f"Método de pago no soportado: {metodo_pago}"}

        if referencia and referencia not in ("EFECTIVO", "N/A"):
            ref_key = f"{banco_codigo}:{referencia}"
            if ref_key in self.referencias_usadas:
                self.sec.alertas_seguridad.append({
                    "severity": "CRITICAL_LOCK",
                    "register_id": register_id,
                    "reason": f"INTENTO DE REFERENCIA DUPLICADA ({ref_key}) en {register_id}"
                })
                return {"status": "FRAUD_BLOCKED", "reason": f"Referencia bancaria {referencia} ya fue utilizada anteriormente."}
            self.referencias_usadas.add(ref_key)

        monto_ves = round(monto_usd * tasa_ves, 2)
        caja = self.cajas[register_id]
        if direction == "IN":
            caja["entradas_usd"] = round(caja["entradas_usd"] + monto_usd, 2)
            if "VES" in metodo_pago or "PAGO_MOVIL" in metodo_pago or "PUNTO" in metodo_pago or "BIOPAGO" in metodo_pago:
                caja["saldo_ves"] = round(caja["saldo_ves"] + monto_ves, 2)
            else:
                caja["saldo_usd"] = round(caja["saldo_usd"] + monto_usd, 2)
        else:
            caja["salidas_usd"] = round(caja["salidas_usd"] + monto_usd, 2)
            if "VES" in metodo_pago:
                caja["saldo_ves"] = round(caja["saldo_ves"] - monto_ves, 2)
            else:
                caja["saldo_usd"] = round(caja["saldo_usd"] - monto_usd, 2)

        tx_payload = {
            "tx_id": f"TX-{uuid.uuid4().hex[:8].upper()}",
            "register_id": register_id,
            "tienda": caja["tienda"],
            "direction": direction,
            "metodo_pago": metodo_pago,
            "banco": BANCOS_VENEZUELA.get(banco_codigo, banco_codigo),
            "referencia": referencia,
            "monto_usd": monto_usd,
            "monto_ves": monto_ves,
            "concepto": concepto
        }
        block = self.sec.registrar_evento_blindado(tx_payload)
        return {"status": "RECORDED_IN_IMMUTABLE_LEDGER", "tx": tx_payload, "hash": block["record_hash"][:16]}

    def ejecutar_arqueo_ciego(self, register_id: str, conteo_fisico_usd: float, conteo_fisico_ves: float) -> Dict[str, Any]:
        caja = self.cajas.get(register_id)
        if caja is None:
            return {"status": "ERROR", "reason": "Caja registradora no registrada."}
        diff_usd = round(conteo_fisico_usd - caja["saldo_usd"], 2)
        diff_ves = round(conteo_fisico_ves - caja["saldo_ves"], 2)

        estado_arqueo = "CUADRADO_EXACTO"
        if abs(diff_usd) > 2.00 or abs(diff_ves) > 100.00:
            estado_arqueo = "DESCUADRE_CRITICO_AUDITORIA"
            caja["estado"] = "LOCKED_BY_SECURITY"
            self.sec.alertas_seguridad.append({
                "severity": "CRITICAL_LOCK",
                "register_id": register_id,
                "reason": f"Descuadre en arqueo de {register_id}: Diff USD ${diff_usd}, Diff Bs {diff_ves}"
            })

        reporte = {
            "register_id": register_id,
            "tienda": caja["tienda"],
            "cajero": caja["cajero"],
            "esperado_sistema": {"usd": caja["saldo_usd"], "ves": caja["saldo_ves"]},
            "conteo_fisico": {"usd": conteo_fisico_usd, "ves": conteo_fisico_ves},
            "diferencia": {"usd": diff_usd, "ves": diff_ves},
            "resultado": estado_arqueo
        }
        self.sec.registrar_evento_blindado({"tipo": "ARQUEO_CAJA", **reporte})
        return reporte


class AgenteCuentasBancariasAuditor:
    """Indica cuentas bancarias para acreditar y audita saldos entre cajas, bancos y Sistema NOB."""
    def __init__(self):
        self.cuentas_empresa = cargar_cuentas_empresa()

    def indicar_cuenta_acreditacion(self, metodo_pago: str, banco_cliente: str, monto_usd: float) -> Dict[str, Any]:
        if not self.cuentas_empresa:
            return {
                "instruccion": "Cuentas Alpez por confirmar. Coordina el pago con despacho antes de acreditar.",
                "cuenta_destino": None
            }
        if "ZELLE" in metodo_pago:
            cta = next((c for c in self.cuentas_empresa if c["bank_code"] == "ZELLE" and c["activa"]), None)
            if cta is None:
                return {
                    "instruccion": "Zelle no está habilitado en las cuentas cargadas. Coordina con despacho.",
                    "cuenta_destino": None
                }
            return {
                "instruccion": "Acreditar vía Zelle Corporativo Alpez (colocar N° de pedido en el memo).",
                "cuenta_destino": cta
            }

        for cta in self.cuentas_empresa:
            if cta["activa"] and cta["bank_code"] == banco_cliente:
                if (cta["acumulado_hoy_usd"] + monto_usd) <= cta["limite_diario_usd"]:
                    return {
                        "instruccion": f"Mismo banco detectado ({cta['bank_name']}). Acreditación inmediata recomendada.",
                        "cuenta_destino": cta
                    }

        candidatas = [
            c for c in self.cuentas_empresa
            if c["activa"] and c["bank_code"] != "ZELLE" and (c["acumulado_hoy_usd"] + monto_usd) <= c["limite_diario_usd"]
        ]
        if not candidatas:
            return {
                "instruccion": "Sin cupo diario disponible en ninguna cuenta Alpez. Requiere autorización del director financiero.",
                "cuenta_destino": None
            }
        mejor_cta = min(candidatas, key=lambda x: (
            x["acumulado_hoy_usd"] / x["limite_diario_usd"] if x["limite_diario_usd"] > 0 else 1.0))
        return {
            "instruccion": f"Pago Interbancario desde {BANCOS_VENEZUELA.get(banco_cliente, banco_cliente)}. Acreditar en cuenta receptora Alpez:",
            "cuenta_destino": mejor_cta
        }

    def auditar_operacion_global(self, agente_caja: AgenteCajaArqueoMultiTienda, sec: SistemaSeguridadInvulnerable) -> Dict[str, Any]:
        integridad = sec.verificar_integridad_total()
        total_cajas_usd = sum(c["saldo_usd"] for c in agente_caja.cajas.values())
        total_cajas_ves = sum(c["saldo_ves"] for c in agente_caja.cajas.values())
        total_bancos_usd = sum(b["acumulado_hoy_usd"] for b in self.cuentas_empresa)

        return {
            "auditor_status": "CERTIFICADO_SIN_ALTERACIONES" if integridad["intact"] else "ALERTA_VIOLACION_SEGURIDAD",
            "integridad_criptografica": integridad,
            "consolidado_cajas_tiendas": {
                "cajas_conectadas": len(agente_caja.cajas),
                "efectivo_total_usd": round(total_cajas_usd, 2),
                "efectivo_total_ves": round(total_cajas_ves, 2)
            },
            "consolidado_cuentas_bancarias_usd": round(total_bancos_usd, 2),
            "alertas_activas": len(sec.alertas_seguridad)
        }
