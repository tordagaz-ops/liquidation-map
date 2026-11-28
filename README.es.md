# liquidation-map

Clústeres de liquidación estimados para los perpetuos USD-M de Binance, junto con el posicionamiento medido que hay detrás — todo en un solo servidor y sin clave de API.

**Documentación:** [English](README.md) · [Español](README.es.md) · [Русский](README.ru.md)

Binance dejó de publicar órdenes forzadas. `/fapi/v1/allForceOrders` responde **404**, y los escalones reales de margen que hay detrás de `/fapi/v1/leverageBracket` responden **401** sin una petición firmada. Cualquier «mapa de liquidaciones» que hoy te muestre cifras exactas o te está vendiendo un archivo histórico o se está inventando los niveles. Este servidor no hace ninguna de las dos cosas: toma el interés abierto y el historial de precios que la bolsa *sí* sigue publicando, deduce qué lado se abrió en cada intervalo y coloca esas entradas en los escalones de apalancamiento que le pidas — devolviendo `kind: "estimate"` y la parte del flujo que realmente pudo atribuir, para que veas cuánto del mapa está modelado y cuánto está medido.

## El problema para el que existe este servidor

La bolsa publica dos cosas que importan, y ninguna es una liquidación:

| Lo que publica Binance | Lo que te dice | Lo que no te dice |
| --- | --- | --- |
| `/futures/data/openInterestHist` | el nocional total abierto por intervalo, todas las cuentas juntas | quién está largo, quién corto, a qué precio entró |
| `/fapi/v1/klines` | el precio negociado de ese mismo intervalo | nada sobre el margen |

Con esas dos series, alineadas intervalo a intervalo, se puede recuperar la *dirección* del cambio: si el interés abierto sube mientras el precio sube, se están abriendo largos; si el interés sube mientras el precio baja, se están abriendo cortos. Esas entradas se colocan después en el precio al que una posición de ese apalancamiento se quedaría sin margen. Es un modelo con dos supuestos declarados por adelantado — un precio de entrada por intervalo y un margen de mantenimiento para todas las posiciones — y el servidor repite ambos en el campo `method` de cada respuesta.

La segunda mitad del servidor responde a otra pregunta, y esa sí está medida: ¿está la gente que ya tiene posición apiñada en un lado? Las ratios de cuentas, de los mejores operadores, de sus posiciones y el flujo de takers se publican y están todos aquí.

```
  /futures/data/openInterestHist          /fapi/v1/klines
        │  nocional por hora                    │  VWAP por hora
        └──────────────┬───────────────────────┘
                       │  unidos por la hora de apertura del intervalo
                       ▼
        ┌──────────────────────────────────────────────┐
        │  OI sube + precio sube    ->  long abierto   │
        │  OI sube + precio baja    ->  short abierto  │
        │  OI baja + precio sube    ->  short cerrado  │
        │  OI baja + precio baja    ->  long cerrado   │
        │  intervalo más nuevo      ->  aún formándose │
        └───────────────────────┬──────────────────────┘
                                ▼
        ┌──────────────────────────────────────────────┐
        │  entrada x (1 - (1 - mmr) / apalancamiento)  │
        │  mmr = 0.004, un solo escalón, declarado     │
        └───────────────────────┬──────────────────────┘
                                ▼
        niveles por debajo de la marca (largos) y por encima
        (cortos), dentro de la banda pedida, los más pesados primero
```

## Las cuatro herramientas

| Herramienta | Qué devuelve | Valores por defecto |
| --- | --- | --- |
| `liquidation_map` | Niveles estimados por escalón de apalancamiento, el más cercano de cada lado, el «imán» más pesado, la parte del flujo atribuible y las siete frases del método | `leverage="10,25,50,100"`, `period="1h"`, `limit=200`, `band_pct=15`, `cluster_pct=0.25`, `mmr=0.004` |
| `open_interest_history` | Cada intervalo con su etiqueta de flujo, el cambio de nocional y de precio en 24 h, y el reparto del flujo | `period="1h"`, `limit=100` |
| `positioning` | Fondeo (actual, próximo cobro, los tres últimos), base, tres ratios largo/corto con su media y su percentil, flujo de takers y un veredicto de apiñamiento con sus entradas | `period="1h"`, `limit=100` |
| `list_symbols` | Qué contratos existen, ordenados por volumen o por cambio en 24 h, con filtro de texto | `sort="volume"`, `limit=25` |

## Instalación y ejecución

```bash
pip install -e .
python -m mcp_liquidation_map          # stdio, lo predeterminado
MCP_TRANSPORT=sse python -m mcp_liquidation_map
```

```json
{
  "mcpServers": {
    "liquidation-map": {
      "command": "python",
      "args": ["-m", "mcp_liquidation_map"],
      "env": { "MCP_LOCALE": "es" }
    }
  }
}
```

`MCP_LOCALE` acepta `en`, `es` o `ru`. Cambia cada frase, descripción y nota; nunca cambia un número, el nombre de un símbolo ni el código de un intervalo.


## Desplegar en Render (gratis)

El repositorio incluye un Blueprint `render.yaml`, así que el servidor funciona en
una URL HTTPS pública sin clave de API, sin tarjeta y sin Docker.

1. Abre el panel de Render y pulsa **New -> Blueprint**
   (<https://dashboard.render.com/blueprints>).
2. Conecta GitHub y da a Render acceso a este repositorio.
3. Selecciona el repositorio y pulsa **Apply**. Render lee `render.yaml`:
   compila con `pip install .`, arranca con `python -m mcp_liquidation_map` y comprueba
   `/health`.
4. Cuando termine la primera compilación (2-4 minutos), abre la URL que muestra
   Render: `https://liquidation-map.onrender.com`.

Esa página es la vista humana del servidor: enumera todas las herramientas. El
punto de entrada MCP es `https://liquidation-map.onrender.com/mcp` (Streamable HTTP), y una
entrada de cliente queda así:

```json
{"mcpServers": {"liquidation-map": {"url": "https://liquidation-map.onrender.com/mcp"}}}
```

`curl https://liquidation-map.onrender.com/health` responde con el número de herramientas, la
forma más rápida de comprobar que el despliegue está vivo.

Notas del plan gratuito: la instancia se duerme tras 15 minutos sin tráfico, así que
la siguiente petición tarda unos 50 segundos; 512 MB son suficientes. Si cambias el
nombre del servicio o añades un dominio, actualiza también `MCP_PUBLIC_HOST` en
`render.yaml`, o la comprobación de Host responderá `421`.

## Qué devuelve una llamada

```json
{
  "status": "ok",
  "kind": "estimate",
  "symbol": "BTCUSDT",
  "mark_price": 60680.0,
  "leverage_tiers": [10, 25, 50, 100],
  "window": {
    "interval": "1h", "buckets": 200, "mmr": 0.004,
    "from": "2026-11-18T11:00:00+00:00", "to": "2026-11-26T18:00:00+00:00"
  },
  "coverage": {
    "attributed_usd": 2630404758.25,
    "total_flow_usd": 5934488573.42,
    "unclear_flow_usd": 719395866.06,
    "attributed_share": 0.4432,
    "buckets_used": 60,
    "buckets_read": 200,
    "crossed": 18
  },
  "clusters": [
    {"price": 54824.07206, "side": "long", "leverage": 10,
     "notional_usd": 311916605.63, "entries": 7, "distance_pct": -9.651, "crossed": false}
  ],
  "totals": {
    "levels": 93,
    "long_usd": 6248985997.95, "short_usd": 2468940440.18,
    "long_share": 0.7168, "overhang": 2.531,
    "nearest_long":  {"price": 60590.64311, "side": "long", "leverage": 100, "distance_pct": -0.147,
                      "notional_usd": 35623197.56, "entries": 1, "crossed": false},
    "nearest_short": {"price": 60730.63318, "side": "short", "leverage": 25, "distance_pct": 0.083,
                      "notional_usd": 55682118.8, "entries": 1, "crossed": false},
    "magnet": {"price": 60282.12383, "side": "long", "leverage": 100, "distance_pct": -0.656,
               "notional_usd": 311916605.63, "entries": 7, "crossed": false, "weight": 269895093.0}
  },
  "summary_line": "BTCUSDT en 60680: 93 niveles dentro del 15% — lado long 6.25B, lado short 2.47B; long más cercano 60590.6 (-0.147%), short más cercano 60730.6 (+0.083%)",
  "method": ["...siete frases, en el idioma pedido..."],
  "notes": [
    "Una estimación construida con historial de interés abierto y de precio, no una lista de liquidaciones confirmadas por la plataforma.",
    "18 niveles estimados ya habían sido atravesados por el precio de marca y quedan fuera: esas posiciones ya no existen y su margen tampoco."
  ]
}
```

`open_interest_history` responde intervalo a intervalo — las dos últimas horas cerradas y la que se está formando, tal cual de una llamada real:

```json
{
  "status": "ok",
  "points": [
    {"at": "2026-11-26T16:00:00+00:00", "price": 60565.65043, "open_interest_usd": 5940629411.79,
     "delta_usd": 38988163.41, "change_pct": 0.661, "flow": "long_added",
     "flow_note": "se abrieron longs"},
    {"at": "2026-11-26T17:00:00+00:00", "price": 60504.33015, "open_interest_usd": 5922167494.99,
     "delta_usd": -18461916.8, "change_pct": -0.311, "flow": "long_closed",
     "flow_note": "se cerraron longs"},
    {"at": "2026-11-26T18:00:00+00:00", "price": 60605.71231, "open_interest_usd": 5940757134.95,
     "delta_usd": 18589639.95, "change_pct": 0.314, "flow": "forming",
     "flow_note": "aún en curso"}
  ],
  "summary": {
    "first_usd": 5725130095.85, "last_usd": 5940757134.95,
    "change_usd": 215627039.09, "change_pct": 3.766,
    "peak_usd": 5940757134.95, "trough_usd": 5572002541.88,
    "price_change_pct": -0.446,
    "flow": {"attributed_usd": 1167875639.13, "total_flow_usd": 2370854286.63,
             "unclear_flow_usd": 336436587.64, "attributed_share": 0.4926, "buckets_used": 31}
  },
  "summary_line": "BTCUSDT 1h: interés abierto de 5.73B a 5.94B (+3.77%, 215.63M) mientras el precio se movió -0.45% en 100 intervalos"
}
```

`positioning` es la mitad medida:

```json
{
  "status": "ok",
  "funding": {"rate_pct": 0.01, "next_in_minutes": 313,
              "history": [{"at": "2026-11-26T16:00:00+00:00", "rate_pct": 0.0045}]},
  "basis": {"rate_pct": -0.05, "index_price": 60533.27848},
  "ratios": {
    "accounts":      {"now": 2.3659, "average": 2.5163, "percentile": 25.0, "long_share": 0.7029},
    "top_accounts":  {"now": 2.8168, "average": 2.903,  "percentile": 28.0, "long_share": 0.738},
    "top_positions": {"now": 1.9289, "average": 1.7663, "percentile": 96.0, "long_share": 0.6586}
  },
  "taker": {"now": 1.0816, "average": 1.0145, "percentile": 75.0, "buy_share": 0.5196},
  "crowding": {
    "verdict": "balanced", "verdict_note": "el posicionamiento está equilibrado",
    "score": 0.46, "confidence": "low", "confidence_note": "confianza baja",
    "signals": [
      "cuentas 2.3659 frente a 2.5163 de media (-5.98%)",
      "mejores operadores 2.8168 frente a 2.9030 de media (-2.97%)",
      "mejores posiciones 1.9289 frente a 1.7663 de media (+9.20%)",
      "taker compra/venta 1.0816 frente a 1.0145 de media (+6.61%)"
    ]
  }
}
```

Lee ese último bloque como una frase: las carteras están 2.37 a favor del largo por cada corto, lo que está *por debajo* de su media de 100 horas (percentil 25), mientras que el nocional de las posiciones de los mejores operadores es 1.93 y está en el percentil 96. La multitud no se está inclinando; el dinero sí. Una única «ratio largo/corto» mezclada ocultaría justo eso.

## Cómo se construye la estimación

1. **Alineación.** Los intervalos de interés abierto traen `timestamp`; las velas traen hora de apertura. Se unen por ese número, nunca por posición, y un intervalo sin vela correspondiente se informa como `unclear` en lugar de recibir un precio inventado.
2. **Atribución.** El `ΔOI` frente a un movimiento de precio de al menos 0.05% decide el lado; un flujo por debajo del 0.2% del nocional medio de la ventana se informa como sin cambio. Con signo, los cuatro casos son las cuatro etiquetas de flujo.
3. **El intervalo en formación.** El más nuevo tiene el interés abierto y el volumen incompletos. Se etiqueta `forming` y no cuenta ni en el numerador ni en el denominador de la cobertura.
4. **El precio de liquidación.** Para un largo, `entrada × (1 − (1 − mmr) / apalancamiento)`; para un corto, el espejo. Con `mmr = 0.004` un largo a 10x queda 9.96% por debajo de su entrada y uno a 100x, 0.996%.
5. **Agrupación.** Entradas del mismo lado y mismo apalancamiento cuyos niveles están a menos de `cluster_pct` se funden, de modo que siete horas de acumulación gradual se leen como un nivel con `entries: 7`.
6. **Niveles atravesados.** Un nivel largo por encima de la marca, o uno corto por debajo, ya se tocó: esas posiciones no existen. Se cuentan en `coverage.crossed` y quedan fuera de los totales.
7. **Cobertura.** `attributed_share` es la fracción de todo el flujo de interés abierto que el modelo pudo nombrar. En la ventana medida abajo es 0.4432 — el 56.7% restante fue cierre, plano o demasiado pequeño para firmarlo, y no se inventó ningún nivel para él.

**Los niveles no se suman.** Las mismas entradas aparecen una vez por escalón de apalancamiento, porque cada escalón es un supuesto distinto sobre el mismo dinero. Sumar el lado largo entre escalones lo infla; `long_usd` en esta respuesta (6.25B) es mayor que el propio interés abierto (5.94B) exactamente por eso.

## Medido, no prometido

Todas las cifras siguientes las produjo `measure_liq.py` contra Binance en vivo el **2026-11-26T18:46:27Z**, BTCUSDT, intervalos de 1h, ventana de 200 intervalos.

| Endpoint | Estado sin clave |
| --- | --- |
| `/futures/data/openInterestHist` | 200 |
| `/fapi/v1/klines` | 200 |
| `/futures/data/globalLongShortAccountRatio` | 200 |
| `/futures/data/topLongShortAccountRatio` | 200 |
| `/futures/data/topLongShortPositionRatio` | 200 |
| `/futures/data/takerlongshortRatio` | 200 |
| `/futures/data/basis` | 200 |
| `/fapi/v1/premiumIndex` | 200 |
| `/fapi/v1/fundingRate` | 200 |
| `/fapi/v1/ticker/24hr` | 200 |
| `/fapi/v1/allForceOrders` | **404** — la página ya no existe |
| `/fapi/v1/leverageBracket` | **401** — `{"code":-2014,"msg":"API-key format invalid."}` |

Latencia, un proceso nuevo por llamada y después una segunda llamada en el mismo proceso:

| Herramienta | Frío (mediana de 3) | Caliente | Peticiones | Descargado | Respuesta |
| --- | --- | --- | --- | --- | --- |
| `liquidation_map` | 1053.4 ms | 5.3 ms | 4 | 269.3 KB | 21 104 caracteres |
| `open_interest_history` | 717.1 ms | 3.9 ms | 3 | 238.4 KB | 25 111 caracteres |
| `positioning` | 772.5 ms | 2.3 ms | 8 | 258.7 KB | 1 858 caracteres |
| `list_symbols` | 662.8 ms | 5.7 ms | 2 | 503.2 KB | 5 638 caracteres |

El número en frío es red, no aritmética: las ocho lecturas de `positioning` se lanzan a la vez, y en caliente la respuesta sale de la caché en 2.3 ms. `exchangeInfo` pesa 1.1 MB y no la descarga ninguna de estas cuatro — solo `list_symbols` y el respaldo de símbolo desconocido la necesitan.

El mapa de BTCUSDT en ese momento:

| Dato | Valor |
| --- | --- |
| Precio de marca | 60 680.0 |
| Niveles dentro de una banda del 15% | 93 |
| Niveles ya atravesados, excluidos | 18 |
| Intervalos leídos / intervalos que nombraron un lado | 200 / 60 |
| Parte del flujo atribuida | 44.32% (2.63B de 5.93B) |
| Lado largo / lado corto | 6.25B / 2.47B (exceso 2.531) |
| Long más cercano | 60 590.64311 — a 0.147%, 35.62M, 100x |
| Short más cercano | 60 730.63318 — a 0.083%, 55.68M, 25x |
| Nivel único más pesado (imán) | 60 282.12383 — a 0.656%, 311.92M, 7 entradas, 100x |

El mismo servidor con otras entradas:

| Llamada | Resultado |
| --- | --- |
| `open_interest_history(BTCUSDT, 1h, 100)` | 5.73B → 5.94B (+3.766%, +215.63M) mientras el precio cayó 0.446%; 49.26% del flujo atribuido en 31 intervalos |
| `positioning(BTCUSDT, 1h, 100)` | fondeo +0.01% con 313 minutos hasta el próximo cobro y 0.00797 / 0.00849 / 0.0045 registrados; base −0.05% sobre un índice de 60 533.27848; veredicto `balanced`, puntuación 0.46, confianza `low` |
| `liquidation_map(SOLUSDT)` | 72 niveles, 19 atravesados, 42.31% de cobertura, marca 71.3734, long más cercano 71.2828 (−0.127%), short más cercano 71.4963 (+0.172%) |
| `liquidation_map(BTCUSDT, 4h, 60, cinco escalones, banda del 25%)` | 74 niveles de 60 intervalos, 40.62% de cobertura, long más cercano −0.182%, short más cercano +0.738% |
| `list_symbols(limit=25)` | 767 perpetuos USDT conocidos; los mayores por volumen: BTCUSDT, ETHUSDT, SOXLUSDT, XAUUSDT, ZECUSDT |

## Cuando el mapa viene vacío

Una lista `clusters` vacía no es un error. Significa una de tres cosas, y la respuesta dice cuál:

- en la ventana no se abrió nada (`coverage.buckets_used` es 0),
- todo lo que se abrió está más lejos que `band_pct` del precio de marca,
- todos los niveles encontrados ya habían sido atravesados por el precio.

La matriz `notes` trae la frase, en el idioma pedido.

## Lo que se niega a afirmar

- **No son liquidaciones de la bolsa.** Ese flujo público ya no existe en Binance. `kind` es `estimate` y el método se repite en cada respuesta del mapa.
- **No son los escalones reales de margen.** El primer escalón usa `mmr = 0.004`. Existen escalones superiores y están detrás de una petición firmada; una posición lo bastante grande para caer en uno se liquidará algo antes de lo modelado.
- **No es margen cruzado.** Una posición aislada por entrada, sin garantía compartida ni pares cubiertos.
- **No es un precio de entrada.** Se supone que las entradas de cada intervalo ocurrieron a su VWAP negociado. Una posición abierta y cerrada dentro del mismo intervalo es invisible.
- **Sin claves, sin órdenes.** El servidor nunca firma una petición ni envía una que cambie algo.
- **No es una señal.** Dice dónde está la gasolina y quién está apiñado; no dice cuál será la próxima vela.

## Idiomas

Una frase, tres catálogos, los mismos números:

```
en  long side 6.25B, short side 2.47B; nearest long 60590.6 (-0.147%), nearest short 60730.6 (+0.083%)
es  lado long 6.25B, lado short 2.47B; long más cercano 60590.6 (-0.147%), short más cercano 60730.6 (+0.083%)
ru  лонги 6.25B, шорты 2.47B; ближайший лонг 60590.6 (-0.147%), ближайший шорт 60730.6 (+0.083%)
```

El catálogo se comprueba automáticamente: cada clave que el código puede renderizar existe en los tres idiomas, con los mismos marcadores, y ninguna frase española o rusa queda idéntica a la inglesa.

## Pruebas

```bash
pytest              # 115 pruebas sin red: aritmética, herramientas sobre una bolsa falsa, el cable stdio
pytest -m live      # 7 pruebas contra Binance de verdad
```

Las capas sin red no necesitan conexión: la bolsa falsa guarda series de interés abierto y de precio construidas a mano, así que un fallo apunta al modelo y no a un nombre de campo que cambió arriba.

## Gratis, y se agradecen las donaciones

Este servidor es gratuito: todas las herramientas se pueden llamar sin pago, sin
registro y sin clave de API. Si te ahorra tiempo o dinero, puedes enviar una
donación -- llega directamente al desarrollador, sin plataforma de por medio.

| Red | Activo | Dirección |
| --- | --- | --- |
| Base | USDC / ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |
| Ethereum | ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |

Nada en el código depende de las donaciones: sin telemetría, sin comprobación de
licencia, sin demo que caduque. Todo el código está bajo licencia MIT.

## Licencia

MIT.
