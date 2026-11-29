"""Pruebas del agente de caja contra la app principal real.

Levanta el gateway en un puerto libre con base temporal, da de alta una caja como lo
haría gerencia, y hace pasar al agente por los cuatro casos que importan en una tienda:
con internet, sin internet, con un precio cambiado en la caja y con un token vencido.

    python caja_agent/test_caja_agente.py
"""

from __future__ import annotations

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

RAIZ = Path(__file__).resolve().parent.parent
AGENTE = Path(__file__).resolve().parent
CLAVE = "clave-prueba-caja-2026"
SECRETO = "secreto-prueba-caja"
FALLOS: list[str] = []


def validar(nombre: str, condicion: bool, detalle: str = "") -> None:
    if condicion:
        print(f"  OK   {nombre}")
    else:
        print(f"  FALLA {nombre} {detalle}")
        FALLOS.append(nombre)


def puerto_libre() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pedir(base, ruta, metodo="GET", cuerpo=None, cabeceras=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    peticion = urllib.request.Request(base + ruta, data=datos, method=metodo)
    if datos:
        peticion.add_header("Content-Type", "application/json")
    for clave, valor in (cabeceras or {}).items():
        peticion.add_header(clave, valor)
    try:
        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            return respuesta.status, json.loads(respuesta.read().decode() or "{}")
    except urllib.error.HTTPError as error:
        crudo = error.read().decode()
        try:
            return error.code, json.loads(crudo or "{}")
        except ValueError:
            return error.code, {"detail": crudo[:200]}


def arrancar_gateway(puerto: int, datos: Path) -> subprocess.Popen:
    entorno = dict(os.environ)
    entorno["ALPEZ_DATABASE_URL"] = f"sqlite:///{datos}/estado.db"
    entorno["ALPEZ_CLAVE_GERENCIA"] = CLAVE
    entorno["ALPEZ_APPS_SECRETO"] = SECRETO
    proceso = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "alpez_app_system_v4_connector_api_gateway:app",
         "--host", "127.0.0.1", "--port", str(puerto)],
        cwd=str(RAIZ), env=entorno,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/v1/alpez/config", timeout=1):
                return proceso
        except Exception:
            time.sleep(0.25)
    proceso.kill()
    raise SystemExit("El gateway no arrancó a tiempo.")


def correr_agente(config: Path, esperar_exito: bool = True) -> dict:
    proceso = subprocess.run(
        [sys.executable, str(AGENTE / "alpez_caja_agente.py"), "--config", str(config), "--una-vez"],
        cwd=str(AGENTE), capture_output=True, text=True, timeout=120,
    )
    try:
        resumen = json.loads(proceso.stdout[proceso.stdout.index("{"):])
    except (ValueError, json.JSONDecodeError):
        resumen = {"salida": proceso.stdout[-400:], "error": proceso.stderr[-400:]}
    if esperar_exito and proceso.returncode != 0:
        print(resumen)
    return resumen


def main() -> int:
    puerto = puerto_libre()
    base = f"http://127.0.0.1:{puerto}"
    carpeta = Path(tempfile.mkdtemp(prefix="alpez_caja_"))
    gateway = arrancar_gateway(puerto, carpeta)
    try:
        print("[Alta de la caja]")
        estado, alta = pedir(base, "/api/v1/alpez/cajas", "POST",
                             {"register_id": "TIENDA-NORTE-CAJA-01", "nombre": "Caja 1",
                              "tienda": "Sucursal Bella Vista", "cajero": "María López"},
                             {"X-Alpez-Clave": CLAVE})
        validar("gerencia da de alta la caja", estado == 200 and "token" in alta, str(alta)[:160])
        token = alta.get("token", "")
        secreto = alta.get("secreto_precios", "")
        validar("el alta entrega el secreto para firmar precios", bool(secreto))
        validar("el token no se guarda en claro en el listado",
                "token" not in json.dumps(pedir(base, "/api/v1/alpez/cajas")[1]).lower())
        estado, _ = pedir(base, "/api/v1/alpez/cajas", "POST",
                          {"register_id": "X-CAJA-02", "nombre": "Otra", "tienda": "T"},
                          {"X-Alpez-Clave": "incorrecta"})
        validar("sin la clave de gerencia no se registra una caja", estado == 401)

        config = {
            "servidor": base, "caja_id": "TIENDA-NORTE-CAJA-01", "token": token,
            "secreto_precios": secreto, "tienda": "Sucursal Bella Vista",
            "puerto_local": puerto_libre(), "directorio_datos": "datos",
            "impresora": {"modo": "archivo", "archivo": "ventas_caja.csv"},
        }
        ruta_config = carpeta / "alpez_caja.config.json"
        ruta_config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        ventas_csv = carpeta / "ventas_caja.csv"

        print("\n[La caja vende y la app principal lo recibe]")
        ventas_csv.write_text(
            "fecha;factura;control;sku;cantidad;precio_usd;metodo;banco;referencia\n"
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')};00000101;00-000101;ACE-VEG-1L;1;2.36;PAGO_MOVIL;0102;900001\n"
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')};00000101;00-000101;HAR-PAN-1KG;2;2.05;PAGO_MOVIL;0102;900001\n",
            encoding="utf-8")
        resumen = correr_agente(ruta_config)
        validar("el agente queda en línea", bool(resumen.get("online")), str(resumen)[:200])
        validar("el agente cachea los precios firmados por gerencia", len(resumen.get("precios") or []) > 0)
        estado, listado = pedir(base, "/api/v1/alpez/cajas")
        caja = (listado.get("cajas") or [{}])[0]
        validar("la venta de dos renglones llega como una sola factura", caja.get("ventas") == 1, str(caja)[:200])
        validar("la caja queda marcada como conectada", caja.get("conectada") is True)

        print("\n[Idempotencia: reenviar no duplica]")
        correr_agente(ruta_config)
        estado, listado = pedir(base, "/api/v1/alpez/cajas")
        validar("reenviar el mismo lote no duplica la venta",
                (listado.get("cajas") or [{}])[0].get("ventas") == 1)

        print("\n[Sin internet: la caja sigue cobrando]")
        gateway.terminate()
        gateway.wait(timeout=20)
        ventas_csv.write_text(ventas_csv.read_text(encoding="utf-8") +
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')};00000102;00-000102;ACE-VEG-1L;1;2.36;EFECTIVO;;\n",
            encoding="utf-8")
        resumen = correr_agente(ruta_config, esperar_exito=False)
        validar("sin servidor la venta queda en cola", resumen.get("pendientes") == 1, str(resumen)[:200])
        gateway = arrancar_gateway(puerto, carpeta)
        resumen = correr_agente(ruta_config)
        validar("al volver la señal la cola se vacía", resumen.get("pendientes") == 0)
        estado, listado = pedir(base, "/api/v1/alpez/cajas")
        validar("el servidor recibe la venta que se cobró sin internet",
                (listado.get("cajas") or [{}])[0].get("ventas") == 2)

        print("\n[Precios: la caja no puede inventar un precio]")
        ventas_csv.write_text(ventas_csv.read_text(encoding="utf-8") +
            f"{time.strftime('%Y-%m-%dT%H:%M:%S')};00000103;00-000103;ACE-VEG-1L;1;0.50;EFECTIVO;;\n",
            encoding="utf-8")
        correr_agente(ruta_config)
        estado, auditoria = pedir(base, "/api/v1/alpez/cajas/auditoria")
        tipos = [a.get("tipo") for a in auditoria.get("alertas", [])]
        validar("un precio por debajo de la lista dispara alerta", "PRECIO_FUERA_DE_LISTA" in tipos, str(tipos))

        print("\n[Token vencido o perdido]")
        config_malo = dict(config, token="token-que-no-existe")
        ruta_mala = carpeta / "config_malo.json"
        ruta_mala.write_text(json.dumps(config_malo), encoding="utf-8")
        resumen = correr_agente(ruta_mala, esperar_exito=False)
        validar("con un token ajeno el agente no sube nada y lo dice",
                resumen.get("token_rechazado") is True or resumen.get("online") is False, str(resumen)[:200])

        print("\n[Firma de precios]")
        sys.path.insert(0, str(AGENTE))
        from alpez_caja_agente import Servidor  # noqa: E402
        firmador = Servidor({"servidor": base, "token": token, "secreto_precios": secreto})
        paquete = {"precios": [{"sku": "ACE-VEG-1L", "precio_unidad": 2.36}], "firma": "0" * 64}
        validar("una lista sin la firma correcta se rechaza", firmador.verificar_firma(paquete) is False)
        import hashlib
        import hmac
        cuerpo = json.dumps(paquete["precios"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        paquete["firma"] = hmac.new(secreto.encode(), cuerpo.encode(), hashlib.sha256).hexdigest()
        validar("la lista firmada por gerencia se acepta", firmador.verificar_firma(paquete) is True)

        print("\n[Descarga del agente]")
        with urllib.request.urlopen(f"{base}/api/v1/alpez/cajas/agente/paquete.zip", timeout=30) as respuesta:
            crudo = respuesta.read()
        import io
        import zipfile
        nombres = zipfile.ZipFile(io.BytesIO(crudo)).namelist()
        validar("la app entrega el paquete del agente en ZIP",
                "AlpezCaja/alpez_caja_agente.py" in nombres and "AlpezCaja/LEEME.md" in nombres,
                str(nombres)[:160])

        print("\n[Bitácora]")
        estado, seguridad = pedir(base, "/api/v1/alpez/seguridad")
        validar("la bitácora sigue intacta después de las ventas",
                estado == 200 and seguridad["integridad"]["intact"])
        eventos = [b["payload"].get("evento") for b in pedir(base, "/api/v1/alpez/ledger")[1]["blocks"]]
        validar("cada venta de caja queda firmada en la bitácora", "VENTA_CAJA" in eventos, str(eventos[-5:]))
    finally:
        gateway.terminate()
        try:
            gateway.wait(timeout=20)
        except subprocess.TimeoutExpired:
            gateway.kill()

    print()
    if FALLOS:
        print(f"{len(FALLOS)} fallo(s): {', '.join(FALLOS)}")
        return 1
    print("Todo en verde.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
