<p align="center"><img src="docs/cover.png" alt="Altavoz" width="100%"></p>

# Altavoz

Motor para que un equipo pequeño atienda sus redes sociales sin parecer un bot: DMs de bienvenida a los seguidores nuevos de Instagram, respuestas a comentarios y publicación de vídeos en TikTok, con límites humanos, simulación por defecto y un interruptor general.

![Licencia MIT](https://img.shields.io/badge/licencia-MIT-blue) ![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab) ![Tests](https://img.shields.io/badge/tests-36%20en%20verde-2ea44f) ![Estado](https://img.shields.io/badge/estado-funcional-38bdf8)

Lo desarrollé para una empresa del sector inmobiliario (anonimizada), que gestionaba varias cuentas de Instagram de marca. En esta versión pública todas las marcas, cuentas, textos y datos son inventados.

> **Uso responsable.** Altavoz automatiza acciones en plataformas de terceros. Úsalo solo con cuentas propias, respetando los
> [Términos de uso de Instagram](https://help.instagram.com/581066165581870), las
> [Condiciones de la plataforma de Meta](https://developers.facebook.com/terms/) y las
> [Directrices de TikTok para desarrolladores](https://developers.tiktok.com/doc/our-guidelines-developer-guidelines), así como
> la normativa de protección de datos y comunicaciones comerciales (RGPD, LSSI). Escribe solo a quien ya sigue tu cuenta,
> con pocos mensajes, respeta al instante las peticiones de baja y no lo uses para spam. La parte de Instagram usa la sesión
> web de una persona y no la API oficial: puede dejar de funcionar si Instagram cambia su web, y la plataforma puede
> restringir la cuenta. Por eso todo viene apagado y en simulación.

## Qué hace

- **DMs a seguidores nuevos**: descubre seguidores de cada cuenta, descarta perfiles de empresa, verificados o ya contactados desde otra marca, y les escribe un primer mensaje con variantes A/B y hasta dos seguimientos espaciados.
- **Límites humanos**: horario de envío, pausas aleatorias entre mensajes, tecleo a velocidad de persona, ticks que a veces "no hacen nada" y una rampa de calentamiento (5 mensajes el primer día, hasta 30 en dos semanas).
- **Seguridad primero**: cuatro llaves para enviar de verdad (`dry_run`, cuenta activada, plantillas aprobadas por una persona y fichero `ENABLE_SENDING`), kill switch global, pausa automática de 24-48 h y un escalón atrás en la rampa ante cualquier bloqueo o desafío de Instagram.
- **Bandeja y respuestas**: lee las respuestas, para los seguimientos al que contesta y marca como "no contactar" al que pide la baja.
- **Respuestas a comentarios**: clasifica cada comentario (palabra clave, pregunta, apoyo, etiqueta o ruido), contesta en público y, si alguien pide información, le manda el enlace por DM. Los textos los redacta Claude con filtros de seguridad y, sin clave, se usan textos de reserva.
- **TikTok**: Login Kit (OAuth v2) y Content Posting API (publicación directa o envío como borrador), con la ventana de publicación que exigen las normas de TikTok. Incluye una API simulada para probarlo sin cuenta de desarrollador.

## Capturas

Todas con la base de demo (`bin/altavoz demo pipeline`) y el Instagram simulado: marcas, usuarios y mensajes inventados.

| Resumen por cuenta | Leads y filtros |
|---|---|
| ![Resumen](docs/screenshots/01-resumen.png) | ![Leads](docs/screenshots/02-leads.png) |
| **Respuestas a comentarios** | **Publicar en TikTok** |
| ![Comentarios](docs/screenshots/04-comentarios.png) | ![TikTok](docs/screenshots/06-tiktok.png) |
| **Conversación de un lead** | **Plantillas A/B renderizadas** |
| ![Lead](docs/screenshots/08-lead.png) | ![Plantillas](docs/screenshots/05-plantillas.png) |

## Arquitectura

```mermaid
flowchart LR
    cron["cron cada 10 min<br/>bin/altavoz tick / replies"] --> engine
    subgraph core["altavoz/"]
        engine["scheduler.Engine<br/>horario, rampa, pausas, A/B"]
        replies["replies.Replier<br/>clasifica y responde comentarios"]
        tpl["templating<br/>plantillas, vetos, bajas"]
        db[("SQLite<br/>leads, mensajes, eventos")]
        tiktok["tiktok<br/>Login Kit + Content Posting"]
    end
    engine --> tpl
    replies --> tpl
    engine --> db
    replies --> db
    tiktok --> db
    engine -- "driver" --> drv{"backend"}
    replies -- "driver" --> drv
    drv --> browser["browser.IGBrowser<br/>Chrome con sesión (Playwright)"]
    drv --> demo["demo_driver.DemoDriver<br/>Instagram simulado"]
    replies -. "redacción" .-> llm["Claude (opcional)"]
    tiktok --> ttapi["open.tiktokapis.com<br/>o API simulada"]
    panel["dashboard<br/>panel web 127.0.0.1"] --> db
    panel --> tiktok
```

- **`scheduler.Engine`**: decide en cada tick si una cuenta puede escribir (kill switch, pausa, horario, hueco desde el último mensaje, tope del día según la rampa) y a quién: primero seguimientos vencidos, luego seguidores nuevos que ninguna otra marca haya contactado.
- **Drivers**: el motor no sabe nada de Instagram. Habla con un objeto con `whoami`, `fetch_followers`, `fetch_inbox`, `send_dm` y `api`. `IGBrowser` lo hace con Chrome y la sesión de una persona; `DemoDriver` devuelve datos inventados y deterministas.
- **`replies.Replier`**: lee publicaciones propias y comentarios, comprueba en el hilo real que no se ha respondido ya, y comparte el tope diario de DMs con el motor.
- **`tiktok`**: OAuth con `state` de un solo uso, tokens cifrados con Fernet y renovados solos, `creator_info` antes de cada publicación y espera del estado final.
- **`dashboard`**: servidor HTTP de la biblioteca estándar, solo en `127.0.0.1`, con autenticación básica, cabeceras anti-iframe y comprobación de origen en los POST.

## Tecnologías

- Python 3.11+ (biblioteca estándar para el motor, el panel y los tests)
- Playwright con Chrome y perfil persistente por cuenta (modo real de Instagram)
- SQLite en modo WAL
- API de mensajes de Anthropic (Claude Haiku) para redactar respuestas, opcional
- TikTok Login Kit y Content Posting API; `cryptography` (Fernet) para los tokens
- cron + `flock` + `xvfb-run` para el despliegue; systemd para el panel

## Puesta en marcha

Requisitos: Python 3.11 o superior. Para el modo demo no hace falta instalar nada más.

```bash
git clone https://github.com/pau-olive/altavoz-redes.git
cd altavoz-redes

# Modo demo: base de ejemplo con seguidores, envíos, respuestas y comentarios inventados
export ALTAVOZ_DB=data/demo.sqlite3
bin/altavoz demo pipeline
bin/altavoz tiktok connect                 # conecta una cuenta de TikTok simulada
bin/altavoz tiktok publish https://example.com/video.mp4 --privacy SELF_ONLY --title "Prueba" --accept-music

# Panel en http://127.0.0.1:8797 (usuario admin)
ALTAVOZ_PANEL_PASSWORD=demo bin/altavoz-panel

# Tests
python3 -m unittest discover -s tests
```

Modo real:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chrome
cp .env.example .env                        # claves de Anthropic y TikTok (opcionales)
# 1) Edita config.toml (cuentas, horario, vetos) y templates/*.toml (textos)
bin/altavoz check                           # valida plantillas sin tocar Instagram
bin/altavoz login inversiones               # una persona inicia sesión en la ventana de Chrome
bin/altavoz whoami inversiones              # guarda el @usuario e id de la cuenta
bin/altavoz discover inversiones            # lee seguidores
bin/altavoz tick                            # sigue en SIMULACIÓN hasta poner las cuatro llaves
```

Para enviar de verdad hace falta, a la vez: `dry_run = false`, `enabled = true` en la cuenta, `approved = true` en su plantilla y el fichero `ENABLE_SENDING` en la raíz. El cron de ejemplo está en `deploy/crontab.txt` y el servicio del panel en `deploy/altavoz-panel.service`.

## Uso

```text
bin/altavoz status                 estado de cuentas, modo, topes de hoy
bin/altavoz preview academia       todas las variantes renderizadas con un nombre de ejemplo
bin/altavoz tick                   un paso del programador (lo llama cron)
bin/altavoz replies --seco         clasifica comentarios y redacta respuestas sin publicar
bin/altavoz kill on                para todo al instante (también las respuestas)
bin/altavoz pause subastas         pausa una cuenta
bin/altavoz tiktok creator         opciones de privacidad e interacción que permite la cuenta ahora
bin/altavoz tiktok draft video.mp4 envía un vídeo a la bandeja de TikTok del creador
```

Ejemplo de salida (recortada) de `bin/altavoz preview academia` con las plantillas de ejemplo:

```text
--- lead de ejemplo: {'first_name': 'Marta', 'username': 'marta.inv'}
[IA] Hola Marta! Gracias por seguir a Ejemplo Academia. ¿Estás empezando a aprender sobre inversión inmobiliaria o ya has hecho alguna operación?
[IB] Hola Marta, ¿qué tal? Vi que nos sigues. ¿Qué tema te gustaría que tratáramos en los próximos vídeos?
[F1A día+3] Hola Marta, por si se te pasó: el curso de introducción de Ejemplo Academia es gratis. Si quieres, te dejo el acceso por aquí.
```

## Estructura del repositorio

```text
altavoz/
  scheduler.py     motor: descubrimiento, envío, rampa, pausas, bandeja
  templating.py    plantillas A/B, placeholders, vetos, detección de bajas y de nombres fiables
  browser.py       driver real: Chrome con sesión, API web desde la página, detección de bloqueos
  demo_driver.py   driver simulado para la demo y los tests
  igposts.py       publicaciones propias, comentarios y respuesta en el hilo
  replies.py       clasificación y respuesta de comentarios (Claude + textos de reserva)
  tiktok.py        Login Kit, Content Posting API, API simulada, panel y CLI
  dashboard.py     panel web
  db.py, config.py, cli.py, demo.py
bin/               lanzadores (altavoz, altavoz-panel)
templates/         textos de ejemplo por cuenta
tests/             36 tests sin red: motor, plantillas, parsers, respuestas y TikTok
deploy/            cron y servicio systemd de ejemplo
config.toml        configuración de ejemplo (todo apagado)
```

## Decisiones técnicas

- **Simulación como estado por defecto, no como opción.** Las cuatro llaves tienen que coincidir para que salga un mensaje real; si falta una, el motor sigue funcionando entero (elige leads, rota variantes, respeta topes) pero solo apunta lo que habría enviado. Así se pueden revisar textos y ritmo durante días antes de activar nada, y el navegador ni siquiera se abre (`LazyDriver`).
- **Parecer una persona es una restricción de diseño.** Topes bajos con rampa, huecos aleatorios, ticks saltados, tecleo carácter a carácter y horario. Ante cualquier señal de bloqueo (URL de challenge, HTTP 429, textos tipo "inténtalo más tarde") la cuenta se pausa sola 24-48 h y la rampa baja un escalón, en vez de reintentar.
- **La API web se llama desde la propia página.** Seguidores, bandeja y perfil se leen con `fetch` dentro de la pestaña ya autenticada, con las mismas cabeceras que usa la web. No se guardan contraseñas ni cookies fuera del perfil de Chrome (permisos 700) y el login lo hace siempre una persona.
- **Drivers intercambiables.** El motor y las respuestas solo conocen una interfaz pequeña. Eso permite tests deterministas con un driver falso, una demo completa sin red y coordinar varias cuentas o automatismos (un fichero de coordinación opcional hace que los DMs esperen si otro bot de la misma cuenta está en pausa).
- **TikTok según sus normas de UX.** La privacidad no tiene valor por defecto, las interacciones empiezan desmarcadas, se pide `creator_info` cada vez que se abre la ventana de publicar y se valida la divulgación de contenido comercial y la confirmación de uso de música. Son requisitos de la auditoría de la Content Posting API y están cubiertos por tests.

## Estado y siguientes pasos

Funcional. El motor de DMs y las respuestas a comentarios estuvieron en uso real con varias cuentas de marca. La lógica de TikTok viene de una integración que se probó en el sandbox de TikTok durante la revisión de la app; aquí está reescrita como módulo independiente y se prueba contra la API simulada.

Cambios de la versión pública respecto al original:

- Se han quitado los backends que reutilizaban sesiones de otro bot interno; queda el navegador con sesión propia y el simulado. La respuesta a comentarios con `IGBrowser` usa la interfaz web (el original lo hacía con otra sesión) y no se ha vuelto a probar contra Instagram en esta versión.
- Marcas, enlaces, vetos y palabras clave pasan a `config.toml`; la redacción con Claude usa `ANTHROPIC_API_KEY` en vez de un proxy interno.
- Añadidos el modo demo, el Instagram simulado, la página de TikTok en el panel y los tests de TikTok.

Siguientes pasos: subida de vídeo por trozos (FILE_UPLOAD con varios chunks) para ficheros de más de 64 MB, callback HTTP propio para Login Kit en el panel (ahora el code se canjea con `bin/altavoz tiktok code`), y exportar métricas por variante A/B (tasa de respuesta) en el panel.

La idea del motor de DMs se inspiró en herramientas comerciales de "cold DM"; no incluye código de terceros.

## Licencia

MIT. Ver [LICENSE](LICENSE).

## Autor

Pau Olivé - https://pau-olive.github.io - https://github.com/pau-olive
