# Mando TV

Control unificado del salón desde el iPhone, sin mandos físicos.

Servidor Python (solo stdlib + `websockets`, compatible con Python 3.8) que corre 24/7 en un **MacBook Pro con macOS** en la misma red que las teles. Controla a la vez una **LG webOS** (WebSocket SSAP) y una **Xiaomi MiTV Android TV** (ADB por red) y lo expone como una API HTTP. Desde el iPhone se usa con Siri, con una PWA táctil o con la app Atajos.

---

## Qué puede hacer

| Función | LG webOS | Xiaomi MiTV |
|---|:---:|:---:|
| Encender | Wake-on-LAN + SSAP | ADB si está en reposo con red (*) |
| Apagar, volumen, mute | SSAP | ADB |
| Navegación D-Pad, play/pausa | SSAP (puntero) | ADB keyevent |
| Modos de imagen (Día, Noche, Cine, Juego, Descanso) | SSAP settings | ADB settings |
| Temporizador de apagado | Proceso en el servidor | Proceso en el servidor |
| Abrir y buscar en SmartTube, Netflix, Prime, Disney+, Spotify, YouTube | webOS luna | Android intent |
| Audio por la barra (HDMI ARC) / solo audio | SSAP | — |
| Escenas de un botón: `ir_salon`, `ir_cuarto`, apagar todo | ✔ | ✔ |
| Acceso temporal de invitado (QR, túnel Cloudflare, 6 h) | ✔ | ✔ |

(*) La Xiaomi va por Wi-Fi y lo apaga en reposo profundo, así que el encendido en frío no funciona: hay que usar su mando físico. Con cable Ethernet y "Encendido por red" debería funcionar (sin probar).

---

## Cómo controlarlo

### 1. Voz (Siri)
13 atajos en `mando_tv/shortcuts/` (encender, apagar, volumen, modo noche, pausa, estado...), generados con `deploy/generar_atajos_siri.py` e instalados con `deploy/instalar_atajos_mac.py`.

```
"Oye Siri, enciende la tele LG"
"Oye Siri, modo noche LG"
"Oye Siri, apaga las teles"
```

Catálogo y frases en lenguaje natural: [`docs/SIRI_GUIDE.md`](docs/SIRI_GUIDE.md).

### 2. Mando táctil web (PWA)
```
http://<ip-del-servidor>:8899
```
Se instala desde Safari en la pantalla de inicio. Tiene D-Pad, volumen y canales, modos, escenas, apps de streaming y el panel de invitados con QR.

### 3. CLI
```bash
python3 -m mando_tv.cli --status
python3 -m mando_tv.cli --modo-noche
python3 -m mando_tv.cli --apagar-tvs
python3 -m mando_tv.cli --help
```

---

## Arquitectura

```
iPhone (Siri · PWA · Atajos)
           │  HTTP  (LAN, o Tailscale fuera de casa)
           ▼
    Servidor macOS 24/7 — ThreadingHTTPServer :8899
    ├── Shell ADB persistente + `monkey --port` (teclas) con la Xiaomi
    ├── Bucle asyncio con conexión SSAP persistente con la LG
    ├── SSE /api/events para que la PWA vea el estado en vivo
    │
    ├── LG      ──── WebSocket SSAP (3000) + Wake-on-LAN
    └── Xiaomi  ──── ADB TCP/IP (5555)
```

El servidor responde al iPhone en cuanto recibe la orden y la ejecuta en un hilo aparte, así el móvil no espera a la tele. Detalle en [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) y [`docs/PROTOCOLS.md`](docs/PROTOCOLS.md).

---

## Seguridad

- **Red local y Tailscale**: acceso sin token (es la casa).
- **CSRF**: las rutas `/api/*` rechazan con 403 las peticiones con `Sec-Fetch-Site: cross-site`, así que una web cualquiera abierta en casa no puede mandar órdenes a las teles. La PWA (mismo origen) y Atajos no envían esa cabecera.
- **Invitados**: el túnel Cloudflare usa un token temporal (6 h por defecto, `MANDO_GUEST_TTL_S`). Las rutas de Siri y de administración siguen bloqueadas desde fuera. El QR se genera en el propio navegador (`mando_tv/web/qrcode.js`, MIT), así el token no pasa por ningún servicio externo.

---

## Puesta en marcha

### Requisitos
- Servidor en la misma LAN que las teles, con `adb` instalado.
- LG: activar Wake-on-LAN y emparejar una vez (deja `~/.config/lg_tv/config.json`).
- Xiaomi: Opciones de desarrollador → Depuración ADB por red.

### Configuración
Las IPs y MACs reales van **solo** en `.env`, en la raíz del proyecto, que no se sube a Git. `config.py` lo carga al arrancar.
```bash
cp .env.example .env   # y pon los datos de tu red
```

| Variable | Uso |
|---|---|
| `LG_TV_IP`, `LG_TV_MAC` | LG (la MAC sirve para WoL y para encontrar la IP si cambia) |
| `XIAOMI_TV_IP`, `XIAOMI_TV_MAC` | Xiaomi |
| `MANDO_PORT` | Puerto HTTP (por defecto 8899) |
| `MANDO_GUEST_TTL_S` | Duración del acceso de invitado |
| `MANDO_URL` | URL base de los atajos generados (IP Tailscale del servidor) |

### Despliegue
```bash
./deploy/deploy.sh usuario@servidor
```
Copia `mando_tv/` a `~/mando-tv/` y reinicia el servicio. En macOS sincroniza también [`deploy/watchdog.sh`](deploy/watchdog.sh), que cron ejecuta cada minuto (`* * * * * ~/mando-tv/watchdog.sh`) y relanza el servidor si `/api/health` no responde; si no hay cron, usa un LaunchAgent. En Linux, systemd. El `.env` del servidor va en `~/mando-tv/.env` y el despliegue no lo toca.

### Tests
```bash
python3 -m unittest discover -s tests
```
Todo funciona con mocks: no hace falta tener las teles. GitHub Actions los ejecuta en cada PR con **Python 3.8**, la versión del servidor ([`tests.yml`](.github/workflows/tests.yml)).

---

## Caso de estudio: teclas de la Xiaomi de 2 s a 20 ms

**Síntoma**: el mando iba rápido al principio y cada vez más lento con los días.
**Medición** en la tele real (Android 11, 14 días encendida, *load average* 66):

| Vía | Por pulsación |
|---|---|
| `input keyevent N` (lo que había) | **1.330 – 3.450 ms** |
| `cmd input keyevent` | no existe en Android 11 |
| `sendevent /dev/input/eventX` | SELinux lo bloquea al usuario `shell` |
| `monkey --port` persistente | **7 – 28 ms** |

**Causa**: `input` arranca una máquina virtual Java (`app_process`) en cada pulsación, y con la RAM llena tras días encendida eso tarda segundos. La red no era el problema (el shell ADB ya era persistente).
**Arreglo**: el servidor mantiene abierta una única sesión con `monkey --port` dentro de la tele (una JVM residente, ~80 MB) y le manda `press N` por un socket. Si monkey no responde, esa tecla va por `input keyevent` y monkey se relanza en segundo plano ([`xiaomi.py`](mando_tv/xiaomi.py), `_MonkeyKeys`).

---

## API (resumen)

| Ruta | Uso |
|---|---|
| `GET/POST /api/action?cmd=…&target=lg\|xiaomi\|ambas&val=…` | Mando táctil (`encender`, `apagar`, `vol_up`, `noche`, `ir_salon`...) |
| `GET /api/siri?action=…&target=…` | Atajos de Siri; responde texto en español para que Siri lo lea |
| `GET /api/siri/nl?q=…` | Frase en lenguaje natural |
| `GET /api/status` | Estado de ambas teles (JSON) |
| `GET /api/events` | Estado en vivo (Server-Sent Events) |
| `GET /api/health` | Salud del servidor |
| `GET/POST /api/guest/tunnel` | Abrir o cerrar el acceso de invitado (solo LAN) |

---

## Problemas frecuentes

| Síntoma | Causa | Solución |
|---|---|---|
| La LG no responde | SSAP solo funciona con la tele encendida | Enciéndela primero (WoL) y espera unos 10 s |
| La LG pierde el emparejamiento | `client_key` caducada o tele restablecida | Vacía `client_key` en `~/.config/lg_tv/config.json`, arranca `python3 -m mando_tv`, acepta en la tele y vuelve a desplegar |
| Xiaomi `unauthorized` | El servidor no está autorizado en la tele | `adb connect <ip>:5555`, acepta en pantalla y marca "Permitir siempre" |
| La Xiaomi no enciende | Wi-Fi apagado en reposo | Mando físico (ver la nota (*) de arriba) |
| Siri no funciona fuera de casa | La IP de la LAN no se alcanza desde fuera | Genera los atajos con `MANDO_URL` apuntando a la IP Tailscale |

---

## Estructura

```
mando_tv/
├── server.py        # HTTP: rutas, seguridad (LAN / invitado / CSRF), SSE
├── lg.py            # LG webOS (SSAP)
├── xiaomi.py        # Xiaomi Android TV (ADB)
├── scenes.py        # Escenas de las dos teles
├── streaming.py     # Lanzar apps y buscar
├── siri_nl.py       # Frases en lenguaje natural
├── guest_tunnel.py  # Túnel de invitado con token temporal
├── discovery.py     # Encontrar la IP por MAC
├── timers.py · wol.py · status.py · metrics.py · cli.py · config.py
├── shortcuts/       # 13 atajos .shortcut
└── web/             # index.html (PWA), siri.html, qrcode.js, iconos
deploy/              # deploy.sh, generación e instalación de atajos
docs/                # ARCHITECTURE, PROTOCOLS, SIRI_GUIDE
tests/               # unittest
```

## Licencia

MIT
