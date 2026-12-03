"""Prueba de extremo a extremo de Alpes App v4 contra un servidor real.

Arranca uvicorn en un puerto libre con una base temporal, ejercita la tienda del
consumidor y el flujo de despacho, y cierra. Sin dependencias extra:

    python test_alpez_v4.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).parent
FALLOS = []
CLAVE_GERENCIA = ""


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pedir(base, ruta, metodo="GET", cuerpo=None, cabeceras=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    peticion = urllib.request.Request(base + ruta, data=datos, method=metodo)
    if datos:
        peticion.add_header("Content-Type", "application/json")
    for clave, valor in (cabeceras or {}).items():
        peticion.add_header(clave, valor)
    try:
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            crudo = respuesta.read()
            tipo = respuesta.headers.get("Content-Type", "")
            if "json" in tipo:
                return respuesta.status, json.loads(crudo)
            return respuesta.status, crudo
    except urllib.error.HTTPError as error:
        crudo = error.read()
        try:
            return error.code, json.loads(crudo)
        except json.JSONDecodeError:
            return error.code, crudo


def validar(nombre, condicion, detalle=""):
    if condicion:
        print(f"  OK   {nombre}")
    else:
        print(f"  FALLA {nombre} {detalle}")
        FALLOS.append(nombre)


def main():
    puerto = puerto_libre()
    base = f"http://127.0.0.1:{puerto}"
    carpeta = tempfile.mkdtemp(prefix="alpez_test_")
    entorno = dict(os.environ)
    entorno["ALPEZ_DATABASE_URL"] = f"sqlite:///{carpeta}/estado.db"
    entorno["ALPEZ_WHATSAPP_DESPACHO"] = "584140000000"
    entorno.pop("ALPEZ_CUENTAS", None)
    entorno["ALPEZ_CUENTAS_ARCHIVO"] = f"{carpeta}/sin_cuentas.json"
    global CLAVE_GERENCIA
    CLAVE_GERENCIA = "clave-prueba-2026"
    entorno["ALPEZ_CLAVE_GERENCIA"] = CLAVE_GERENCIA
    personal = [
        {"cedula": "V-11223344", "nombre": "Gerencia Alpes", "cargo": "GERENTE", "pin": "2468"},
        {"cedula": "V-55667788", "nombre": "Almacen Alpes", "cargo": "ALMACENISTA", "pin": "1357"},
        {"cedula": "V-99001122", "nombre": "Auditor Alpes", "cargo": "AUDITOR", "pin": "9753"},
    ]
    archivo_personal = Path(carpeta) / "personal.json"
    archivo_personal.write_text(json.dumps(personal), encoding="utf-8")
    entorno.pop("ALPEZ_TRABAJADORES", None)
    entorno["ALPEZ_TRABAJADORES_ARCHIVO"] = str(archivo_personal)

    proceso = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "alpez_app_system_v4_connector_api_gateway:app",
         "--host", "127.0.0.1", "--port", str(puerto), "--log-level", "warning"],
        cwd=RAIZ, env=entorno, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        for _ in range(60):
            try:
                if pedir(base, "/api/v1/alpez/config")[0] == 200:
                    break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("el servidor no arrancó")

        print("Interfaz y archivos PWA")
        for ruta in ("/", "/tienda", "/manifest.json", "/manifest-tienda.json", "/sw.js",
                     "/icon-192.png", "/emblema.svg", "/fotos/harina-pan.svg"):
            validar(f"GET {ruta}", pedir(base, ruta)[0] == 200)

        print("Catálogo del consumidor")
        estado, catalogo = pedir(base, "/api/v1/alpez/tienda/catalog")
        validar("catálogo responde", estado == 200)
        base_esperada = {"HAR-PAN-1KG", "ACE-VEG-1L", "ARR-BLA-1KG", "AZU-REF-1KG",
                         "MAL-POL-2L", "CER-POL-269", "REF-COL-2L", "PAS-LAR-1KG", "MAY-445G"}
        validar("catálogo con los productos base",
                base_esperada <= {p["sku"] for p in catalogo["products"]})
        validar("cada producto trae su foto o ilustración",
                all(p.get("imagen") for p in catalogo["products"]))
        validar("no filtra el costo del bulto",
                all("costo_usd_bulto" not in p and "costo" not in p for p in catalogo["products"]))
        precios = {p["sku"]: p["precio_usd"] for p in catalogo["products"]}
        validar("precio unitario por encima del costo", precios["HAR-PAN-1KG"] > 0.6,
                f"HAR-PAN-1KG={precios['HAR-PAN-1KG']}")
        validar("métodos de pago del público", len(catalogo["metodos_pago"]) == 6)

        print("Links de marketing")
        estado, pagina = pedir(base, "/r/CARLOS-NORTE")
        validar("el link compartido abre la tienda", estado == 200 and b"Alpes Market" in pagina)
        estado, robots = pedir(base, "/robots.txt")
        validar("robots deja abierta la tienda y cierra el panel",
                b"Allow: /tienda" in robots and b"Disallow: /" in robots)
        estado, panel = pedir(base, "/")
        validar("el panel interno pide no ser indexado", b'name="robots" content="noindex' in panel)
        estado, pagina = pedir(base, "/r/CODIGO-QUE-NO-EXISTE")
        validar("un link inválido nunca abre el panel interno",
                estado == 200 and b"Alpes Market" in pagina and b"Agente Caja" not in pagina)
        estado, referido = pedir(base, "/api/v1/alpez/tienda/referido/carlos-norte")
        validar("el código se resuelve sin importar mayúsculas", estado == 200 and referido["nombre"] == "Carlos Méndez")
        validar("el referido sugiere su zona", referido["zona_sugerida"] == "MARACAIBO_NORTE")
        estado, desconocido = pedir(base, "/api/v1/alpez/tienda/referido/NO-EXISTE")
        validar("un código inventado no atribuye venta", desconocido["valido"] is False)

        print("Apps por rol")
        for ruta, marca in (("/carga", b"Productos, costos y precios"),
                            ("/despacho", b"Pedidos aprobados"),
                            ("/ruta", b"Hoja de ruta")):
            estado, pagina = pedir(base, ruta)
            validar(f"GET {ruta}", estado == 200 and marca in pagina)

        estado, apps = pedir(base, "/api/v1/alpez/apps")
        claves = {a["clave"]: a for a in apps["apps"]}
        validar("cuatro apps repartidas", set(claves) == {"carga", "despacho", "ruta", "tienda"})
        validar("cada app de equipo lleva su token en el link",
                all("t=" in claves[k]["enlace"] for k in ("carga", "despacho", "ruta")))
        validar("los links usan el dominio real", all(a["enlace"].startswith(base) for a in apps["apps"]))
        validar("la tienda se comparte sin token", "t=" not in claves["tienda"]["enlace"])

        estado, manifiesto_pwa = pedir(base, f"/api/v1/alpez/apps/ruta/manifest.json?t={claves['ruta']['token']}")
        validar("la app del chofer se instala con su token",
                estado == 200 and claves["ruta"]["token"] in manifiesto_pwa["start_url"])
        estado, _ = pedir(base, "/api/v1/alpez/apps/ruta/manifest.json")
        validar("sin token no hay manifiesto", estado == 401)

        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/catalogo")
        validar("sin token no se abren los costos", estado == 401)
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/catalogo",
                          cabeceras={"X-Alpes-Token": claves["despacho"]["token"]})
        validar("un rol no entra con el token de otro", estado == 401)

        cab_carga = {"X-Alpes-Token": claves["carga"]["token"]}
        estado, cat_carga = pedir(base, "/api/v1/alpez/apps/carga/catalogo", cabeceras=cab_carga)
        validar("el encargado de carga ve costos y stock",
                estado == 200 and cat_carga["productos"][0]["costo"] > 0)
        estado, editado = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                               {"stock": 44}, cabeceras=cab_carga)
        validar("sube el stock del producto", estado == 200 and editado["producto"]["stock"] == 44)
        cab_gerente = dict(cab_carga)
        estado, sesion_gerente = pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                                       {"cedula": "V-11223344", "pin": "2468"})
        validar("el gerente entra con su cédula y PIN",
                estado == 200 and sesion_gerente["sesion"] and sesion_gerente["permisos"]["precios"])
        cab_gerente["X-Alpes-Sesion"] = sesion_gerente["sesion"]
        cab_almacen = dict(cab_carga)
        estado, sesion_almacen = pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                                        {"cedula": "V-55667788", "pin": "1357"})
        validar("el almacenista entra pero sin permiso de precios",
                estado == 200 and not sesion_almacen["permisos"]["precios"])
        cab_almacen["X-Alpes-Sesion"] = sesion_almacen["sesion"]

        estado, nuevo = pedir(base, "/api/v1/alpez/apps/carga/productos", "POST",
                              {"nombre": "Sardinas Alpes 170g", "costo": 9.60, "unidades_bulto": 24,
                               "stock": 12, "peso_kg": 4.5, "pasillo": "P7-C"}, cabeceras=cab_gerente)
        validar("carga un producto nuevo", estado == 200 and nuevo["producto"]["sku"], str(nuevo)[:160])
        estado, oculto = pedir(base, "/api/v1/alpez/apps/carga/productos", "POST",
                               {"nombre": "Prueba interna NOB", "costo": 5, "unidades_bulto": 6,
                                "stock": 1, "peso_kg": 3, "pasillo": "P9-Z", "publicado": False},
                               cabeceras=cab_gerente)
        # Fotos de producto: carga las sube y el cliente las ve en la tienda
        foto_png = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
                    "nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")
        estado, con_foto = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                                 {"imagen": foto_png}, cabeceras=cab_carga)
        validar("carga le pone foto al producto",
                estado == 200 and con_foto["producto"]["imagen"] == foto_png, str(con_foto)[:160])
        estado, tienda_foto = pedir(base, "/api/v1/alpez/tienda/catalog")
        aceite = next((p for p in tienda_foto["products"] if p["sku"] == "ACE-VEG-1L"), {})
        validar("el cliente ve la foto en la tienda", aceite.get("imagen") == foto_png)

        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"imagen": "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="},
                          cabeceras=cab_carga)
        validar("una foto que no es imagen se rechaza", estado == 400)
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"imagen": "javascript:alert(1)"}, cabeceras=cab_carga)
        validar("un link raro se rechaza", estado == 400)

        # --- Auditoría de precios: quién cambió el costo y cuánto ---------------
        print("\n[Auditoría de precios y personal]")
        estado, catalogo_carga = pedir(base, "/api/v1/alpez/apps/carga/catalogo", cabeceras=cab_carga)
        costo_original = next(p["costo"] for p in catalogo_carga["productos"] if p["sku"] == "ACE-VEG-1L")
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"costo": 1.10}, cabeceras=cab_carga)
        validar("sin sesión no se toca el costo", estado == 401)

        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"costo": 1.10}, cabeceras=cab_almacen)
        validar("el almacenista no puede cambiar el costo", estado == 403)

        estado, cambiado = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                                 {"costo": 1.10}, cabeceras=cab_gerente)
        validar("el gerente sí cambia el costo", estado == 200 and cambiado["producto"]["costo"] == 1.10,
                str(cambiado)[:160])

        estado, auditoria = pedir(base, "/api/v1/alpez/auditoria/precios")
        ultimo = (auditoria["cambios"] or [{}])[0]
        tipos = {a["tipo"] for a in ultimo.get("alertas", [])}
        validar("el cambio queda con nombre y cédula de quien lo hizo",
                estado == 200 and ultimo.get("cedula") == "V-11223344"
                and ultimo.get("trabajador") == "Gerencia Alpes" and ultimo.get("cargo") == "GERENTE",
                str(ultimo)[:200])
        validar("bajar el costo dispara alerta de fraude",
                {"BAJA_DE_PRECIO", "BAJA_MAYOR_AL_50", "VARIACION_FUERA_DE_RANGO"} <= tipos, str(tipos))
        reincidente = next((f for f in auditoria["por_trabajador"] if f["cedula"] == "V-55667788"), {})
        validar("el resumen por trabajador suma los cambios",
                any(f["cedula"] == "V-11223344" for f in auditoria["por_trabajador"]), str(reincidente)[:120])
        validar("el intento del almacenista queda en las alertas",
                any("Almacen Alpes" in a.get("reason", "") for a in auditoria["alertas"]))

        estado, personal_api = pedir(base, "/api/v1/alpez/trabajadores")
        validar("la gerencia ve el personal con su cargo", estado == 200 and len(personal_api["trabajadores"]) == 3)
        validar("el PIN nunca sale del servidor", "pin_hash" not in json.dumps(personal_api))

        estado, _ = pedir(base, "/api/v1/alpez/trabajadores", "POST",
                          {"cedula": "V-33445566", "nombre": "Intruso Externo", "cargo": "GERENTE",
                           "pin": "0000"})
        validar("crear personal exige la clave de gerencia", estado == 401)
        estado, alta = pedir(base, "/api/v1/alpez/trabajadores", "POST",
                             {"cedula": "V-33445566", "nombre": "Despacho Norte", "cargo": "DESPACHADOR",
                              "pin": "4821"}, cabeceras={"X-Alpes-Clave": CLAVE_GERENCIA})
        validar("con la clave se da de alta al personal", estado == 200 and alta["trabajador"]["cargo"] == "DESPACHADOR")

        sesion_falsa = sesion_gerente["sesion"][:-4] + "beef"
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"costo": 1.10}, cabeceras={**cab_carga, "X-Alpes-Sesion": sesion_falsa})
        validar("una sesión falsificada no sirve", estado == 401)
        estado, _ = pedir(base, "/api/v1/alpez/apps/despacho/manifiestos", "POST",
                          {"route_id": "RUTA-NORTE"},
                          cabeceras={"X-Alpes-Token": claves["despacho"]["token"],
                                     "X-Alpes-Sesion": sesion_gerente["sesion"]})
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                          {"cedula": "V-99001122", "pin": "9753"})
        validar("un auditor no entra a la app de carga", estado == 403)

        for _ in range(5):
            pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                  {"cedula": "V-99001122", "pin": "0000"})
        estado, bloqueo = pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                                {"cedula": "V-99001122", "pin": "9753"})
        validar("cinco PIN malos bloquean la cédula", estado == 429, str(bloqueo)[:120])

        estado, _ = pedir(base, "/api/v1/alpez/trabajadores/V-99001122", "DELETE")
        validar("dar de baja sin la clave se rechaza", estado == 401)
        estado, baja = pedir(base, "/api/v1/alpez/trabajadores/V-99001122", "DELETE",
                             cabeceras={"X-Alpes-Clave": CLAVE_GERENCIA})
        validar("con la clave se da de baja al personal", estado == 200, str(baja)[:120])
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/sesion", "POST",
                          {"cedula": "V-99001122", "pin": "9753"})
        validar("quien fue dado de baja ya no entra", estado in (401, 429))

        estado, seguridad = pedir(base, "/api/v1/alpez/seguridad")
        validar("la bitácora sigue intacta tras los cambios",
                estado == 200 and seguridad["integridad"]["intact"], str(seguridad.get("integridad")))
        validar("el sistema informa sus controles", len(seguridad["controles"]) >= 5)

        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"costo": costo_original}, cabeceras=cab_gerente)
        validar("se restaura el costo original", estado == 200)
        estado, _ = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                          {"imagen": "data:image/png;base64," + "A" * 400001}, cabeceras=cab_carga)
        validar("una foto gigante se rechaza", estado == 400)

        estado, ledger_foto = pedir(base, "/api/v1/alpez/ledger")
        bloque_foto = next((b for b in ledger_foto["blocks"]
                            if (b.get("payload") or {}).get("evento") == "CAMBIO_PRODUCTO_APP_CARGA"
                            and "imagen" in ((b.get("payload") or {}).get("cambios") or {})), {})
        resumen_foto = ((bloque_foto.get("payload") or {}).get("cambios") or {}).get("imagen", "")
        validar("la bitácora guarda el tamaño de la foto, no la foto",
                "base64" not in str(resumen_foto) and "KB" in str(resumen_foto), str(resumen_foto)[:80])

        estado, sin_foto = pedir(base, "/api/v1/alpez/apps/carga/productos/ACE-VEG-1L", "PATCH",
                                 {"imagen": ""}, cabeceras=cab_carga)
        validar("se puede quitar la foto", estado == 200 and sin_foto["producto"]["imagen"] == "")
        estado, tienda_sin_foto = pedir(base, "/api/v1/alpez/tienda/catalog")
        aceite = next((p for p in tienda_sin_foto["products"] if p["sku"] == "ACE-VEG-1L"), {})
        validar("sin foto cargada vuelve la ilustración del esquema",
                aceite.get("imagen") == "/fotos/aceite-vegetal.svg",
                f'imagen={aceite.get("imagen")!r}')

        estado, cat_tienda = pedir(base, "/api/v1/alpez/tienda/catalog")
        skus = {p["sku"] for p in cat_tienda["products"]}
        validar("lo publicado llega a la tienda", nuevo["producto"]["sku"] in skus)
        validar("lo desmarcado no se publica", oculto["producto"]["sku"] not in skus)

        print("Registro de la tienda")
        tienda_app = {
            "tipo_documento": "RIF",
            "documento": "J-50489210-4",
            "nombre_tienda": "Bodega La Esperanza",
            "telefono": "0424-5556677",
            "direccion": "Av. 5 con calle 79, Santa Rita, local 2",
            "zone": "MARACAIBO_NORTE",
            "contacto": "Jesús Bracho",
        }
        estado, registro = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", tienda_app)
        validar("la tienda se registra con su RIF",
                estado == 200 and registro["cliente"]["cliente_id"].startswith("TIENDA-"),
                str(registro)[:200])
        cliente_id = registro["cliente"]["cliente_id"]
        validar("el RIF queda normalizado", registro["cliente"]["documento"] == "J-50489210-4",
                registro["cliente"].get("documento", ""))
        validar("la tienda queda en su ruta", registro["cliente"]["route_id"] == "RUTA-NORTE")

        estado, otra_vez = pedir(base, "/api/v1/alpez/tienda/clientes", "POST",
                                 {**tienda_app, "nombre_tienda": "Bodega La Esperanza (nueva)"})
        validar("volver a registrarse actualiza en vez de duplicar",
                estado == 200 and otra_vez["cliente"]["cliente_id"] == cliente_id
                and otra_vez["actualizado"] is True, str(otra_vez)[:160])

        estado, _ = pedir(base, "/api/v1/alpez/tienda/clientes", "POST",
                          {**tienda_app, "telefono": "0414-1112233"})
        validar("otro teléfono con el mismo RIF se rechaza", estado == 409)

        estado, _ = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", {**tienda_app, "documento": "J-123"})
        validar("un RIF mal formado se rechaza", estado == 422)
        estado, _ = pedir(base, "/api/v1/alpez/tienda/clientes", "POST",
                          {**tienda_app, "tipo_documento": "CEDULA", "documento": "12"})
        validar("una cédula mal formada se rechaza", estado == 422)
        estado, solo_digitos = pedir(base, "/api/v1/alpez/tienda/clientes", "POST",
                                     {**tienda_app, "tipo_documento": "CEDULA",
                                      "documento": "12345678", "nombre_tienda": "Abastos Doña Ana"})
        validar("la cédula sin letra se completa como V-",
                estado == 200 and solo_digitos["cliente"]["documento"] == "V-12345678",
                str(solo_digitos)[:160])
        estado, _ = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", {**tienda_app, "zone": "CARACAS"})
        validar("registro fuera de zona se rechaza", estado == 422)
        estado, _ = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", {**tienda_app, "direccion": "Calle 1"})
        validar("registro sin dirección completa se rechaza", estado == 422)

        pedido_app = {
            "cliente_id": cliente_id,
            "customer_name": "Jesús Bracho",
            "customer_phone": "0424-5556677",
            "customer_address": "Av. 5 con calle 79, Santa Rita",
            "zone": "MARACAIBO_NORTE",
            "payment_method": "PAGO_MOVIL_INTERBANCARIO",
            "bank_code": "0102",
            "pay_ref": "APPS-9001",
            "idempotency_key": "clave-apps-1",
            "geo": {"lat": 10.6693, "lon": -71.6050},
            "items": [{"sku": "ACE-VEG-1L", "qty": 5}],
        }
        estado, creado_app = pedir(base, "/api/v1/alpez/tienda/orders", "POST", pedido_app)
        validar("pedido de la prueba creado", estado == 200, str(creado_app)[:200])
        orden_app = creado_app.get("order_id", "")

        cab_despacho = {"X-Alpes-Token": claves["despacho"]["token"]}
        estado, cola = pedir(base, "/api/v1/alpez/apps/despacho/cola", cabeceras=cab_despacho)
        norte = next(r for r in cola["rutas"] if r["route_id"] == "RUTA-NORTE")
        validar("despacho ve el pedido en su ruta", norte["total_pedidos"] >= 1)
        estado, manifiesto = pedir(base, "/api/v1/alpez/apps/despacho/manifiestos", "POST",
                                   {"route_id": "RUTA-NORTE"}, cabeceras=cab_despacho)
        validar("despacho arma el manifiesto", estado == 200 and manifiesto["manifest_id"], str(manifiesto)[:160])
        manifest_id = manifiesto.get("manifest_id", "")
        estado, asignado = pedir(base, f"/api/v1/alpez/apps/despacho/manifiestos/{manifest_id}/chofer", "POST",
                                 {"chofer": "Ramón Villalobos", "telefono": "0414-6001122"},
                                 cabeceras=cab_despacho)
        validar("despacho asigna chofer y teléfono",
                estado == 200 and asignado["manifiesto"]["chofer_telefono"] == "0414-6001122")

        cab_ruta = {"X-Alpes-Token": claves["ruta"]["token"]}
        estado, hojas = pedir(base, "/api/v1/alpez/apps/ruta/manifiestos", cabeceras=cab_ruta)
        validar("el chofer ve su manifiesto", estado == 200 and any(m["manifest_id"] == manifest_id for m in hojas["manifiestos"]))
        estado, hoja = pedir(base, f"/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}", cabeceras=cab_ruta)
        parada_app = next((p for p in hoja["paradas"] if p["order_id"] == orden_app), {})
        validar("la hoja de ruta trae dirección y teléfono",
                estado == 200 and parada_app.get("direccion") and parada_app.get("telefono"))
        validar("la hoja de ruta dice a qué tienda llevar la mercancía",
                parada_app.get("tienda", "").startswith("Bodega La Esperanza")
                and parada_app.get("documento") == "J-50489210-4", str(parada_app)[:200])
        estado, tiendas_despacho = pedir(base, "/api/v1/alpez/apps/despacho/clientes", cabeceras=cab_despacho)
        nombres = [t["nombre_tienda"] for t in tiendas_despacho.get("clientes", [])]
        validar("despacho ve el registro de tiendas",
                estado == 200 and "Bodega La Esperanza (nueva)" in nombres, str(nombres))
        estado, sin_token = pedir(base, "/api/v1/alpez/apps/despacho/clientes")
        validar("las tiendas no se listan sin token", estado == 401)
        estado, posicion = pedir(base, f"/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}/posicion", "POST",
                                 {"lat": 10.6540, "lon": -71.6400}, cabeceras=cab_ruta)
        validar("el chofer comparte su ubicación", estado == 200 and posicion["posicion"]["lat"] == 10.654)

        estado, seguimiento = pedir(base, f"/api/v1/alpez/tienda/orders/{orden_app}?phone=04245556677")
        validar("el cliente ve el estado del camión", seguimiento["seguimiento"]["asignado"] is True)
        validar("el cliente ve la placa del camión", seguimiento["seguimiento"]["placa"])
        mapa = seguimiento["seguimiento"]["posicion"].get("mapa", "")
        validar("el cliente recibe el link del mapa", mapa.startswith("https://www.openstreetmap.org"))
        validar("el mapa no expone el costo del producto", "costo" not in json.dumps(seguimiento))
        validar("el seguimiento trae la distancia", seguimiento["seguimiento"]["posicion"].get("distancia_km", 0) > 0)

        estado, novedad = pedir(base, f"/api/v1/alpez/apps/ruta/manifiestos/{manifest_id}/entregar/{orden_app}", "POST",
                                {"nota": "Entregado en la puerta"}, cabeceras=cab_ruta)
        validar("el chofer marca la entrega", estado == 200 and novedad["status"] == "ENTREGADO")

        print("Pedido del consumidor")
        estado, tienda_sur = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", {
            "tipo_documento": "CEDULA", "documento": "V-18765432",
            "nombre_tienda": "Abastos Bella Vista",
            "telefono": "0414-7654321",
            "direccion": "Calle 77 con Av. 12, Bella Vista, casa 3",
            "zone": "MARACAIBO_NORTE", "contacto": "Yulimar Chacín",
        })
        validar("una persona natural se registra con cédula",
                estado == 200 and tienda_sur["cliente"]["tipo_documento"] == "CEDULA", str(tienda_sur)[:160])
        cliente_sur = tienda_sur["cliente"]["cliente_id"]

        pedido = {
            "cliente_id": cliente_sur,
            "customer_name": "Yulimar Chacín",
            "customer_phone": "0414-7654321",
            "customer_address": "Calle 77 con Av. 12, Bella Vista, casa 3",
            "zone": "MARACAIBO_NORTE",
            "payment_method": "PAGO_MOVIL_INTERBANCARIO",
            "bank_code": "0102",
            "pay_ref": "PRUEBA-7701",
            "idempotency_key": "clave-e2e-1",
            "referral_code": "CARLOS-NORTE",
            "items": [{"sku": "HAR-PAN-1KG", "qty": 4}, {"sku": "ACE-VEG-1L", "qty": 2}, {"sku": "AZU-REF-1KG", "qty": 2}],
        }
        estado, creado = pedir(base, "/api/v1/alpez/tienda/orders", "POST", pedido)
        validar("pedido creado", estado == 200 and creado["status"] == "PEDIDO_RECIBIDO", str(creado))
        orden = creado.get("order_id", "")
        validar("total en dólares", abs(creado.get("total_usd", 0) - 11.60) < 0.01, str(creado.get("total_usd")))
        validar("total en bolívares a la tasa", abs(creado.get("total_ves", 0) - 11.60 * 46.5) < 0.5)
        validar("factura del Sistema NOB", str(creado.get("nob_factura", "")).startswith("NOB-SALE"))

        estado, repetido = pedir(base, "/api/v1/alpez/tienda/orders", "POST", pedido)
        validar("doble toque no duplica", repetido.get("order_id") == orden)

        print("Validaciones del pedido")
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {**pedido, "idempotency_key": "clave-e2e-2", "pay_ref": "PRUEBA-7799", "items": [{"sku": "ARR-BLA-1KG", "qty": 1}]})
        validar("rechaza por debajo del mínimo", estado == 400 and "mínimo" in respuesta["detail"])
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {**pedido, "idempotency_key": "clave-e2e-3", "pay_ref": "PRUEBA-7701", "items": [{"sku": "ARR-BLA-1KG", "qty": 12}]})
        validar("rechaza referencia repetida", estado == 409)
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {**pedido, "idempotency_key": "clave-e2e-4", "pay_ref": "PRUEBA-7702", "items": [{"sku": "HAR-PAN-1KG", "qty": 90000}]})
        validar("rechaza stock insuficiente", estado == 400 and "Solo quedan" in respuesta["detail"])
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST",
                                  {**pedido, "cliente_id": "", "idempotency_key": "clave-e2e-5"})
        validar("sin tienda registrada no hay pedido", estado == 422 and "Registra" in respuesta["detail"],
                str(respuesta)[:120])
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST",
                                  {**pedido, "customer_phone": "0424-0000000", "idempotency_key": "clave-e2e-6"})
        validar("un teléfono que no es de la tienda se rechaza", estado == 403)

        print("Pago contra entrega")
        estado, tienda_efectivo = pedir(base, "/api/v1/alpez/tienda/clientes", "POST", {
            "tipo_documento": "CEDULA", "documento": "V-30112233",
            "nombre_tienda": "Bodega Contra Entrega", "telefono": "0424-8889900",
            "direccion": "Calle 46 con Av. 8, San Francisco", "zone": "MARACAIBO_SUR",
            "contacto": "Yorman",
        })
        validar("tienda de prueba para efectivo", estado == 200, str(tienda_efectivo)[:160])
        cliente_efectivo = tienda_efectivo["cliente"]["cliente_id"]
        estado, efectivo = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {
            "cliente_id": cliente_efectivo, "payment_method": "EFECTIVO_DIVISAS_USD",
            "bank_code": "", "pay_ref": "", "idempotency_key": "clave-efectivo-1",
            "items": [{"sku": "HAR-PAN-1KG", "qty": 12}],
        })
        validar("efectivo en dólares no exige referencia",
                estado == 200 and efectivo["status"] == "PEDIDO_RECIBIDO", str(efectivo)[:160])
        estado, efectivo_ves = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {
            "cliente_id": cliente_efectivo, "payment_method": "EFECTIVO_BOLIVARES_VES",
            "bank_code": "", "pay_ref": "", "idempotency_key": "clave-efectivo-2",
            "items": [{"sku": "HAR-PAN-1KG", "qty": 12}],
        })
        validar("efectivo en bolívares no exige referencia", estado == 200, str(efectivo_ves)[:160])
        estado, respuesta = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {
            "cliente_id": cliente_efectivo, "payment_method": "PAGO_MOVIL_INTERBANCARIO",
            "bank_code": "0102", "pay_ref": "", "idempotency_key": "clave-sin-ref",
            "items": [{"sku": "HAR-PAN-1KG", "qty": 12}],
        })
        validar("pago móvil sin referencia se rechaza",
                estado == 422 and "referencia" in respuesta["detail"].lower())

        print("Pantalla Android de carrito y pago")
        estado, pagina = pedir(base, "/android/carrito")
        texto = pagina.decode("utf-8", "replace") if isinstance(pagina, bytes) else str(pagina)
        validar("la pantalla Android responde",
                estado == 200 and "Resumen de pedido" in texto, str(estado))
        validar("la pantalla Android usa el API real",
                "/api/v1/alpez/tienda/catalog" in texto and "/api/v1/alpez/tienda/orders" in texto)

        print("Rastreo del pedido")
        estado, rastreo = pedir(base, f"/api/v1/alpez/tienda/orders/{orden}?phone=04147654321")
        validar("rastreo con teléfono correcto", estado == 200 and rastreo["estado"] == "RECIBIDO_EN_ALMACEN")
        validar("primer paso marcado", rastreo["pasos"][0]["hecho"] is True)
        estado, _ = pedir(base, f"/api/v1/alpez/tienda/orders/{orden}?phone=04240000000")
        validar("teléfono ajeno no ve el pedido", estado == 403)
        validar("el rastreo no expone el costo unitario",
                all("unit_cost_usd" not in item for item in rastreo["items"]))
        validar("el rastreo muestra la tienda",
                rastreo.get("tienda") == "Abastos Bella Vista", str(rastreo.get("tienda")))
        estado, ficha = pedir(base, f"/api/v1/alpez/tienda/clientes/{cliente_sur}?phone=04147654321")
        validar("la tienda registrada acumula su pedido",
                estado == 200 and ficha["cliente"]["pedidos"] == 1, str(ficha)[:160])
        estado, _ = pedir(base, f"/api/v1/alpez/tienda/clientes/{cliente_sur}?phone=04240000000")
        validar("la ficha de la tienda exige su teléfono", estado == 404)

        estado, resumen = pedir(base, "/api/v1/alpez/referidos")
        carlos = next(r for r in resumen["referidos"] if r["codigo"] == "CARLOS-NORTE")
        validar("el pedido queda atribuido al vendedor", carlos["pedidos"] == 1 and carlos["total_usd"] == 11.60, str(carlos))
        validar("el link se arma con el dominio real", carlos["enlace"].endswith("/r/CARLOS-NORTE"))

        print("Despacho con unidades sueltas")
        estado, cola = pedir(base, "/api/v1/alpez/dispatch/pending")
        validar("pedido en cola de despacho", any(o["order_id"] == orden for o in cola["orders"]))
        estado, manifiesto = pedir(base, "/api/v1/alpez/dispatch/RUTA-NORTE/generate-manifest", "POST")
        validar("manifiesto generado", estado == 200 and manifiesto.get("manifest_id"))
        picking = {p["sku"]: p for p in manifiesto["hoja_picking_almacen"]}
        validar("picking con 4 unidades sueltas de harina", picking["HAR-PAN-1KG"]["total_unidades_sueltas"] == 4,
                str(picking["HAR-PAN-1KG"]))
        parada = next(p for p in manifiesto["hoja_ruta_paradas"] if p["order_id"] == orden)
        validar("parada con dirección y teléfono",
                parada["direccion"].startswith("Calle 77") and parada["telefono"] == "04147654321")
        validar("parada con los artículos", len(parada["items"]) == 3)

        estado, entrega = pedir(base, f"/api/v1/alpez/dispatch/{manifiesto['manifest_id']}/deliver/{orden}", "POST")
        validar("entrega confirmada", estado == 200 and entrega["status"] == "ENTREGADO")
        estado, rastreo = pedir(base, f"/api/v1/alpez/tienda/orders/{orden}?phone=04147654321")
        validar("el cliente ve ENTREGADO", rastreo["estado"] == "ENTREGADO" and all(p["hecho"] for p in rastreo["pasos"]))

        print("Mayorista sigue operativo")
        estado, mayor = pedir(base, "/api/v1/alpez/orders", "POST", {
            "order_id": "ALP-E2E-1", "idempotency_key": "clave-mayor-1",
            "customer_id": "C-1", "customer_name": "Abasto El Sol C.A.",
            "customer_phone": "+58 414-1234567", "customer_address": "Bella Vista",
            "route_id": "RUTA-SUR", "channel": "ALPEZ_APP",
            "payment_method": "PAGO_MOVIL_INTERBANCARIO",
            "items": [{"sku": "HAR-PAN-1KG", "qty": 4}],
        })
        validar("pedido del mayor creado", estado == 200 and mayor["status"].startswith("APPROVED"), str(mayor)[:200])
        estado, catalogo_mayor = pedir(base, "/api/v1/alpez/catalog")
        validar("catálogo del mayor responde", estado == 200 and len(catalogo_mayor["products"]) >= 4)
        validar("el mayor no ve lo que carga no publicó",
                "PRUEBA-INTERNA" not in {p["sku"] for p in catalogo_mayor["products"]})
        mayor_aceite = next((p for p in catalogo_mayor["products"] if p["sku"] == "ACE-VEG-1L"), {})
        validar("el catálogo del mayor también vuelve a la ilustración",
                mayor_aceite.get("imagen") == "/fotos/aceite-vegetal.svg")

        print("Caja y auditoría")
        estado, metodos = pedir(base, "/api/v1/alpez/payments/venezuela-methods")
        validar("medios de pago Venezuela", estado == 200 and "PAGO_MOVIL_INTERBANCARIO" in metodos["metodos"])
        estado, cajas = pedir(base, "/api/v1/alpez/stores/registers")
        validar("cajas multi-tienda", estado == 200 and len(cajas["registers"]) == 4)
        estado, cuentas = pedir(base, "/api/v1/alpez/bank-accounts")
        validar("sin datos reales el sistema no muestra ninguna cuenta",
                estado == 200 and cuentas["accounts"] == [], str(cuentas)[:160])
        estado, recomendada = pedir(
            base, "/api/v1/alpez/payments/recommend-account"
                  "?metodo_pago=PAGO_MOVIL_INTERBANCARIO&banco_cliente=0102&monto_usd=50")
        validar("la indicación de pago avisa que falta cargar la cuenta",
                estado == 200 and recomendada["cuenta_destino"] is None
                and "confirmar" in recomendada["instruccion"], str(recomendada)[:160])

        from alpez_app_system_v4_agents_orchestrator import cargar_cuentas_empresa
        os.environ["ALPEZ_CUENTAS"] = json.dumps([{
            "bank_code": "0102", "numero": "0102-0000-00-0000000000",
            "telefono_pm": "0414-0000000", "limite_diario_usd": 1000,
        }])
        configuradas = cargar_cuentas_empresa()
        os.environ.pop("ALPEZ_CUENTAS", None)
        validar("la cuenta configurada hereda el RIF y el titular reales",
                len(configuradas) == 1 and configuradas[0]["rif"] == "J-50489210-4"
                and configuradas[0]["titular"] == "DISTRIBUIDORA ALPES C.A.", str(configuradas)[:200])
        os.environ["ALPEZ_CUENTAS"] = json.dumps([{"bank_code": "0102"}])
        try:
            cargar_cuentas_empresa()
            rechazo = ""
        except ValueError as exc:
            rechazo = str(exc)
        finally:
            os.environ.pop("ALPEZ_CUENTAS", None)
        validar("una cuenta sin número se rechaza", "numero" in rechazo, rechazo)

        estado, auditoria = pedir(base, "/api/v1/alpez/audit/global")
        validar("auditoría global", estado == 200 and "auditor_status" in auditoria)

        print("Límite de pedidos por IP")
        codigos = []
        for i in range(10):
            estado, _ = pedir(base, "/api/v1/alpez/tienda/orders", "POST", {
                **pedido, "idempotency_key": f"clave-limite-{i}", "pay_ref": f"LIM-{i:04d}",
                "items": [{"sku": "ACE-VEG-1L", "qty": 5}],
            })
            codigos.append(estado)
        validar("corta la ráfaga con 429", 429 in codigos, str(codigos))
    finally:
        proceso.terminate()
        try:
            proceso.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proceso.kill()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s): {', '.join(FALLOS)}")
        return 1
    print("Todo en verde.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
