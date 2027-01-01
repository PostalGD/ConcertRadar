# Radar de Conciertos

Aplicación personal para detectar anuncios de conciertos y consultar eventos desde una PWA. Esta base v5.1 prioriza evitar cargos accidentales y preservar los datos; no equivale todavía a una cobertura mundial completa.

## Estado de esta base

- Catálogo inicial de artistas: `config/bands.json` (seed versionado).
- Configuración mutable, estado y eventos del rastreador: `data/runtime/` (local, ignorado por Git).
- Interfaz PWA: `web/`.
- Datos generados para la PWA: `web/data/` (locales, ignorados por Git).
- Workflow de GitHub Actions: manual y sin publicación automática; el rastreador estable se ejecuta localmente.
- Tests: `tests/`.

El catálogo, el estado y los eventos están separados para evitar que la ejecución del rastreador sobrescriba la configuración manual de artistas.

## Requisitos

- Python 3.12 recomendado.
- Dependencias indicadas en `requirements.txt`.

Instalación local:

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate
pip install -r requirements.txt
```

Ejecutar tests:

```bash
pytest -q
```

Ejecutar el rastreador:

```bash
python -m src.main
```

## Configuración y secretos

- Usa `.env.example` como referencia para las variables de entorno.
- No subas nunca un archivo `.env`, tokens, claves privadas ni credenciales.
- Los secretos de GitHub Actions, cuando sean necesarios, deben guardarse en **Settings → Secrets and variables → Actions**.
- No añadas una tarjeta ni actives facturación para este proyecto.

## Política de coste

La configuración mantiene `ZERO_COST_MODE = True` como bloqueo de proveedores con riesgo de facturación. La única excepción explícita es Groq Free para extracción de texto, protegida por límites internos; no se habilitan proveedores de pago.

La consecuencia es una cobertura limitada: la detección depende principalmente de datos estructurados disponibles en páginas oficiales. La cobertura mundial deseada todavía requiere más fuentes y parsers deterministas.

Los planes gratuitos de terceros pueden cambiar; el código no puede garantizar que un proveedor mantenga sus condiciones para siempre.

## Copias de seguridad y migración del runtime

Los archivos `data/runtime/bands.json`, `state.json` y `events.json` son la fuente de verdad mutable. No se guardan en Git porque el repositorio puede ser público y el estado contiene identificadores operativos y metadatos personales. Tampoco se debe usar una caché efímera de Actions como base de datos: GitHub puede expulsarla y una ejecución posterior podría arrancar sin el histórico.

La utilidad `scripts/runtime_snapshot.py` crea una copia ZIP versionada con SHA-256 de cada archivo. No lee `.env`, tokens ni claves:

```powershell
python scripts/runtime_snapshot.py export "$HOME\Desktop\radar-runtime-backup.zip"
python scripts/runtime_snapshot.py inspect "$HOME\Desktop\radar-runtime-backup.zip"
```

La restauración es una simulación por defecto y nunca sobrescribe datos existentes sin consentimiento explícito:

```powershell
python scripts/runtime_snapshot.py restore "$HOME\Desktop\radar-runtime-backup.zip"
# Solo después de comprobar el resumen y guardar otra copia:
python scripts/runtime_snapshot.py restore "$HOME\Desktop\radar-runtime-backup.zip" --replace --apply
```

La importación valida estructura, tamaño, rutas e integridad antes de escribir. Usa el journal recuperable de `src/persistence.py`; si se interrumpe, la siguiente ejecución completa la restauración hacia delante. Mantén siempre el ZIP fuera del repositorio y no lo compartas públicamente.

### Transporte de snapshots a un repositorio privado

Se incluye `scripts/runtime_store.py` para transferir el ZIP validado a un repositorio GitHub **privado separado**. El repositorio de código no debe almacenar `state.json`, `events.json`, backups ni claves. La transferencia valida el ZIP antes de subirlo y vuelve a validarlo antes de sustituir un archivo descargado.

Variables de entorno:

- `RADAR_RUNTIME_REPOSITORY=propietario/repositorio-privado`
- `RADAR_RUNTIME_TOKEN=<token fine-grained con Contents: read/write solo en ese repositorio>`
- `RADAR_RUNTIME_PATH=runtime/latest.zip` (opcional)

Comandos locales (no escriben ni muestran el token):

```powershell
python scripts/runtime_store.py download "$HOME\Desktop\radar-runtime-remote.zip"
python scripts/runtime_store.py upload "$HOME\Desktop\radar-runtime-backup.zip"
```

El primer comando no modifica el runtime actual; solo descarga y valida el ZIP. El segundo publica el snapshot como un único archivo versionado en el repositorio privado. GitHub Contents API impone límites de tamaño y serializa actualizaciones mediante SHA; los conflictos fallan de forma cerrada. No se debe ejecutar desde dos crawlers simultáneos. Antes de automatizar, añadiremos un lock distribuido y una verificación de identidad del repositorio privado.

Para Actions, configura los mismos valores como secrets `RADAR_RUNTIME_REPOSITORY` y `RADAR_RUNTIME_TOKEN`; nunca los escribas en YAML ni en logs. El token debe tener acceso únicamente al repositorio de runtime, no permisos administrativos.

El workflow remoto usa además un lock atómico en `runtime/.radar.lock`. Si otra ejecución ya lo creó, el crawler no arranca. El lock no caduca automáticamente: si un runner muere de forma abrupta antes de liberarlo, revisa primero en Actions que no quede ninguna ejecución activa y elimina manualmente el archivo de lock del repositorio privado antes de reintentar. No automatizamos el borrado por antigüedad para evitar que una ejecución lenta pierda su exclusión mutua.

**Bootstrap inicial obligatorio:** crea el repositorio privado vacío, configura los dos secrets anteriores en el repositorio público y sube el ZIP local ya validado con:

```powershell
$env:RADAR_RUNTIME_REPOSITORY="PostalGD/ConcertRadar-runtime"
$env:RADAR_RUNTIME_TOKEN="(configúralo en el entorno local sin pegarlo en el chat)"
python scripts/runtime_store.py upload "$HOME\Desktop\radar-runtime-backup.zip"
```

El comando debe devolver un SHA de commit. Después puedes verificar la copia remota:

```powershell
python scripts/runtime_store.py download "$HOME\Desktop\radar-runtime-remote-check.zip"
python scripts/runtime_snapshot.py inspect "$HOME\Desktop\radar-runtime-remote-check.zip"
```

El bootstrap inicial se verificó con 325 eventos y 51 bandas. Después se completó una primera ejecución remota de 46 bandas: 176 consultas a fuentes, 76 eventos nuevos y 401 eventos totales; el snapshot se publicó en el repositorio privado y el lock se liberó.

### Ejecución remota desatendida: decisión de seguridad

El workflow `.github/workflows/radar.yml` se ejecuta automáticamente cada 8 horas (UTC), además de permitir ejecución manual. El intervalo por banda sigue siendo independiente: alta 8 h, normal 24 h y baja 48 h; los conectores de descubrimiento amplio mantienen sus cadencias de 72/168 h. El crawler restaura y valida el snapshot privado, adquiere un lock distribuido, conserva checkpoints y publica el snapshot actualizado antes de liberar el lock. La PWA se redepliega después de cada ejecución correcta y también cuando cambian sus archivos de interfaz. Los artifacts de Actions y las cachés no se usan como almacenamiento primario.

## GitHub Actions

GitHub Actions ejecuta el crawler cada 8 horas y publica la PWA automáticamente solo tras un ciclo correcto. El workflow de publicación puede ejecutarse también manualmente para desplegar cambios visuales. La tarea de publicación descarga el snapshot privado, valida su integridad y exporta únicamente `bands.json`, `events.json`, `status.json` y `concerts.ics`; nunca publica `state.json` ni credenciales.

## Pendientes técnicos conocidos

1. Ampliar parsers deterministas para campos de RSS/Atom usados por agendas regionales; el descubrimiento RSS/Atom y el parser iCalendar básico ya están integrados.
2. Añadir tests de integración con HTTP simulado para cada fuente habilitada.
3. Implementada cola de reintentos persistente en `data/runtime/state.json`: backoff exponencial (15 min inicial, máximo 24 h); los fallos no marcan eventos como notificados y el estado se limpia al entregar correctamente.
4. Implementar gestión de artistas desde la PWA con persistencia segura.
5. Ampliar fuentes regionales para acercarse al objetivo de cobertura mundial.
6. Verificar por separado el despliegue y la autenticación de la PWA.



## Resiliencia de red

Las páginas independientes de una web oficial y los feeds RSS configurados para una banda se descargan en paralelo con un máximo de cuatro workers por conector; el parseo, la extracción IA, los hashes y las escrituras permanecen secuenciales para evitar carreras sobre estado compartido. Las peticiones HTTP GET de páginas oficiales, promotoras, calendarios iCalendar, Bluesky/YouTube y `robots.txt` pasan por `src/http_client.py`. El cliente usa timeouts explícitos por conector y reintentos acotados para errores de conexión y respuestas transitorias HTTP 500/502/503/504. No reintenta HTTP 429 ni espera `Retry-After`, para evitar pausas largas; tampoco reintenta operaciones de escritura ni lecturas tras errores de cuerpo (`read=0`). Cada petición usa una sesión aislada para evitar estado compartido entre conectores.

## Persistencia y publicación recuperable

Cada ejecución prepara primero los bytes de todos los artefactos y los escribe en temporales ubicados junto a sus destinos. Después registra un journal durable en `data/runtime/.publication-journal.json` y reemplaza los destinos mediante `os.replace`.

- El snapshot incluye los archivos mutables de `data/runtime/` y los artefactos generados localmente de `web/data/`. El catálogo semilla `config/bands.json` no se modifica.
- Si el proceso se interrumpe durante los reemplazos, la siguiente ejecución recupera el journal **antes de leer cualquier JSON** y completa la publicación hacia delante.
- Si el journal está corrupto o falta tanto un temporal como su destino, el proceso falla de forma cerrada: no borra el journal ni sobrescribe los datos.
- Los reemplazos individuales son atómicos; el conjunto no es simultáneamente visible durante los milisegundos de publicación. La garantía es recuperación tras interrupción antes de continuar, no atomicidad multiarchivo instantánea para lectores externos de la PWA.
- No borres manualmente `data/.publication-journal.json` ni los archivos `.stage` mientras exista una recuperación pendiente.

## Seguridad y datos

No elimines ni reemplaces `data/runtime/state.json` o `data/runtime/events.json` sin copia de seguridad. Estos archivos no se versionan y sobreviven a los pulls. Antes de migraciones de esquema, conserva una copia y añade tests de compatibilidad.


## Validación de calidad de eventos

Antes de fusionar resultados nuevos con el histórico, `src/event_validation.py` aplica una validación estructural conservadora:

- Rechaza registros sin banda, ciudad o fecha ISO válida (incluidas fechas imposibles).
- Normaliza espacios, países conocidos y claves de evento; los países desconocidos quedan sin código en vez de adivinarse.
- Descarta campos opcionales malformados (hora, URLs, coordenadas y precios) sin perder un concierto que sí tiene identidad, fecha y ciudad válidas.
- Limita la confianza al intervalo 0–1 y normaliza estados desconocidos a `announced`.
- Devuelve contadores por motivo de rechazo en el resumen de cada ejecución.

Esta capa comprueba consistencia estructural; no demuestra que un concierto exista ni corrige contradicciones semánticas entre fuentes. Los eventos históricos ya guardados no se eliminan ni se reescriben por esta validación.


### Descarga RSS/Atom resiliente

Los feeds RSS y Atom configurados, los feeds descubiertos en promotoras y los feeds de promotoras ahora se descargan mediante `src.http_client.parse_feed_url`. Esto aplica el mismo timeout y la misma política acotada de reintentos HTTP que el resto de conectores, y solo entrega los bytes descargados al parser. Los errores HTTP se propagan al conector para que no se registren como una descarga correcta ni se pierda la oportunidad de reintento. Además, un feed RSS configurado que falla no adelanta la cadencia de esa banda, y una promotora con un endpoint RSS/web fallido conserva su revisión pendiente. Los feeds válidos pero vacíos sí cuentan como comprobación correcta. Esto evita que un fallo transitorio quede oculto durante ocho horas.


## IA opcional y control de costes

La extracción semántica prioriza Ollama local (GPU si está disponible), sin cuota ni coste por petición. La cascada es: Ollama local → Gemini API Free (opt-in explícito) → Cloudflare Workers AI Free (opt-in explícito) → Groq Free. `ZERO_COST_MODE = True` bloquea proveedores con riesgo de facturación, OCR cloud y transcripción. Tener una clave en `.env` no activa por sí sola un proveedor cloud.

Ollama se configura con `OLLAMA_ENABLED=true`, `OLLAMA_BASE_URL=http://127.0.0.1:11434` y `OLLAMA_MODEL`. Radar comprueba `/api/tags`, detecta los modelos ya instalados y nunca descarga modelos automáticamente. Si el modelo configurado devuelve JSON inválido, prueba `qwen3:4b-instruct` solo si ya está instalado; cuando un modelo funciona, lo prioriza durante el resto de esa ejecución. Las peticiones usan `/api/chat` con JSON Schema (array raíz), entrada limitada a 6.000 caracteres, contexto de 8.192 tokens y un reintento mayor únicamente cuando la generación se trunca. `think=false` evita que el razonamiento consuma el presupuesto sin emitir el JSON requerido. Un fallo abre un cooldown local de 60 segundos.

Gemini usa `gemini-3.5-flash-lite` y salida JSON estructurada con un esquema adaptado a los tipos nullable admitidos por Gemini. El usuario ha confirmado que su clave pertenece al nivel gratuito, por lo que `GEMINI_FREE_TIER_ENABLED=true` queda activado en `.env.example`; basta con tener `GEMINI_API_KEY` configurada. El límite interno es de 80 peticiones/día y 4 segundos entre solicitudes; Google aplica además sus propias cuotas y elegibilidad. Si la clave deja de pertenecer al nivel gratuito, desactiva la flag. Cloudflare y Groq siguen sujetos a sus opt-ins y límites internos.

Groq usa `openai/gpt-oss-120b` como último respaldo. No actualices a planes de pago ni configures facturación para Radar.


### Límites internos de Groq Free

La organización Groq consultada para este proyecto muestra para `openai/gpt-oss-120b` y `openai/gpt-oss-20b` 10 solicitudes/minuto, 100 solicitudes/día, 8.000 tokens/minuto y 200.000 tokens/día. Radar reserva un máximo interno de 80 solicitudes diarias para Groq, dejando margen para pruebas y otros proyectos de la organización. Cada intento HTTP se contabiliza, incluidos errores, y la reserva se escribe en `data/runtime/state.json` antes de enviar la petición. El ritmo se limita a 6 RPM (10 segundos entre peticiones) para dejar margen al límite de 8.000 TPM; cada entrada se trunca a 2.500 caracteres y la salida se limita a 400 tokens.

Los límites internos reducen el riesgo de alcanzar las cuotas de Groq, pero no garantizan disponibilidad: la organización comparte sus límites con otros proyectos. La extracción solo se ejecuta cuando existe `GROQ_API_KEY`; sin clave, el crawler sigue usando las fuentes deterministas gratuitas.


### Descubrimiento internacional mediante Google News

Cuando hay un proveedor de extracción disponible, cada banda consulta una edición regional de Google News en su ciclo RSS normal. La edición rota entre Estados Unidos, Reino Unido, España, Alemania, Francia, Japón y Corea del Sur. Las bandas sin ningún evento persistido reciben además una búsqueda ampliada independiente cada 72 horas: tres mercados por pasada y alias del artista (máximo cuatro términos), sin repetir búsquedas en cada ejecución. Se incluyen términos de conciertos en varios idiomas. Las fechas del artículo no se consideran fechas de concierto: la IA debe extraer una fecha explícita del anuncio y el validador rechaza eventos incompletos.


### YouTube público sin API key

Radar consulta el feed Atom público de cada canal (endpoint /feeds/videos.xml?channel_id=…) sin YouTube Data API ni unidades de cuota. Si el catálogo solo contiene un handle @usuario, el conector visita la página pública del canal una vez, extrae el channel ID y lo conserva en data/state.json. Las ejecuciones posteriores consultan directamente el feed. YouTube limita el feed a las publicaciones recientes (habitualmente 15); no es un archivo histórico ni garantiza que cada vídeo anuncie conciertos.

El conector solo descarga vídeos cuando Groq u Ollama están disponibles para interpretar el texto. Conserva los hashes sin confirmar si falla la extracción y no adelanta la cadencia si la descarga o el análisis fallan. YouTube puede responder temporalmente con errores 404/500; esos fallos quedan reintentables. Es un endpoint público no documentado como API con SLA.

### Agendas de salas configurables

El catálogo admite una lista opcional `venues` en `config/bands.json`. Cada sala puede declarar `id`, `name`, `city`, `country`, `address`, `timezone`, `url` y/o `rss_url`. Radar consulta únicamente las URLs configuradas o los feeds RSS/Atom anunciados explícitamente por la página mediante enlaces HTML `rel="alternate"`.

- Los feeds se filtran por nombre y alias de las bandas activas.
- Las páginas JSON-LD se cachean por sala y banda: una banda añadida posteriormente sigue analizándose aunque la página no haya cambiado. Los eventos se clasifican como `venue_jsonld`.
- La fecha del concierto debe venir en un campo explícito (`date_local`, `event_date` o `start_date)); nunca se reutiliza la fecha de publicación de una noticia.
- El JSON-LD Schema.org/Event se acepta únicamente cuando identifica expresamente a la banda en el evento/performer.
- Se respeta `robots.txt`, se deduplican entradas por contenido y los fallos de descarga no adelantan la cadencia global de salas.
- La configuración inicial contiene `"venues": []`: no se han añadido salas ficticias ni endpoints sin verificar. La siguiente fase será incorporar salas con feeds y calendarios comprobados.



El rastreo global de promotoras solo avanza su cadencia cuando todos los endpoints configurados se han podido consultar. Si falla una descarga RSS o una web, el orquestador conserva la revisión como pendiente para reintentarlo en la siguiente ejecución; una respuesta válida sin eventos sí cuenta como consulta completada.


### Checkpoints durante el rastreo

El crawler publica un snapshot recuperable al terminar cada banda. Cada checkpoint valida y fusiona los eventos obtenidos hasta ese momento, persiste el estado de fuentes y cuotas y actualiza la PWA mediante el journal de publicación. Si una petición posterior se bloquea o el proceso se interrumpe, los resultados y el estado de las bandas ya completadas permanecen guardados. Las notificaciones siguen reservadas al cierre normal de la ejecución; los checkpoints no envían alertas.


Las peticiones HTTP usan reintentos acotados para errores transitorios 5xx. Las respuestas 429 no se reintentan dentro del cliente ni se espera un encabezado Retry-After potencialmente largo: se devuelven al conector para que la ejecución pueda continuar y la fuente se reintente en otra pasada.


## Persistencia local y actualizaciones seguras

Desde la migración de persistencia, Radar mantiene el catálogo editable, el estado de consultas, las cuotas y los eventos en `data/runtime/`. El catálogo versionado `config/bands.json` es únicamente la semilla inicial: no se modifica durante el rastreo ni al procesar comandos de Telegram. Los JSON y calendarios de `web/data/` son artefactos generados localmente y no se versionan. Así, ejecutar el crawler no ensucia la rama ni bloquea los pulls.

En la primera ejecución tras actualizar, si `data/runtime/bands.json` no existe, se crea desde `config/bands.json`. En una migración desde la estructura anterior, conserva una copia de `data/state.json`, `data/events.json` y `config/bands.json`; tras actualizar, colócalas como `data/runtime/state.json`, `data/runtime/events.json` y `data/runtime/bands.json`, respectivamente. No sobrescribas archivos `data/runtime/` que ya contengan datos más recientes. Conserva también los JSON de `web/data/` como respaldo local.


## Diagnóstico de fuentes

Cada ejecución registra por artista y conector el estado de la última consulta, su hora, duración, número de eventos coincidentes y error si lo hubo. La PWA muestra las últimas 20 consultas en la pestaña Cuotas y distingue estados completados, parciales y errores. Los escaneos parciales conservan la fecha del último éxito completo. `completed` significa que el conector terminó sin fallos de endpoint conocidos; `partial` indica que una o más URLs configuradas fallaron y se reintentará; `error` indica una excepción no controlada por el conector. `events_found: 0` significa que no encontró anuncios coincidentes, no que la banda no tenga conciertos. Los conectores que manejan internamente fallos transitorios pueden devolver una lista vacía y mantener el estado como completado; por eso el diagnóstico no equivale a una verificación externa de disponibilidad.


## PWA móvil: instalación y modo sin conexión

La interfaz de `web/` es una PWA estática. En Android, abre la URL publicada desde Chrome y utiliza el botón **Instalar app** cuando el navegador emita `beforeinstallprompt`; la disponibilidad depende de los criterios de instalación del navegador. Si el botón no aparece, usa el menú de Chrome → **Instalar aplicación** o **Añadir a pantalla de inicio**.

En iOS/iPadOS, Safari no expone el mismo evento de instalación: abre la web en Safari, pulsa Compartir y selecciona **Añadir a pantalla de inicio**.

El service worker guarda la carcasa de la PWA y conserva la última respuesta correcta de `events.json`, `bands.json` y `status.json`. Si no hay conexión, la aplicación puede mostrar esos últimos datos guardados; no rastrea conciertos ni actualiza datos sin conexión. El indicador **Sin conexión** informa del estado de red del dispositivo, no garantiza que el servidor esté disponible cuando aparece **En línea**.

Los favoritos se guardan en el almacenamiento local del navegador/dispositivo. No se sincronizan entre móviles ni se incorporan a los snapshots del rastreador.


### Copias de seguridad de favoritos

La pestaña **★ Favoritos** permite exportar artistas y conciertos guardados a un JSON versionado (`schema_version: 1`). La importación valida el formato, limita el archivo a 1 MB y cada lista a 5.000 identificadores, y realiza una unión aditiva: nunca elimina los favoritos que ya existían en el dispositivo. Guarda el archivo exportado fuera del almacenamiento del navegador si quieres conservarlo al cambiar de móvil o borrar los datos de la PWA.

El respaldo solo contiene identificadores de favoritos; no incluye datos privados, credenciales, estado del crawler ni el histórico completo de conciertos.
