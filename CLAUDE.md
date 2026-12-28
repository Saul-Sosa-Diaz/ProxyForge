# ProxyForge — guía del proyecto

App CLI en Python que lee una decklist de TCG, descarga las imágenes de las cartas y genera PDFs listos para imprimir (63x88 mm, A4 vectorial con las imágenes a su resolución original, gutter, bleed y marcas de corte).

## Esquema de carpetas

```
tgc-card-image-downloader/
├── Dockerfile · docker-compose.yml   # python:3.11-slim; monta input/ output/ data/ src/
├── requirements.txt                  # requests, bs4, Pillow, pydantic
├── requirements-web.txt              # + streamlit (lo instalan Dockerfile y requirements-dev)
├── requirements-dev.txt · pytest.ini # pytest; pythonpath = . tests
├── input/                # decklists .txt (+ input/images para la estrategia local)
├── output/<tcg>/<mazo>/  # images/*.png + *.pdf
├── data/                 # caché (volumen)
├── src/
│   ├── main.py       # CLI: argparse, registro de estrategias, secciones [juego], códigos de salida
│   ├── app.py        # UI web Streamlit: pestañas por PDF, selector de arte, descargas
│   ├── parser.py     # .txt / texto ↔ list[DeckCard] (parse_deck_* y format_deck)
│   ├── models.py     # pydantic: DeckCard, ResolvedCard (DownloadResult no se usa)
│   ├── exporter.py   # descarga sin duplicados + cuadrícula PDF (geometría en puntos)
│   ├── pdf.py        # PdfWriter: PDF vectorial que incrusta JPEG tal cual y PNG sin pérdida
│   └── strategies/
│       ├── base.py   # clase abstracta TCGStrategy + warn_unsupported_art
│       ├── local.py · lorcana.py · mtg.py · pokemon.py · villainous.py
│       └── __init__.py   # reexporta las estrategias + __all__
└── tests/
    ├── mocks.py      # FakeSession/FakeResponse, FakeStrategy, cargadores de fixtures
    ├── test_local.py · test_lorcana.py · test_mtg.py · test_pokemon.py · test_villainous.py
    ├── test_exporter.py  # generación de PDFs · test_pdf.py (PdfWriter) · test_parser.py · test_main.py (CLI) · test_app.py (AppTest)
    └── fixtures/     # decks/*.txt, images/, responses/*.html|json, card.png, card_back.png
```

## Arquitectura

- App de línea de comandos: procesa un mazo por ejecución, no hay servidor. UI web opcional con Streamlit (`src/app.py`) que reutiliza el mismo núcleo.
- Patrón Strategy: `TCGStrategy` (`src/strategies/base.py`) define `fetch_card_image` (abstracto), `fetch_card_back_image` (opcional, devuelve `False` por defecto) y `list_art_options` (opcional, `[]` por defecto; MTG y Lorcana devuelven `ArtOption(value=<marcador [art]>, label, image_url)` para el selector de arte de la web; MTG lista primero todas las imágenes de MPC (`mpc:<id>`, por DPI) y luego Scryfall como `set:num`), más los atributos `name` y `supports_art`.
- Una estrategia por juego o fuente. `Exporter` recibe la estrategia del mazo inyectada y no depende del juego.
- Idioma MTG: `MTGStrategy(language="es")` (CLI `--lang`, web «Idioma de las cartas (MTG)») usa Scryfall en ese idioma (`/cards/<set>/<num>/<lang>`, si no `oracleid:… lang:…`, si no el inglés) y no usa MPC salvo `[mpc:<id>]` explícito (`pin_art`/`prefetch` lo saltan). `TCGStrategy.image_tag` (`lang-es`) se añade a la clave de las imágenes cacheadas para no reutilizar las inglesas.
- Expansión: `TCGStrategy.expand_card(card)` (opcional, `None` por defecto) sustituye una línea por varias; `Exporter.resolve_images` llama primero a `_expand_cards`, así que lo resuelto (y la decklist guardada) son las líneas expandidas. Villainous (`src/strategies/villainous.py`): `1 <página del villano>` → lee el wikitext por la API de MediaWiki (`api.php`; el HTML está tras Cloudflare), `parse_villain_page` clasifica las imágenes por sección (mazos `… deck` / `fate` con su reverso —imagen antes de la *Card Gallery* que menciona «back»— y las copias de `N Copies`; Realm/Domain; Guide; el resto «other») y las URLs/tamaños salen de `prop=imageinfo` en lotes de 50 (caché `_images`). Las «other» con proporción de carta (0,68–0,76) van como cartas; las demás, a la hoja `other`.
- Hojas (`DeckCard.sheet`): una sección `[<juego>:<hoja>]` imprime esas líneas a página completa en `<hoja>_<mazo>.pdf` (`sheet_pdf_name`; `_build_sheet_pdf`: una imagen por A4 ajustada a los márgenes, apaisada si la imagen lo es, el reverso en la página siguiente y una en blanco para las que no lo tienen si alguna lo tiene; sin foil ni reverso común). `format_deck` escribe secciones también si hay hojas. En la web cada hoja tiene su pestaña (`_sheet_groups`, `SHEET_TITLES`).
- Mazos mixtos: una línea `[mtg]` / `[lorcana]` / `[local]` / `[pokemon]` / `[villainous]` fija `DeckCard.tcg` de las líneas siguientes (sin sección → `None` = estrategia del mazo). `Exporter(strategy_factory=...)` crea una vez la estrategia de cada otro juego (`_strategy_for`); `prefetch` se llama por juego; las imágenes de otro juego llevan prefijo `<tcg>_` (`_game_key`). `format_deck(cards, default_tcg)` solo escribe secciones si alguna carta no es del juego por defecto. `main` valida las secciones (desconocida → código 2) y la web también (`_check_games`).
- Arte propio `[file:<fichero>]` (cualquier juego y cara): el exporter lo copia con la estrategia `local` (carpeta `--local-dir`), sin `pin_art`; el reverso automático se pide con `art=None` (`_strategy_art`). La web lo crea al subir una imagen o pegar una URL (`_save_custom_image`: guarda los bytes tal cual con un hash en el nombre) en el diálogo de arte o en «➕ Añadir cartas» (aquí, varias a la vez: ficheros múltiples y una URL por línea, `_custom_image_sources`). «✂️ Dividir una hoja» (`_render_sheet_splitter`, sin `st.form` para que la vista previa `_sheet_preview` se redibuje) corta una hoja en filas × columnas (+ margen y separación en px, `_sheet_cells` / `_split_sheet`, PNG sin pérdida) y añade cada celda no descartada como `<nombre base> <nº de celda>` con `_custom_card`.
- Diálogo de arte (`_open_art_dialog(index, back)` → `_art_dialog`): «Cara» elige anverso o reverso (siempre disponible, para artes de los juegos e imágenes propias) y «Carta» / «Juego» buscan los artes de cualquier otra carta. `_choose_source_art` pone la elegida en esa cara; si es de otro juego la guarda como `[file:...]`, porque las dos caras de una línea comparten `DeckCard.tcg`. Si la carta no tiene reverso explícito, `_with_art` le añade `/ <nombre> [arte]` (y quita `front_only`). «🔁 Pasar a Front / Back» sale en toda carta sin reverso: recupera el suyo (`/ -`) o abre este diálogo en «Reverso». Las claves de sus widgets llevan `art_dialog_opening` para que cada apertura empiece con los valores de la carta.
- «🔄 Rotar» (`_render_rotate` → `_rotate_face`): gira 90° el anverso o el reverso (PNG sin pérdida, `_rotated_image`) y lo guarda como `[file:...]`. Las imágenes horizontales llevan la etiqueta «↔️ horizontal» (`_is_landscape`); el PDF no rota nada por sí mismo.
- «✂️ Dividir copias» (`_render_split` → `_split_card`, solo si hay más de 1 copia): separa N copias en una entrada nueva justo después, con las mismas imágenes, para cambiarles el arte o pasarlas a foil por separado.
- «Nombre del mazo» (`_sync_deck_name`): editarlo renombra también la vista previa abierta (PDFs, zip y decklist; los PDFs ya generados se descartan). Subir otro fichero cambia el nombre por defecto pero no renombra el mazo abierto.
- Web sin decklist: «➕ Empezar sin decklist» (`_start_empty_deck`) abre una vista previa vacía con «➕ Añadir cartas» desplegado (se escribe `session_state["add-cards-expander"]`; no se cambia su `expanded`, que forma parte de su identidad y lo reiniciaría).
- Arranque: `python src/main.py ...` o `python -m src.main ...`. Web: `streamlit run src/app.py` o `docker compose up web` (puerto 8501).

## Flujo de una ejecución

1. `main.main()` → `_build_parser()` lee `--input --tcg --output --local-dir -v` y configura el logging.
2. `parser.parse_deck_file()` → `(deck_name = nombre del fichero, list[DeckCard])`.
3. `_make_strategy()` busca en `_STRATEGY_REGISTRY` e instancia la estrategia.
4. `Exporter(strategy, output/<tcg>).export_deck()` = `resolve_images()` + `save_decklist()` (escribe `output/<tcg>/<mazo>/<mazo>.txt` con los `[art]` fijados) + `render_pdfs()`. `resolve_images` llama primero a `strategy.prefetch(cards)` (MTG: busca de una vez en MPC los nombres de las líneas con set y los reversos DFC, y pide las imágenes con `/2/cards/` de 1000 en 1000; MPC está tras Cloudflare: 1,5 s entre peticiones, 429 → espera `Retry-After`, y los fallos nunca se cachean). `_resolve_card` llama antes a `_pin_card` → `strategy.pin_art` / `pin_back` (MTG: `pin_art` fija como `[mpc:<id>]` la imagen de MPC de la misma impresión —nombre `Carta [SET] {num}`, set y número iguales, la de más DPI— y si no la hay deja la línea para Scryfall; `[scryfall:<arte>]` fuerza Scryfall; `pin_back` escribe el reverso DFC de un anverso `[mpc:...]` como `/ Reverso [mpc:...]`). Una línea `/ -` (`DeckCard.front_only`) imprime solo el anverso: ni `pin_back` ni reverso automático (en la web, «📄 Solo anverso» / «🔁 Pasar a Front / Back»). `resolve_images()` es la fase de descarga (→ `list[ResolvedCard]`, incluye fallidas con `front_path=None`) y `render_pdfs()` la de render (→ lista de PDFs). La web llama a las dos fases por separado. `resolve_images` → `_resolve_card` → `_fetch_single_image` (clave `_image_key(name, art)`, recortada a `MAX_IMAGE_KEY_LENGTH` con un hash por el límite de 260 caracteres de las rutas de Windows; si el `.png` existe no se vuelve a pedir) → `strategy.fetch_card_image`. Sin reverso explícito → `_fetch_automatic_back` → `strategy.fetch_card_back_image`.
5. `render_pdfs` separa normales/foil y una cara/dos caras → `_build_pdf` / `_emit_dual_pdfs` (`_build_front_pages`, `_build_back_pages` con columnas en espejo, `_card_ops` (si la imagen trae sangrado propio —MPC, ~3 mm, lo detecta `_source_bleed_mm` por la proporción— se recorta a la zona de carta y usa su sangrado real; si no, sangrado en espejo con recortes), `_crop_mark_ops`, `PdfWriter`). Sin `target_dpi` (por defecto, `--dpi` en la CLI) cada imagen se incrusta una vez sin reescalar: JPEG byte a byte, PNG vía `IDAT` + predictor; con `target_dpi` se reescala y se guarda como JPEG de calidad 95.
6. PDFs: `<mazo>.pdf`, `foil_<mazo>.pdf`, `front_/back_<mazo>.pdf`, `foil_front_/foil_back_<mazo>.pdf`.
   Reverso común: `Exporter(default_back=Path)` (CLI `--card-back`, web «🂠 Reverso común» en la barra lateral, que guarda la imagen en la carpeta local con `_save_custom_image`) pone esa imagen detrás de toda carta sin reverso propio (`_back_of`): todo va a `front_/back_`. Las cartas con reverso (aunque falle su descarga) lo conservan y las `/ -` siguen a una cara. Solo afecta al render: las pestañas de la vista previa no cambian.
   Reversos en el mismo PDF: `Exporter(merge_faces=True)` (CLI `--merge-faces`, web «📑 Reversos en el mismo PDF», leída de `session_state["merge-faces"]`) mete los anversos de las cartas Front / Back en `<mazo>.pdf` / `foil_<mazo>.pdf` (dobles primero, luego las de una cara) en vez de `front_…`, y `back_<mazo>.pdf` lleva solo los reversos en sus huecos espejados (en blanco el resto; sin páginas finales vacías) para imprimir y dar la vuelta a la hoja. Solo afecta al render.
   Con `Exporter(foil_tone=ToneAdjustment(...))` (`src/pdf.py`; CLI `--foil-lighten` / `--foil-exposure|shadows|opacity` en %, web «✨ Aclarar foils») todas las imágenes de los PDFs foil (reversos incluidos) pasan por una curva (exposición → levantar sombras `+s·(1-v)^4`, máx. 0,24 → opacidad sobre blanco) y se reescriben como PNG sin pérdida (JPEG si hay `target_dpi`).
7. Código de salida: 0 bien, 1 fallo al exportar, 2 fallo al leer el mazo o la estrategia.

## Convenciones

- Cabecera: docstring del módulo y `from __future__ import annotations`.
- Importaciones: estándar → terceros → locales. Relativas dentro del paquete (`from .base import ...`); solo `main.py` usa `src.`.
- Logging: `logger = logging.getLogger(__name__)`, argumentos estilo `%`. `debug` para fallbacks, `warning` para fallos recuperables, `error` solo en `main`.
- Nombres: clases `XxxStrategy` con `name = "xxx"`; constantes en MAYÚSCULAS (`BASE_URL`, `DEFAULT_TIMEOUT`, `DEFAULT_IMAGES_DIR`); métodos privados `_resolve_*`, `_lookup_*`, `_scrape_*`, `_download_image`; helpers de módulo privados (`_normalize`, `_slugify`).
- Clases divididas con comentarios separadores `# --- Public API / Resolution helpers / ... ---`.
- Tipado moderno (`str | None`, `list[...]`) y docstrings estilo Google (Args/Returns).
- Errores:
  - Las estrategias nunca lanzan: capturan `requests.RequestException`, `OSError` y errores JSON, lo registran y devuelven `False`/`None`.
  - El parser lanza `ValueError` incluyendo `raw_line!r`.
  - El exporter lanza `RuntimeError` si no hay nada que renderizar.
  - `main` captura todo y lo traduce a código de salida.
- Cada estrategia encadena fuentes: principal → respaldo.
- MTG: el número de colección se valida contra el nombre oficial, las caras y el `flavor_name` (nombres alternativos de Secret Lair / Universes Beyond, p. ej. `Chaos Emerald (SLD) 7037` = Lotus Petal).
- Las estrategias que no soportan `[art]` llaman primero a `warn_unsupported_art(card_name, art)`.

## Tests

- Ejecutar: `pip install -r requirements-dev.txt` y `python -m pytest`.
- UI web: `streamlit.testing.v1.AppTest` con la estrategia `local` y `tests/fixtures/images` (sin red). Las cartas de otro juego se sirven sin red con `_resolve_local_deck(..., lorcana=FakeStrategy())` (rellena `session_state["extra_strategies"]`); las pruebas de imágenes propias usan una copia de las imágenes en `tmp_path` (`images_dir=`) porque se escribe en ella.
- CLI: `tests/test_main.py` (mazo `[local]` dentro de otro juego, sin red).
- Streamlit reejecuta `app.py` en cada interacción: lo que se guarde en `session_state` y se compare debe ser por valor (tuplas/modelos de `src.models`), no clases definidas en `app.py`. En `AppTest` las pestañas ocultas no se pintan: cambiar con `session_state["preview-tab"]`.
- Sin red: cada test sustituye `strategy._session` por `FakeSession({subcadena_url: FakeResponse})`; la primera ruta contenida en `url?k=v` gana y el resto devuelve 404.
- Los mocks usan solo ficheros estáticos de `tests/fixtures/` (nunca `input/`): mazos en `decks/`, imágenes locales en `images/` y respuestas HTTP en `responses/`, cargadas con `deck()`, `response_text()`, `response_json()` e `image_response()`.
- PDFs: las fixtures son de 63x88 px, así que el modo original ya es rápido (`target_dpi=50` sigue sirviendo para probar el reescalado); `FakeStrategy` copia `card.png`/`card_back.png` y simula fallos (`known`) y reversos automáticos (`backs`).
- MTG: usar `MTGStrategy(min_request_interval=0, mpc_min_request_interval=0)` para evitar la espera entre peticiones (Scryfall y MPC).
- Lorcana se prueba con `api_url=LORCANAJSON_JSON_URL`; la ruta del zip no está cubierta.
- Villainous: fixtures reales de Dr. Doofenshmirtz (`villainous_doofenshmirtz.json` = `action=parse`, `villainous_imageinfo.json` = `prop=imageinfo`), rutas `action=parse` / `prop=imageinfo` / `static.wikia.nocookie.net`.

## Añadir una estrategia nueva (p. ej. módulo de enlaces / URLs)

- Crear `src/strategies/<nombre>.py` con `XxxStrategy(TCGStrategy)`, `name = "xxx"`, `requests.Session`, y `fetch_card_image` que devuelva `bool` sin lanzar excepciones.
- Registrar en `src/strategies/__init__.py` (import + `__all__`).
- Registrar en `src/main.py`: `choices` de `--tcg`, `_STRATEGY_REGISTRY` y `_make_strategy` si necesita argumentos.
- Para URLs, revisar:
  - `src/parser.py`: la `/` se interpreta como separador anverso/reverso y rompería las URLs (exceptuar `://` o cambiar el formato de entrada).
  - `_sanitize_filename` en `src/exporter.py`: con URLs genera nombres muy largos (considerar un hash).
- Añadir `tests/test_<nombre>.py` con sus respuestas simuladas en `tests/fixtures/responses/` y un mazo en `tests/fixtures/decks/`.
- Opcional: README y un mazo de ejemplo en `input/<nombre>/`.
