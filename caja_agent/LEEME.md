# Alpez Caja · agente para las PC de las cajas

Programa que corre en la computadora de cada caja registradora y la conecta con la
app principal de Distribuidora Alpez. Cobra, guarda cada venta en la propia PC y las
sube a la app principal cuando hay internet. Si se cae la red, la caja sigue vendiendo:
las ventas quedan en cola y se envían solas al volver la señal.

Con esto, gerencia ve en el panel quién cobró, a qué precio, en qué caja, con qué
número de factura fiscal y qué hizo el cajero fuera de la venta (gaveta, anulaciones,
descuentos).

## Qué se descarga

Desde la sección **Releases** del repositorio:

- `AlpezCaja.exe` — programa suelto para Windows, no necesita instalar nada.
- `AlpezCaja-portable.zip` — el mismo programa con su configuración de ejemplo,
  el registro de marcas fiscales, el puente de ejemplo y este instructivo.

Si todavía no hay release publicado, el propio panel sirve el paquete: botón
**Descargar el paquete (ZIP) desde esta app** (también en
`/api/v1/alpez/cajas/agente/paquete.zip`). El ZIP trae el programa, el instructivo,
la configuración de ejemplo y el registro de marcas.

También corre sin compilar, con Python 3.10 o superior:

```bash
cd caja_agent
python alpez_caja_agente.py --config alpez_caja.config.json
```

## Puesta en marcha en una tienda (10 minutos)

1. En el panel de gerencia, pestaña **Auditoría y Seguridad**, sección *Cajas registradoras*,
   escribe el código de la caja (por ejemplo `TIENDA-NORTE-CAJA-01`), el nombre, la tienda,
   el cajero y la **clave de gerencia**. Al registrar, el panel muestra **dos datos que no
   se vuelven a mostrar**: `token` y `secreto_precios`.
2. En la PC de la caja, copia `AlpezCaja.exe` a una carpeta fija (por ejemplo `C:\AlpezCaja`).
3. Copia `alpez_caja_config.ejemplo.json` como `alpez_caja.config.json`, en la misma carpeta,
   y completa:
   - `servidor`: la dirección de la app principal (sin barra final).
   - `caja_id`: el código de la caja, igual al del panel.
   - `token` y `secreto_precios`: los que entregó el panel.
   - `tienda`, `cajero`, `puerto_local` (8090 por defecto).
   - `impresora`: ver más abajo.
4. Doble clic en `AlpezCaja.exe` (o en `arrancar_caja.bat` si corre con Python).
5. Abre `http://127.0.0.1:8090` en el navegador de esa PC: ahí está la pantalla de la caja,
   con el estado, la venta rápida, las últimas ventas y los precios vigentes.
6. En el panel de gerencia, la caja aparece **EN LÍNEA** en menos de un minuto.

Para que arranque sola con Windows: crear un acceso directo a `AlpezCaja.exe` en
`shell:startup` (Win+R → `shell:startup`).

Desde un pendrive también funciona: se copia la carpeta completa al pendrive y se ejecuta
desde ahí. Conviene dejar igual una copia en el disco de la PC, porque un pendrive se
desconecta, se pierde o se rompe en plena venta.

## Cómo le llegan las ventas

En la configuración, `impresora.modo` elige la fuente:

### `archivo` (funciona con cualquier marca)

El agente lee un archivo de texto que ya escribe el programa de caja de la tienda o la
propia máquina fiscal. Una línea por renglón vendido, separador `;`:

```
fecha;factura;control;sku;cantidad;precio_usd;metodo;banco;referencia
2026-11-29T09:15:00;00000101;00-000101;ACE-VEG-1L;1;2.36;PAGO_MOVIL;0102;900001
2026-11-29T09:15:00;00000101;00-000101;HAR-PAN-1KG;2;1.11;PAGO_MOVIL;0102;900001
```

Las líneas con la misma `factura` se agrupan en una sola venta. El agente recuerda en qué
byte quedó, así que el archivo puede crecer todo el día sin que se repita nada.

### `puente` (una marca concreta)

Se copia `puente_ejemplo.py` como `puente_<marca>.py`, se escribe la función
`leer_ventas(desde)` con el manual de integración del fabricante y se apunta
`impresora.puente` a ese archivo. El agente no cambia: el puente es la única pieza
propia de cada marca. Ese es el camino para hablar con la impresora fiscal por su DLL,
su puerto serial o su servicio local.

### `simulado` (demostración y entrenamiento)

Genera ventas de mentira cada `cada_seg` segundos con los precios reales. Sirve para
mostrarle el sistema al equipo y para capacitar cajeros sin plata de por medio.

## Marcas fiscales

`alpez_marcas_fiscales.json` trae las familias que se ven en el comercio venezolano
(HKA, Bematech, Daruma, Sweda, Epson y NCR en versión fiscal, y el caso genérico sin
módulo fiscal). Es un archivo de texto: se agrega o corrige una marca sin tocar el
programa.

Ojo con dos cosas:

- La autorización la da el **SENIAT por providencia administrativa** y cambia con el
  tiempo. Antes de montar una caja, confirma que la providencia de esa máquina está
  vigente y que la etiqueta del equipo coincide con la factura que emite.
- Este agente **no sustituye la máquina fiscal**. La factura la sigue emitiendo el
  equipo autorizado, con su número y su número de control; el agente los guarda junto
  a la venta para que los libros cuadren. Si un comercio no tiene máquina fiscal, el
  programa sirve igual para control interno, pero no para emitir la factura.

## Qué manda al servidor

- **Latido** cada 30 segundos: versión, equipo y cuántas ventas tiene en cola. Si deja
  de llegar, el panel marca la caja como *SIN AVISO*.
- **Ventas** en lote, idempotentes por número de factura: reenviar no duplica.
- **Eventos** del mostrador: `GAVETA_SIN_VENTA`, `ANULACION`, `DESCUENTO`,
  `CAMBIO_PRECIO_LOCAL`, `ERROR_IMPRESORA`, `SIN_INTERNET`.
- Nada más. El PIN del cajero y la clave de gerencia no viajan a la caja.

## Qué revisa el servidor cuando llegan las ventas

- **Precio fuera de lista**: si el precio cobrado difiere del de la lista más de 0,5%,
  queda una alerta con el descuadre en dólares.
- **Factura fiscal repetida**: dos ventas con el mismo número de factura es la señal
  más clara de factura reciclada.
- **Venta diferida**: si llega más de 15 minutos después de cobrada, se registra igual
  y se avisa.
- **Precios firmados**: la lista de precios llega firmada con HMAC-SHA256 usando el
  secreto de esa caja. Si la firma no cuadra, el agente **no aplica** la lista y avisa.

## Si algo no anda

| Síntoma | Qué revisar |
|---|---|
| El panel dice SIN AVISO | La PC está apagada, sin internet, o el programa no está corriendo. |
| "El servidor rechazó el token" | Pidieron token nuevo en el panel; copiar el nuevo en la configuración. |
| No aparecen ventas | Revisar `impresora.archivo` (ruta completa si hace falta) y que el archivo tenga el formato de arriba. |
| "La lista de precios llegó alterada" | Alguien en el camino modificó la respuesta: revisar proxy, antivirus o DNS de esa red. |
| La caja vende pero no sube | Es normal sin internet: ver "venta(s) en cola" en la pantalla local; sube sola. |

Los datos de la caja viven en `datos/alpez_caja.db` (SQLite). Para respaldar, copiar esa
carpeta. Para empezar de cero, cerrar el programa y borrar la carpeta `datos`.

## Construir el ejecutable uno mismo

```bat
cd caja_agent
construir_exe.bat
```

Sale `dist\AlpezCaja.exe`. En el repositorio, el mismo build corre en GitHub Actions
(`.github/workflows/agente-caja.yml`) al empujar un tag `caja-v*`, y deja el archivo en
Releases.
