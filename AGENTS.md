# AGENTS.md — Alpes App v4 (Sistema NOB)

## Run

```bash
pip install -r requirements.txt
python -m uvicorn alpez_app_system_v4_connector_api_gateway:app --host 0.0.0.0 --port 12000
```

UI and API are served by the same process: `http://localhost:12000/`.
Interactive API docs: `http://localhost:12000/docs`.

En este entorno basta `./arrancar_alpez.sh` (exporta el secreto de los links, la clave de
gerencia y el SQLite de estado). Si el contenedor se recrea, el proxy público devuelve
`502` y los links dejan de abrir: el script detecta que faltan `fastapi`/`uvicorn` y los
instala antes de arrancar. Comprobación rápida:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://work-1-hfkcjzvnouanpmuv.prod-runtime.all-hands.dev/presentacion
```

## Layout

Files are flat and module names carry the `alpez_app_system_v4_` prefix, so the
gateway imports the orchestrator by its full filename:

- `alpez_app_system_v4_agents_orchestrator.py` — domain agents, NOB adapter, SHA-256 ledger.
- `alpez_app_system_v4_connector_api_gateway.py` — FastAPI app, REST endpoints, serves the UI at `/`.
- `alpez_app_system_v4_frontend_index.html` — single-page UI; all data comes from the API, no mock arrays.
- `alpez_app_system_v4_schema.sql` — PostgreSQL DDL. Not wired to the app: state lives in memory or in the `alpez_state` snapshot row.
- `alpez_tienda_consumidor.html` — tienda del público en `/tienda`.
- `alpez_app_carga.html`, `alpez_app_despacho.html`, `alpez_app_ruta.html` — apps por rol en `/carga`, `/despacho`, `/ruta`; piden cédula + PIN y muestran quién está trabajando.
- `alpez_trabajadores.ejemplo.json` — formato del archivo de personal para `ALPEZ_TRABAJADORES_ARCHIVO`.
- `alpez_state_store.py` — snapshot persistence (Postgres/SQLite) used to survive restarts and serverless cold starts.
- `api/index.py` + `vercel.json` — Vercel entrypoint: the same FastAPI app as a serverless function.

## Persistence

Without `DATABASE_URL` or `ALPEZ_DATABASE_URL` the state lives only in memory: fine
for local development and for a single-process demo. In serverless every request may
land on a fresh instance, so the state is stored as one JSON row (`alpez_state`) and
reloaded at the start of each request.

- Postgres (Neon, Supabase): `postgres://...` DSN, needs `psycopg`.
- SQLite: `sqlite:///path/file.db`, handy for testing the restart path locally.
  `arrancar_alpez.sh` lo pone por defecto en `alpez_estado.db` (ignorado por git) cuando no hay DSN:
  sin persistencia se pierde el personal y la auditoría de precios en cada reinicio.

Access is serialized with `pg_advisory_xact_lock` (Postgres) or `BEGIN IMMEDIATE`
(SQLite), so two concurrent requests cannot overwrite each other's writes.

## Production

- URL: https://alpez-app-v4.onrender.com — Render web service `alpez-app-v4`
  (`srv-dc5knd17lnhs73cbg2bg`), free plan, region oregon, repo `travelelidep/Alpes`, branch `main`.
- Database: Render Postgres `alpez-db` (`dpg-dc5knt97lnhs73cbi5og-a`), injected as `DATABASE_URL`.
- Free plan sleeps after ~15 min idle; the first request then takes 30-50 s. That is not a bug.
- The free Postgres expires 30 days after creation; upgrade it or point `DATABASE_URL` at another
  Postgres before then.
- `vercel.json` + `api/index.py` are kept as an alternative serverless target; nothing deploys with them today.

## PWA y avisos al despacho

- `manifest.json`, `sw.js`, `icon-192.png`, `icon-512.png` los sirve el gateway; la app se instala
  desde el navegador del teléfono en modo standalone.
- El service worker nunca cachea `/api/*`: un precio o stock viejo en caja es peor que un error.
- `ALPEZ_WHATSAPP_DESPACHO` (solo dígitos, con código de país) habilita el botón de WhatsApp en el
  resumen del pedido. Sin esa variable el panel muestra la instrucción en vez del botón.

## Tienda del consumidor (cara al público)

- Dos caras sobre el mismo motor y el mismo repositorio:
  - `/` — **Alpes Distribuidora**: back office del mayor (cajas, auditoría, rutas, despacho).
  - `/tienda` — **Alpes Market**: tienda en línea del consumidor final.
- `AgenteTiendaConsumidor` vende por **unidades**, no por bulto: deriva el precio unitario del costo
  del bulto con `MARGEN_DETAL = 1.35`. El catálogo público **nunca** expone `costo_usd_bulto`.
- El pedido web entra a la misma cola de despacho con `channel = "TIENDA_EN_LINEA"` y `route_id`
  según la zona. El manifiesto lo trata como caso normal: el picking muestra "unidades sueltas".
- Endpoints públicos: `GET /api/v1/alpez/tienda/catalog`, `POST /api/v1/alpez/tienda/orders`,
  `GET /api/v1/alpez/tienda/orders/{id}?phone=`. El rastreo exige el teléfono del pedido.
- Defensas del pedido público: mínimo `MIN_ORDER_USD` (10), referencia de pago obligatoria salvo
  efectivo contra entrega, referencia repetida → 409, `idempotency_key` evita el doble toque,
  y `MAX_PEDIDOS_POR_IP = 8` en `VENTANA_LIMITE_SEG = 600` → 429. El límite vive en memoria del
  proceso: con varios workers cada uno cuenta por separado.
- Cerrar el ciclo: `POST /api/v1/alpez/dispatch/{manifest_id}/deliver/{order_id}` marca la parada
  como ENTREGADO y el cliente lo ve en `/tienda` (pestaña "Mi pedido").
- `manifest-tienda.json` es el manifiesto PWA de la tienda (`start_url: /tienda`); `manifest.json`
  sigue siendo el del back office.
- El inventario guardado se normaliza contra `INVENTARIO_ESQUEMA` al cargar el estado, así una base
  vieja sin `unidades_bulto` no rompe el catálogo.

## Pantalla Android de carrito y pago (`/android/carrito`)

- `carrito_y_pago_android.html` es la vista de teléfono del mismo carrito: se sirve en
  `/android/carrito` y comparte con `/tienda` las claves de `localStorage` —`alpez_carrito`
  (`{sku: qty}`), `alpez_tienda` (la tienda registrada) y `alpez_clave_pedido` (idempotencia que
  sobrevive a la recarga)—. Lo que se arma en la tienda se paga aquí sin volver a cargarlo.
- No inventa datos: catálogo, tasa, mínimo, zonas, bancos y métodos salen de
  `/api/v1/alpez/tienda/catalog`; la cuenta destino de
  `/api/v1/alpez/payments/recommend-account`. Si no hay cuentas cargadas, la pantalla dice
  "cuenta por confirmar" en vez de mostrar un número falso.
- El pedido va a `POST /api/v1/alpez/tienda/orders` con `cliente_id` de la tienda registrada,
  `idempotency_key` y `pay_ref`; los errores del backend (mínimo, stock, referencia repetida 409,
  sin tienda 422, ráfaga 429) se muestran tal cual.
- Después de confirmar, la misma pantalla rastrea con
  `GET /api/v1/alpez/tienda/orders/{id}?phone=` y muestra los pasos y el camión asignado.
- Prueba de extremo a extremo: `python test_alpez_v4.py` (arranca uvicorn en un puerto libre con
  base temporal; no necesita dependencias extra).

## Registro de tiendas (quién compra y a dónde se entrega)

- Antes de comprar, el cliente registra su tienda: `POST /api/v1/alpez/tienda/clientes` con
  `tipo_documento` (`RIF` para empresa, `CEDULA` para persona), `documento`, `nombre_tienda`,
  `telefono`, `direccion`, `zone` y `contacto` (quién recibe).
- `_normalizar_documento()` acepta `J-12345678-9` (letras J/V/E/G/P/C + 8 dígitos + verificador) y
  cédula `V-12345678` o `E-12345678`; solo dígitos se completa como `V-`. El documento canónico es
  la clave del registro: registrarse otra vez con el mismo documento **actualiza** la ficha
  (`actualizado: true`) en vez de duplicarla. Mismo documento con otro teléfono → 409, para que
  nadie se apropie de una tienda ajena.
- `POST /api/v1/alpez/tienda/orders` exige `cliente_id`. Nombre, teléfono, dirección y zona salen de
  la ficha, no del formulario: lo que el despacho imprime es lo que la tienda registró. Si el
  `customer_phone` del pedido no coincide con el de la ficha → 403.
- La parada del manifiesto lleva `tienda`, `documento`, `cliente` (quien recibe), `telefono` y
  `direccion`. `GET /api/v1/alpez/apps/despacho/clientes` (token de despacho) lista las tiendas
  registradas con su pedido acumulado; sin token → 401. No hay listado público: son datos de clientes.
- `GET /api/v1/alpez/tienda/clientes/{id}?phone=` devuelve la ficha solo con el teléfono registrado,
  igual que el rastreo del pedido.
- En `/tienda` el formulario de pago es el registro: guarda la ficha en `localStorage`
  (`alpez_tienda`) y la precarga en la próxima compra. El límite `MAX_REGISTROS_POR_IP = 12` por
  `VENTANA_LIMITE_SEG` frena el alta masiva.
- `CLIENTES_TIENDA` se guarda en el snapshot (`clientes_tienda`), así el registro sobrevive al
  reinicio igual que cajas y manifiestos.

## Fotos de producto (carga → tienda)

- El campo `imagen` vive en el mismo dict del producto (`nob.inventario_nob[sku]["imagen"]`), así que
  se persiste con el snapshot como cualquier otro campo; los productos viejos se normalizan a `""`.
- La app `/carga` es la única que sube fotos: comprime en el navegador (`canvas`, lado máximo 1000 px,
  JPEG hasta 280 KB) y manda la foto como `data:image/(png|jpeg|webp);base64,...` en el `PATCH`
  `/api/v1/alpez/apps/carga/productos/{sku}`. Al crear producto va en el `POST` con el resto del alta.
- `_validar_imagen()` en el gateway gatea qué entra: solo PNG/JPG/WebP en data URL, o un link
  `http(s)://`; tope `IMAGEN_MAX_CARACTERES = 400_000`. Cualquier otro esquema (`data:text/html`,
  `javascript:`) → 400. Sin esa validación la foto sería un vector de XSS almacenado.
- La bitácora y el `sync_to_nob` no copian el base64: `_cambios_para_bitacora()` guarda
  `"foto N KB"` / `"sin foto"`. Si se necesita el binario, está en el inventario, no en la cadena.
- Los tres catálogos devuelven `imagen`: `generar_catalogo_alpez` (mayor, `GET /api/v1/alpez/catalog`),
  `generar_catalogo` (consumidor, `GET /api/v1/alpez/tienda/catalog`) y `_fila_carga` (app de carga).
- Sin foto cargada, el producto cae en la ilustración por defecto del esquema (`INVENTARIO_ESQUEMA[sku]["imagen"]`,
  p. ej. `/fotos/harina-pan.svg`) y, si tampoco existe, en la ficha de color con la sigla del SKU
  (`FICHAS` en `alpez_tienda_consumidor.html`). La normalización del snapshot rellena el vacío con el
  valor del esquema, así que los catálogos viejos ganan foto sin migración.
- Las ilustraciones de `fotos/*.svg` son vectoriales y propias (600×420, pack-shot centrado): no se
  bajaron imágenes de terceros, así que no hay licencia ni marca de agua que reclamar. Se sirven en
  `GET /fotos/{archivo}` con nombre validado por regex (`[a-z0-9-]+\.svg`), lo que descarta rutas
  relativas. Para foto real de bulto, se sube desde `/carga` y reemplaza la ilustración.
- Todo `imagen` se imprime escapado (`escapar()`) en la carga, la tienda y el panel; el backend
  filtra igual, pero un link https viene de afuera.

## Despliegue en Render (cuenta nueva)

- Servicio `alpes-app-v4` (`srv-dc61klcipgvc73bgjcdg`), región Ohio, URL pública
  `https://alpes-app-v4.onrender.com`. Se creó por API con la clave `rnd_…` del workspace
  "Eliecer's workspace" (`tea-dc61606i0phs73ff666g`).
- Quedó en plan **free** porque la cuenta no tiene tarjeta: cualquier plan pago devuelve
  `402 Payment information is required`. Con tarjeta puesta se sube a `standard` y se agrega
  el disco persistente (hoy `ALPEZ_DATABASE_URL` apunta a `/tmp`, que se borra en cada reinicio).
- Build: `pip install -r requirements.txt`; arranque: `uvicorn alpez_app_system_v4_connector_api_gateway:app
  --host 0.0.0.0 --port $PORT`; health check `/api/v1/alpez/config`. `autoDeploy` está en `yes`,
  así que un push a `main` del repo conectado republica solo.
- Render clona el repo público `github.com/travelelidep/Alpes` (rama `main`), que ya tiene la versión
  con el emblema, las fotos y el nombre Alpes. El repo viejo `travelelidep/Alpez` quedó abandonado
  en `8c32afc` y su token de sesión es de sólo lectura: los push van al repo nuevo con un PAT.
- Primer despliegue verificado en vivo: `/`, `/tienda`, `/carga`, `/emblema.svg`, `/fotos/harina-pan.svg`
  y `/api/v1/alpez/config` responden 200 y el encabezado dice ALPES DISTRIBUIDORA.
- Secretos del despliegue en `.render_secretos.txt` (ignorado por git): `ALPEZ_APPS_SECRETO` y
  `ALPEZ_CLAVE_GERENCIA`. Las demás variables: `ALPEZ_RIF`, `ALPEZ_TITULAR`, `ALPEZ_PUBLIC_URL`.

## Emblema de la marca

- El emblema es una montaña (los Alpes) dibujada en SVG: `emblema.svg` (versión con fondo redondeado)
  servida en `GET /emblema.svg`, y los iconos `icon-192.png` / `icon-512.png` generados del mismo
  dibujo escalado al 84 % para quedar dentro del área segura de los iconos `maskable` de Android.
- En el panel y en las cuatro apps el emblema va inline en el `<header>`: no es una petición extra y
  se ve igual sin conexión. En las apps móviles el `div.logo` blanco lleva sólo el pico en el color
  de la marca; en el panel es el emblema completo en una placa oscura.
- Al tocar el dibujo hay que regenerar los PNG (`chromium --headless --screenshot` del SVG cuadrado) o
  el icono instalado en el teléfono se queda con la versión anterior.

## Cuentas bancarias y tasa (datos reales por configuración)

- El código **no** contiene números de cuenta, teléfonos de Pago Móvil ni correos de Zelle. Solo es
  real el RIF `J-50489210-4` y el titular, y ambos se pueden mover con `ALPEZ_RIF` / `ALPEZ_TITULAR`.
- `cargar_cuentas_empresa()` (orquestador) lee `ALPEZ_CUENTAS` (JSON en una línea) o, si la variable
  está vacía, el archivo `alpez_cuentas.json` de la raíz (ignorado por git). Formato en
  `alpez_cuentas.ejemplo.json`: `bank_code` y `numero` son obligatorios; `bank_name`, `tipo`, `rif`,
  `titular`, `telefono_pm`, `limite_diario_usd`, `acumulado_hoy_usd` y `activa` se completan solos.
- Sin configuración la lista queda vacía: `/api/v1/alpez/bank-accounts` devuelve `[]`, el panel pinta
  "CUENTAS POR CONFIRMAR" y `recommend-account` responde "coordina el pago con despacho" con
  `cuenta_destino: null`. Nunca se inventa una cuenta para llenar la pantalla.
- Si el JSON trae una cuenta sin `numero` o sin `bank_code`, el arranque falla con `ValueError`: mejor
  romper que acreditar a ciegas.
- `acumulado_hoy_usd` es el saldo de trabajo del día; se reinicia cuando el área administrativa lo
  quiera, no lo calcula el sistema.
- La tasa entra por `ALPEZ_TASA_BCV`; sin esa variable queda 46,50 como respaldo de demostración. No
  hay consulta al BCV todavía: si la tasa cambia, hay que actualizar la variable y reiniciar.

## Links de marketing y referidos

- `AgenteReferidos` guarda los códigos a mano: `ALPES` (casa matriz), `CARLOS-NORTE` (RUTA-NORTE)
  y `LUISANA-SUR` (RUTA-SUR). No hay alta desde la interfaz: se agregan en `__init__`.
- El enlace que se comparte es `/r/<codigo>`, que responde 307 a `/tienda?ref=<codigo>`. Un código
  inválido también termina en la tienda: el link compartido nunca abre el panel interno.
- La tienda guarda el código en `localStorage.alpez_ref` hasta que el cliente borre los datos del
  sitio, preselecciona la zona del vendedor y manda `referral_code` en el pedido.
- El pedido guarda `referral_code` y `referral_nombre`; `/api/v1/alpez/referidos` suma pedidos y
  monto por código. Es lo que pinta el panel "Links para compartir con clientes".
- `_url_publica()` arma los enlaces con `X-Forwarded-Proto`/`X-Forwarded-Host` y fuerza https fuera
  de localhost; `ALPEZ_PUBLIC_URL` fija el dominio cuando hay un proxy que no manda esos headers.
- Higiene de buscadores: `robots.txt` deja `/tienda` abierto y cierra el resto; el panel lleva
  `noindex`. El objetivo es que quien busque "Alpes" en Google llegue a la tienda, no a las cajas.

## Apps por rol (el panel reparte accesos)

- El panel principal (`/`) tiene la pestaña "Apps del equipo": lista las apps y da los links
  para copiar o mandar por WhatsApp. La fuente es `GET /api/v1/alpez/apps`.
- Cuatro apps: `carga` (almacén carga productos, costos y stock), `despacho` (arma manifiestos
  y asigna chofer/placa), `ruta` (el chofer ve su hoja de ruta, marca entregas y comparte su
  ubicación) y `tienda` (el público compra, sin token).
- `AgenteApps.firmar(rol, secreto)` firma `<rol>.<expiración>.<hmac>`; el link es
  `/<app>?t=<token>`. `_exigir_app()` acepta el token por `X-Alpes-Token` o por `?t=` y responde
  401 si falta, está vencido o es de otro rol. El secreto sale de `ALPEZ_APPS_SECRETO`; si no
  está, se genera y se guarda en el snapshot. En producción conviene fijar la variable: sin ella,
  cada reinicio invalida los links ya repartidos (duran 180 días).
- `arrancar_alpez.sh` es la forma normal de levantar el servicio: exporta `ALPEZ_APPS_SECRETO`
  desde `alpez_secreto_local.txt` (permiso 600, ignorado por git), así reiniciar no cambia los
  links. Ese archivo es un secreto: no se copia fuera del servidor ni se sube al repositorio.
- `AgenteApps.firmar()` usa una fecha fija de vencimiento (`ALPEZ_LINKS_EXPIRAN`, por defecto
  2027-12-31): mientras no pase, el panel devuelve exactamente el mismo texto de link todos los días.
- Un token de un rol no abre otra app: cada HTML pide solo su propio prefijo
  (`/api/v1/alpez/apps/<rol>/...`). Los costos nunca salen en la tienda ni en el rastreo.
- Cada app es instalable: el HTML pide `/api/v1/alpez/apps/<rol>/manifest.json?t=<token>` y ese
  manifiesto pone el token en `start_url`, así el ícono del teléfono abre la app ya autenticada.
- Ubicación sin GPS: el chofer pulsa "Encender y compartir ubicación" y el navegador manda
  `lat`/`lon` a `/api/v1/alpez/apps/ruta/manifiestos/{id}/posicion`. El cliente no ve coordenadas
  sueltas: ve un mapa (`OpenStreetMap embed`), la placa, el chofer, el teléfono y la distancia/ETA.
  Si el cliente no dio ubicación, se usa la dirección como referencia. Nada de seguimiento satelital.

### Alpes Camión (`alpez_app_ruta.html`), pensado para el teléfono del chofer

- **Entrada con cédula y PIN** en una tarjeta dentro de la página (`#tarjeta-sesion`, campos
  `#i-cedula` y `#i-pin`), no en `prompt()`: el teclado numérico del teléfono funciona, el PIN no
  queda en el historial de diálogos y el error se ve en la barra de avisos. La sesión se guarda en
  `localStorage` (`alpez_sesion_ruta`) y el encabezado muestra nombre, cédula y cargo con "Salir".
  Los botones de sesión se enganchan al final del `<body>`: en el `<head>` los elementos todavía no
  existen y el listener de "Salir" quedaba muerto.
- **Entrega y novedad dentro de la parada**, no en `prompt()`: "Entregado" despliega el campo de
  quién recibió; "No entregado" muestra los motivos frecuentes (cliente ausente, local cerrado,
  dirección errada, no quiso recibir, no tenía el pago) más texto libre. El formulario vive en
  `estado.formulario`, así el refresco automático de 45 s no borra lo que el chofer está escribiendo.
- **Cada parada cerrada dice quién la cerró**: la entrega muestra "Recibió: … · entregó …" y la
  novedad "Novedad: … · reportó …". En el servidor `_marcar_entrega()` guarda `entregado_por` y
  `ruta_novedad()` guarda `novedad_por` (nombre y cédula) y ambos escriben en la bitácora blindada
  (`ENTREGA_CONFIRMADA` / `NOVEDAD_ENTREGA`), que es lo que hace válido el "queda a tu nombre".

### Alpes Despacho (`alpez_app_despacho.html`)

- Misma entrada por cédula y PIN en tarjeta (`#tarjeta-sesion`), no en `prompt()`: el despachador
  deja de teclear en diálogos del navegador y el error de cargo ("Tu cargo (Chofer) no tiene acceso
  a esta app.") se lee en la barra de avisos. Sus botones también se enganchan al final del `<body>`.
- "Entregar" en una parada abre el campo de quién recibió dentro de la misma parada y al confirmar
  la parada queda con el chip ENTREGADO y "Recibió: … · entregó …". El refresco de 30 s se salta
  mientras hay un formulario abierto, para no borrar lo que se está escribiendo.

## Trabajadores, auditoría de precios y seguridad

- Personal: `TRABAJADORES` (dict por cédula) se llena desde `ALPEZ_TRABAJADORES` (JSON inline) o
  `ALPEZ_TRABAJADORES_ARCHIVO` (ruta). El PIN nunca se guarda en claro: `_hash_pin()` usa SHA-256
  con sal por trabajador y `_trabajador_publico()` borra `pin_hash`/`sal` antes de responder.
  Ver `alpez_trabajadores.ejemplo.json`.
- Matriz de permisos: `CARGOS` (GERENTE, ADMINISTRADOR, ALMACENISTA, DESPACHADOR, CHOFER, CAJERO,
  AUDITOR) define qué apps abre cada cargo y quién tiene `precios`. Solo gerencia y administración
  cambian costos; el resto recibe 403 y el intento queda en la bitácora.
- Sesión: `POST /api/v1/alpez/apps/<rol>/sesion` con cédula + PIN devuelve `<cedula>|<rol>|...`
  firmado con HMAC-SHA256 (`ALPEZ_APPS_SECRETO`), válido 12 h. Viaja en `X-Alpes-Sesion` y
  `GET /api/v1/alpez/sesion` la valida sin revelar el PIN. Cinco PIN malos bloquean la cédula 15 min.
  La sesión es contexto, no la única barrera: el 403 del cargo se evalúa en el servidor.
- Auditoría de precios: cada cambio de `costo` en la app de carga crea una fila en
  `AUDITORIA_PRECIOS` con costo antes/después, variación %, cédula, nombre, cargo, IP y origen.
  Se lee en `GET /api/v1/alpez/auditoria/precios` (cambios + resumen por trabajador + reglas).
- Alertas automáticas (`VARIACION_ALERTA_PCT` 25%, `MAX_CAMBIOS_PRECIO_VENTANA` 3 en
  `VENTANA_PRECIOS_SEG` 600 s): `BAJA_DE_PRECIO`, `VARIACION_FUERA_DE_RANGO`, `RAFAGA_DE_CAMBIOS`.
  Se ven en la pestaña "Auditoría y Seguridad" y en `/api/v1/alpez/seguridad`.
- Alta y baja de personal: `POST`/`DELETE /api/v1/alpez/trabajadores[/{cedula}]` exigen
  `X-Alpes-Clave: $ALPEZ_CLAVE_GERENCIA`. Sin esa variable el endpoint responde 503: es la forma
  de que un link repartido no sirva para inventar personal. Cada alta/baja se firma en el ledger.
- Las entregas (`_marcar_entrega`) guardan el trabajador que confirmó: la hoja de ruta deja de ser
  anónima.
- `arrancar_alpez.sh` exporta `ALPEZ_CLAVE_GERENCIA` desde `alpez_clave_gerencia.txt` (600, fuera
  de git) y fija `ALPEZ_DATABASE_URL=sqlite:///alpez_estado.db` si no hay DSN, para que el personal,
  la auditoría y el ledger sobrevivan al reinicio.

## Cajas registradoras y su agente (`caja_agent/`)

- Cada caja es un cliente con token propio: `CAJAS_AGENTE` (por `register_id`) guarda
  `token_hash` + `sal` (SHA-256, nunca el token en claro) y `secreto_precios`, que se
  entregan una sola vez en el alta. Sin token no hay latido, ventas ni precios.
- Endpoints: `POST /api/v1/alpez/cajas` (alta, `X-Alpes-Clave`), `POST /api/v1/alpez/cajas/{id}/token`
  (rotación), `DELETE` (baja), `GET /api/v1/alpez/cajas` (panel), `POST .../latido`,
  `POST .../ventas`, `POST .../eventos`, `GET .../precios`, `GET /api/v1/alpez/cajas/auditoria`,
  `GET /api/v1/alpez/cajas/agente/paquete.zip` (arma el ZIP del agente con `zipfile`, sin depender
  de GitHub; el panel lo enlaza junto al `.exe` de Releases).
- El alta también crea la caja en `caja_agent.cajas`, así sus ventas caen en el mismo arqueo
  y en el mismo ledger que el resto (`VENTA_CAJA` por venta, con factura y descuadre).
- Ventas idempotentes por `venta_id`: reenviar el lote no duplica. El servidor recalcula el
  total con su lista y compara contra el precio de la caja (`TOLERANCIA_PRECIO_PCT` 0,5%):
  la diferencia se registra como `PRECIO_FUERA_DE_LISTA` con `descuadre_usd`.
  Factura repetida = `FACTURA_FISCAL_REPETIDA` (CRITICA); venta con más de
  `VENTA_DIFERIDA_ALERTA_SEG` (900 s) = `VENTA_DIFERIDA`.
- Precios firmados: `_firmar_precios()` usa HMAC-SHA256 con `secreto_precios` de esa caja.
  El agente (`Servidor.verificar_firma`) descarta la lista si la firma no cuadra y lo reporta
  como `PRECIOS_NO_CONFIABLES`. No reutilizar `ALPEZ_APPS_SECRETO` para esto: ese firma links.
- Latido cada 30 s con `LATIDO_TOLERANCIA_SEG` = 180 s: más de eso y el panel marca la caja
  como *SIN AVISO*. Un hueco mayor a 900 s deja alerta `CAJA_ESTUVO_DESCONECTADA`.
- El agente es stdlib puro (sin dependencias) para que quepa en un exe portable y corra en
  PC viejas: SQLite (`datos/alpez_caja.db`), cola offline, pantalla local en `127.0.0.1:8090`.
  Fuentes de venta en `alpez_caja_fuentes.py`: `archivo` (CSV `;`, incremental por byte y con
  la cabecera reinyectada), `puente` (módulo por marca con `leer_ventas(desde)`) y `simulado`.
- Marcas fiscales en `caja_agent/alpez_marcas_fiscales.json` (editable). El agente no reemplaza
  a la máquina fiscal: guarda número de factura y de control que emite el equipo autorizado por
  el SENIAT. La providencia de cada modelo hay que confirmarla con el SENIAT, no con este archivo.
- Pruebas: `python caja_agent/test_caja_agente.py` (levanta el gateway real y cubre alta, venta,
  idempotencia, offline, precio alterado, token ajeno, firma y ledger).
- Distribución: `.github/workflows/agente-caja.yml` compila `AlpesCaja.exe` en Windows y lo
  publica en Releases al empujar un tag `caja-v*`. El panel enlaza
  `.../releases/latest/download/AlpesCaja.exe` (override con `ALPEZ_CAJA_DESCARGA`).

## Invariants

- Price tiers are computed from cost in `AgentePosteo.generar_catalogo_alpez`: 1.24 retail,
  1.17 wholesale, 1.14 VIP. The VIP factor must stay above 1.1364, otherwise
  `AgenteAdministracion.MIN_MARGIN_PCT` (12%) rejects every 15+ unit order.
- Never hardcode prices in the frontend; it renders whatever `/api/v1/alpez/catalog` returns.
- Without a database DSN, cash state, the dispatch queue and the ledger live in process
  memory: a restart resets the demo and multiple workers would not share state. Either
  set `DATABASE_URL` or run a single worker.

## Notes

- `Alpez_App_v4_Sistema_Completo_NOB.zip` llegó corrupto (los bytes binarios se reemplazaron por
  caracteres de reemplazo UTF-8). La fuente buena son los archivos sueltos del repositorio.
- The container has no emoji font, so emoji render as empty boxes in this environment only.

## Presentación de gerencia (`alpez_presentacion.html`)

- Deck de 31 diapositivas en un solo archivo, sin dependencias: tipografía de Google Fonts
  (Fraunces + IBM Plex), capturas del sistema embebidas como `data:image/jpeg;base64` y
  navegación por teclado (← →, espacio, Home/End, `F` pantalla completa, `P` imprimir),
  gestos táctiles y enlaces profundos (`/presentacion#7`).
- Orden: portada, diagnóstico, qué es, pantallas, el día en 8 pasos, mapa de las once
  aplicaciones y una ficha por aplicación (6–17: Tienda Alpes, Cajas y arqueo, Cuentas,
  Posteo y rutas, Despacho, Apps del equipo, Alpes Carga, Alpes Despacho y Camión,
  Alpes Market, AlpesCaja, Auditoría); luego 18 "Hecho a la medida" (qué se configura a
  pedido del comprador), 19 datos de la distribuidora y cuentas por cargar, 20 gastos
  operativos; y después pagos, precios, agentes de IA, ahorro, proyección, ventajas por
  rol, gobernanza, 29 "La inversión" (oferta), arranque y cierre.
- Cifras comerciales que hay que sostener al día si cambian los proveedores: operación
  ≈ US$ 50–60/mes (Render Standard 25 + Postgres Basic 1 GB 19 + Backblaze 2 + correo 4 +
  WhatsApp 0–10) más el dominio, US$ 50–200 al año y a nombre de ALPES; oferta US$ 2.400 de
  implementación + US$ 149/mes, o US$ 299/mes sin inicial (año 1 = US$ 4.188); retorno
  estimado US$ 400/mes con los supuestos de la diapositiva 25. La diapositiva 20 explica por
  qué se cotiza el plan Standard y no el mínimo de US$ 7 (duerme el servicio).
- Las fichas de aplicación usan la plantilla `.app` (texto + captura) con lista numerada
  `.app__pasos`. Esa lista va con `padding-left` y `::before` absoluto a propósito: un
  `display:grid` en el `li` rompe el texto en Chrome porque intercala `<b>` con texto.
- Se sirve en `/presentacion` (`FileResponse`) y el PDF en `/presentacion.pdf`. El panel de
  gerencia enlaza a la presentación desde la cabecera.
- Regenerar el PDF tras cambiar el deck (el PDF son capturas página por página, no una
  impresión CSS; así se conserva el diseño oscuro exacto):
  ```bash
  for i in $(seq 1 31); do
    chromium --headless --no-sandbox --disable-gpu --hide-scrollbars \
      --virtual-time-budget=4000 --window-size=1920,1080 \
      --screenshot=/tmp/pdfpaginas/p$(printf %02d $i).png \
      "http://127.0.0.1:12000/presentacion?pdf=1#${i}"
  done
  # luego: redimensionar a 1600x900 (JPEG q84) y armar el PDF con pymupdf
  ```
  `?pdf=1` activa `body.modo-pdf`, que oculta la barra de navegación y las animaciones.
- Las cifras de ahorro (216 h → 24 h al mes) son estimaciones con supuestos declarados en la
  propia diapositiva: 4 cajas, 2 rutas, 1 almacén, 26 días. Si cambian las horas de partida,
  actualizar también las barras (`--v:`) y la nota de supuestos.

## Verificación funcional en producción (2026-11-29, `alpes-app-v4.onrender.com`)

Recorrido completo hecho en navegador sobre el servicio de Render, no solo por HTTP:

- **Tienda**: buscar, agregar al carrito, checkout con RIF de tienda, pedido `WEB-…` creado y rastreo por teléfono.
- **Despacho**: la cola toma el pedido, "Generar manifiesto" crea `DESP-…` con guía NOB, "Guardar chofer" y "Ver paradas" responden.
- **Camión**: manifiesto listado, hoja de ruta con datos del cliente, "Cómo llegar" (Google Maps) y "Llamar" (`tel:`). En esa fecha `entregar` y `novedad` pedían el dato con `prompt()`, que la automatización headless descarta; después se cambiaron a formularios dentro de la parada y el recorrido se repitió en local (ver "Alpes Camión" arriba).
- **Carga**: login cédula+PIN, rol ALMACENISTA recibe "El costo lo cambia gerencia" al tocar el costo; con GERENTE el cambio pasa, recalcula precios y queda en la bitácora con cédula, cargo e IP.
- **Panel**: buscador, "Copiar link" (mensaje "Link copiado: …/r/ALPES"), pestaña "Apps del equipo" con los cuatro links con token, pedido del mayor `ALP-7301` aprobado y cobrado con factura NOB y cobro en `TIENDA-NORTE-CAJA-01`, que aparece en la cola de despacho.
- **Caja**: `POST /api/v1/alpez/cash/arqueo` responde `CUADRADO_EXACTO`; el ZIP del agente (`/api/v1/alpez/cajas/agente/paquete.zip`) baja con 9 archivos válidos.
- **Auditoría**: `/api/v1/alpez/audit/global` → `intact: true`, `CERTIFICADO_SIN_ALTERACIONES`.
- **PWA**: `/manifest.json` y `/manifest-tienda.json` (200), `/sw.js` (200). No existe `/manifest.webmanifest`.
- **Presentación**: `/presentacion` navega las 31 diapositivas (`#2`, …) y `/presentacion.pdf` es un PDF 1.7 de 31 páginas.
- **Suite propia**: `python test_alpez_v4.py` termina en "Todo en verde" (levanta uvicorn con base temporal).

Notas operativas del servicio free:

- Sin disco persistente, `ALPEZ_DATABASE_URL=sqlite:////tmp/alpes_estado.db` se pierde en cada reinicio: se van pedidos, personal y bitácora. Para producción real hay que pasar a plan pago con disco.
- El personal no viene del repo (`alpez_trabajadores.json` está ignorado por git): en Render hay que darlo de alta con `POST /api/v1/alpez/trabajadores` y la clave de gerencia. Para las pruebas quedaron tres fichas demo (V-11111111 GERENTE 2468, V-22222222 ALMACENISTA 1357, V-33333333 CHOFER 8642); hay que reemplazarlas por el personal real.
- Sin `ALPEZ_WHATSAPP_DESPACHO` el pedido aprobado no genera el aviso por WhatsApp (el panel lo dice en pantalla).
