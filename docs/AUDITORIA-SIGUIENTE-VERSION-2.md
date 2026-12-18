# Mando TV · Auditoría de desarrollo y producto 2

18 de diciembre de 2026 · Base main `ee8edb6` · Rama `feat/auditoria-siguiente-version`.
Revisión local en Orca M4. Gabriel informa de correcciones previas desplegadas en MBP1 y p50 Xiaomi de 521 ms. Esta revisión no accedió a MBP1 ni a las TVs. En docs no había PROJECT_STATE, ORDENES, SESIONES ni DECISIONES.

## Hallazgos y cambios

| Prioridad | Riesgo observado en la base | Cambio y comprobación |
|---|---|---|
| P0 | El túnel se iniciaba por defecto incluso si fallaba el JSON. Un cuerpo demasiado largo quedaba sin consumir en HTTP persistente. | Se exige start o stop explícito. Longitud ambigua, transferencia no soportada, truncamiento o JSON inválido cierran la conexión con 400. Prueba de seis entradas sin arranque. |
| P0 | La clasificación LAN dependía de Host y la protección del navegador solo detectaba cross-site. Los invitados podían consultar errores internos. | Se comprueba también la IP del cliente directo, se rechazan Origin ajeno y same-site en API y se reserva health a LAN. Atajos sin Origin siguen admitidos. Se omiten frase y búsqueda en el log de Siri natural. Pruebas de origen, IP pública y cookie de invitado. |
| P1 | Un destino desconocido en cine podía entrar en la rama de ambas TVs. Órdenes inexistentes recibían éxito. | La API action valida antes de crear hilos. Se conserva el destino Xiaomi por omisión. Prueba de rechazo sin hilo. |
| P1 | El puerto 3000 abierto bastaba para conservar una IP LG reasignada. | Al vencer la caché se prefiere la IP accesible de la MAC conocida. Test con dos IP abiertas y una sola escritura. Sin evidencia ARP se mantiene la compatibilidad anterior. La consulta puede costar hasta 2 s en macOS, fuera de la ruta rápida de Xiaomi. |
| P1 | La cola Xiaomi contaba descartes como éxitos instantáneos y podía contar desconexiones como éxito. | Se separan descartes en xiaomi_drops y se comprueba returncode. Pruebas sobre health y tres resultados ADB. El agregado Xiaomi aún mezcla transporte y trabajador. |
| P1 | Dos esperas de 10 s podían sumar 20 s y devolver éxito por defecto. Las escenas afirmaban apagados sin confirmación. | Reloj monotónico y plazo común de 10 s en el servidor, fallo inicial y aviso por SSE si falla el encendido. Prueba con reloj simulado. Las transiciones de habitación describen órdenes solicitadas. El plazo no cancela hilos ni cubre el executor propio de esas transiciones. |
| P1 | El watchdog aceptaba HTTP 500 y usaba SIGKILL por coincidencia amplia. | curl -f, TERM limitado al módulo Python y comprobación antes de duplicar proceso. Solo sintaxis local. Si TERM no funciona se requiere intervención. |
| P2 | La PWA restringía zoom y sugería reconexión ante una orden incierta. | Se permite zoom y se indica incertidumbre al resincronizar sin repetir una pulsación. JavaScript comprobado sintácticamente. |

## Decisiones para Gabriel

1. Priorizar una reserva DHCP para LG. Decidir si ante una MAC contradictoria sin alternativa accesible se bloquea el mando. Hoy todavía puede devolverse la última IP. ARP no autentica equipos.
2. Decidir si exigir emparejamiento para administración LAN y migrar acciones GET a POST tras inventariar Atajos. Cualquier cliente LAN sigue siendo de confianza, incluidos proxies locales mal configurados. Evitar exponer directamente el puerto. El invitado aún recibe estado de dispositivos. Health restringido puede mostrar error en diagnóstico de invitado.
3. Elegir un único supervisor en MBP1 entre cron y launchd. Antes de publicar, probar recuperación ante 500 y proceso bloqueado en un entorno aislado. El pulso HTTP no certifica que las TVs respondan.
4. Priorizar mando fiable y cambio de habitación. Cast y AirPlay son opciones de reproducción. Decidir si mantener encendida la TV de origen hasta confirmar destino cuando Xiaomi duerme sin Wi-Fi. Hoy se envían ambas órdenes en paralelo.
5. Con autorización futura, medir 100 pulsaciones por transporte separando cola, ejecución y respuesta visible, con p50, p95 y descartes. Probar en iPhone instalado zoom, vuelta desde bloqueo, pérdida de SSE y aviso de fallo. No se acredita reducción de los 521 ms.

## Evidencia local

Python 3.13.7 en M4. La CI conserva Python 3.8 de MBP1 y ejecutará el mismo lanzador offline. No se ejecutó CI remota. El gancho de auditoría detecta conexiones y procesos habituales de Python incluso si se captura la excepción. No sustituye al aislamiento del sistema.

```sh
python3 -B scripts/test_offline.py
bash -n deploy/watchdog.sh
sed -n '/<script>/,/<\/script>/p' mando_tv/web/index.html | grep -vE '</?script>' | node --check
git diff --cached --check
```

Resultado local de unittest con descubrimiento en tests: 46 pruebas en verde, cero operaciones bloqueadas en la pasada final. Se simularon resolución Xiaomi e IP del anfitrión en AceStream, health y estado. No se ejecutó test_api.sh ni el watchdog.

## Revisión cruzada de Claude · segunda entrega

- iPhone. Los campos studio-input y studio-select pasan de 13 y 12 px a 16 px para evitar el aumento automático al enfocar. Se permite ampliar con dos dedos en el contenedor principal y en el cuerpo desplazable de la hoja. Falta comprobar enfoque y gestos en un iPhone físico.
- CSRF. La PWA ya usaba POST. GET /api/action devuelve 405 y Allow POST para clientes autorizados, incluso sin Origin. Se mantiene el 403 de origen ajeno. Migrar clientes externos que usen GET. El cambio no cubre otras rutas GET con efectos como Siri.
- HTTP persistente. GET con longitud distinta de 0, duplicada o con Transfer-Encoding devuelve 400 y cierra la conexión para que los bytes pendientes no se procesen como otra petición.
- Evidencia local. 49 pruebas con python3 -B scripts/test_offline.py, sin intentos bloqueados. bash -n tests/test_api.sh y git diff --cached --check correctos. El script de integración se adaptó a POST sin ejecutarlo.
