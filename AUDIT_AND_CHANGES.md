# Radar de Conciertos — estabilización v5.1

## Cambios aplicados

- Escritura atómica de JSON mediante archivo temporal, `fsync` y reemplazo.
- Fusión de eventos actualiza campos y estados; una cancelación no vuelve a `announced` por datos antiguos.
- Migración compatible de claves legacy cuando una fuente aporta la sala.
- RSS usa hashes namespaced por banda y no marca entradas como procesadas cuando no hay proveedor de extracción.
- Web oficial no confirma hash de páginas que requerían IA si no hubo proveedor disponible.
- Cuotas desconocidas fallan cerradas.
- `/events` excluye conciertos pasados y cancelados.
- Service Worker v2 elimina cachés antiguas y usa red primero para shell y datos, con fallback offline.
- Workflow impide ejecuciones simultáneas y elimina despliegue externo automático.
- Política de coste estricto: IA y APIs con cuotas/cargos quedan desactivadas por código.

## Limitación funcional deliberada

`ZERO_COST_MODE = True` bloquea la IA y el OCR. Ticketmaster, YouTube, JamBase, TinySearch, Tavily, SerpApi, Setlist.fm y Resend no se ejecutan. La cobertura real queda limitada principalmente a eventos estructurados JSON-LD en webs oficiales y datos que ya existan. RSS, Bluesky y promotoras que requieren interpretación semántica no se pueden explotar plenamente sin parsers deterministas específicos.

No se puede garantizar que GitHub u otro hosting mantengan sus planes gratuitos indefinidamente. El código evita iniciar proveedores con facturación o cuotas de riesgo, pero no controla cambios futuros de condiciones de terceros.

## Validación realizada

- `python -m compileall -q src tests`: correcto.
- `pytest -q`: 4 tests correctos.
- JSON de configuración/estado/eventos: parseo correcto.
- No se han ejecutado llamadas de integración reales ni despliegues.

## Pendientes antes de producción

1. Añadir parsers deterministas RSS/iCal por fuente para recuperar cobertura sin IA.
2. Implementar una cola de notificaciones persistente por canal, con reintentos y control de Telegram `429`.
3. Añadir tests de integración con respuestas HTTP simuladas para cada conector habilitado.
4. Revisar la autenticación y publicación del panel. GitHub Pages/Cloudflare Access requieren configuración de cuenta y no quedan desplegados por este ZIP.
5. Revisar manualmente las condiciones gratuitas vigentes antes de reactivar cualquier proveedor externo.
