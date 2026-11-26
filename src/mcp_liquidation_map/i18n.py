"""Every string a caller can read, in three languages, with English as the default.

The three catalogues are kept in one place so a missing translation is a test
failure rather than a silent fallback in production: the i18n check asserts that
the key sets are identical, so a key added to ``en`` and forgotten in ``ru``
cannot ship.
"""

from __future__ import annotations

import os
from typing import Any, Iterable

__all__ = ["DEFAULT_LOCALE", "SUPPORTED_LOCALES", "Locale", "detect_locale", "MESSAGES"]

DEFAULT_LOCALE = "en"
SUPPORTED_LOCALES = ("en", "es", "ru")


def _catalogue() -> dict[str, dict[str, str]]:
    en = {
        "server.instructions": (
            "Read-only map of where leveraged positions on Binance USD-M perpetuals would be "
            "closed out. Binance stopped publishing forced orders, so this server does not "
            "pretend to know them: it reads the public open-interest and price series, decides "
            "from their joint move which side opened in each interval, and computes the price at "
            "which those entries would be liquidated at standard leverage tiers. Every payload "
            "says estimate and carries the assumptions it used. Positioning (long/short ratios, "
            "taker flow, funding) is measured, not estimated, and is returned separately. "
            "Nothing here places an order, signs anything, or needs an API key."
        ),
        # -- arguments -----------------------------------------------------
        "param.symbol": (
            "Perpetual symbol: BTCUSDT, btc/usdt or just btc — a bare base is completed with "
            "USDT, which is how the exchange names most of its contracts."
        ),
        "param.leverage": (
            "Leverage tiers to place in the ladder, for example 10,25,50,100. Each one is a "
            "separate row because each one lands at a different distance from the entry."
        ),
        "param.period": (
            "Interval of the series: 5m, 15m, 30m, 1h, 2h, 4h, 6h, 12h or 1d. Shorter "
            "intervals see more noise, longer ones see more of the position."
        ),
        "param.limit": (
            "How many intervals to read, oldest first and newest last. The upstream refuses "
            "more than 500, and its history only goes back 30 days."
        ),
        "param.band_pct": (
            "Keep only levels within this percentage of the mark price. A liquidation estimate "
            "fifteen percent away is already a different market."
        ),
        "param.cluster_pct": (
            "Merge levels closer together than this percentage into one. Without it every "
            "interval becomes its own row and the map is noise."
        ),
        "param.mmr": (
            "Maintenance margin ratio used in the liquidation formula, 0.004 by default. The "
            "exchange's real bracket table needs a signed request, so the smallest tier is "
            "assumed and larger positions are therefore slightly understated."
        ),
        "param.query": (
            "Part of a symbol or of a base asset, case-insensitive. Empty lists the busiest "
            "markets first."
        ),
        "param.sort": "Order of the listing: volume, change, price or symbol.",
        # -- tools ---------------------------------------------------------
        "tool.liquidation_map.description": (
            "Estimated liquidation clusters for one perpetual: which price levels would close "
            "out the positions opened in the window, how much notional sits at each, and how far "
            "they are from the mark price. Returns kind=estimate with its assumptions attached."
        ),
        "tool.positioning.description": (
            "Who is crowded, measured rather than estimated: long/short ratios by accounts, by "
            "top traders and by top positions, taker buy/sell flow, funding rate and basis."
        ),
        "tool.open_interest_history.description": (
            "The open-interest series the map is built from, interval by interval, with the "
            "flow attributed to the side that opened it."
        ),
        "tool.list_symbols.description": (
            "Search the tradable USD-M perpetuals, with mark price, 24h move, quote volume and "
            "trade count, so a symbol can be found before it is mapped."
        ),
        # -- values --------------------------------------------------------
        "side.long": "long",
        "side.short": "short",
        "flow.long_added": "longs added",
        "flow.short_added": "shorts added",
        "flow.long_closed": "longs closed",
        "flow.short_closed": "shorts closed",
        "flow.unclear": "direction unclear",
        "flow.flat": "no change",
        "flow.forming": "still forming",
        "verdict.longs_crowded": "longs are crowded",
        "verdict.shorts_crowded": "shorts are crowded",
        "verdict.balanced": "positioning is balanced",
        "confidence.high": "high confidence",
        "confidence.medium": "medium confidence",
        "confidence.low": "low confidence",
        # -- sentences -----------------------------------------------------
        "crowd.signal.accounts": (
            "accounts {now} against {average} on average ({tilt}%)"
        ),
        "crowd.signal.top_traders": (
            "top traders {now} against {average} on average ({tilt}%)"
        ),
        "crowd.signal.top_positions": (
            "top positions {now} against {average} on average ({tilt}%)"
        ),
        "crowd.signal.taker": (
            "taker buy/sell {now} against {average} on average ({tilt}%)"
        ),
        "msg.map_summary": (
            "{symbol} at {mark}: {levels} levels within {band}% — long side {long}, short side "
            "{short}; nearest long {long_price} ({long_distance}%), nearest short {short_price} "
            "({short_distance}%)"
        ),
        "msg.oi_summary": (
            "{symbol} {period}: open interest {first} to {last} ({change}%, {change_usd}) while "
            "price moved {price_change}% over {buckets} intervals"
        ),
        "msg.pos_summary": (
            "{symbol}: {verdict} ({score}), funding {funding}%, taker {taker}"
        ),
        # -- method, attached to every estimate ----------------------------
        "method.attribute": (
            "Rising open interest with rising price is read as longs opening, rising interest "
            "with falling price as shorts opening; a fall in interest is a close, not a "
            "liquidation, and is not mapped."
        ),
        "method.liquidation": (
            "The entry of an opening interval is the volume-weighted price of that interval, and "
            "its liquidation price is entry x (1 - (1 - mmr) / leverage) for a long and the mirror "
            "of that for a short."
        ),
        "method.mmr": (
            "Maintenance margin is {mmr}% — the smallest exchange tier. Larger positions use "
            "bigger tiers, so their real liquidation prices sit slightly closer to the entry than "
            "the ones shown."
        ),
        "method.clusters": (
            "Levels closer than {cluster}% are merged, and the merged level is the notional-"
            "weighted average of the entries inside it."
        ),
        "method.coverage": (
            "{share}% of the open-interest flow could be attributed to a side; the rest is "
            "reported as unclear rather than guessed."
        ),
        "method.cross": (
            "This assumes isolated margin per position. Cross-margin accounts are liquidated by "
            "the state of the whole account, which no public endpoint reveals."
        ),
        "method.no_force_orders": (
            "Binance no longer publishes forced orders: /fapi/v1/allForceOrders answers 404. "
            "Everything here is computed from open interest, never read from a liquidation feed."
        ),
        "note.estimate": (
            "An estimate built from open-interest and price history, not a list of "
            "exchange-confirmed liquidations."
        ),
        "note.empty": (
            "No level fell inside the band: either nothing opened in this window, or everything "
            "that did is further than {band}% from the mark price."
        ),
        "note.crossed": (
            "{count} estimated levels had already been crossed by the mark price and are left "
            "out: those positions are gone, so their margin is no longer there."
        ),
        # -- errors --------------------------------------------------------
        "err.empty_symbol": "give a perpetual symbol, for example BTCUSDT",
        "err.invalid_symbol": "{value} does not look like a perpetual symbol",
        "err.invalid_mmr": "mmr must be between 0 and 0.1, got {value}",
        "err.invalid_number": "{field} must be a number, got {value}",
        "err.invalid_period": "{value} is not an interval; use one of {allowed}",
        "err.invalid_limit": "limit must be between {minimum} and {maximum}, got {value}",
        "err.invalid_leverage": (
            "leverage must be tiers between 2 and 125, for example 10,25,50,100; got {value}"
        ),
        "err.invalid_band": "band_pct must be between 0.1 and 100, got {value}",
        "err.invalid_cluster": "cluster_pct must be between 0.01 and 5, got {value}",
        "err.invalid_sort": "sort must be volume, change, price or symbol, got {value}",
        "err.unknown_symbol": (
            "There is no USD-M perpetual called {symbol}; closest matches: {near}."
        ),
        "err.no_data": "the exchange returned no data for {symbol}",
        "err.upstream": (
            "the exchange did not answer ({code}); it is public and needs no key, so this is "
            "almost always a rate limit or a network problem"
        ),
    }

    es = {
        "server.instructions": (
            "Mapa de solo lectura de dónde se cerrarían las posiciones apalancadas de los "
            "perpetuos USD-M de Binance. Binance dejó de publicar órdenes forzadas, así que este "
            "servidor no finge conocerlas: lee las series públicas de interés abierto y de "
            "precio, deduce del movimiento conjunto qué lado abrió en cada intervalo y calcula el "
            "precio al que esas entradas se liquidarían con los apalancamientos habituales. Cada "
            "respuesta dice «estimación» y lleva sus supuestos. El posicionamiento (ratios "
            "long/short, flujo taker, funding) es medición, no estimación, y se devuelve aparte. "
            "Nada aquí envía órdenes, firma nada ni necesita clave de API."
        ),
        "param.symbol": (
            "Símbolo del perpetuo: BTCUSDT, btc/usdt o simplemente btc — una base suelta se "
            "completa con USDT, que es como la plataforma nombra la mayoría de sus contratos."
        ),
        "param.leverage": (
            "Escalones de apalancamiento del mapa, por ejemplo 10,25,50,100. Cada uno es una "
            "fila distinta porque cada uno cae a una distancia diferente de la entrada."
        ),
        "param.period": (
            "Intervalo de la serie: 5m, 15m, 30m, 1h, 2h, 4h, 6h, 12h o 1d. Los cortos ven más "
            "ruido, los largos ven más de la posición."
        ),
        "param.limit": (
            "Cuántos intervalos leer, del más antiguo al más reciente. La plataforma no acepta "
            "más de 500 y su historial solo llega a 30 días."
        ),
        "param.band_pct": (
            "Conservar solo los niveles dentro de este porcentaje del precio de marca. Una "
            "estimación a un quince por ciento ya es otro mercado."
        ),
        "param.cluster_pct": (
            "Fusionar en uno los niveles más cercanos que este porcentaje. Sin eso cada "
            "intervalo es una fila y el mapa es ruido."
        ),
        "param.mmr": (
            "Margen de mantenimiento usado en la fórmula, 0,004 por defecto. La tabla real de "
            "escalones exige una petición firmada, así que se asume el tramo más bajo y las "
            "posiciones grandes quedan algo subestimadas."
        ),
        "param.query": (
            "Parte de un símbolo o de un activo base, sin distinguir mayúsculas. Vacío lista "
            "los mercados con más volumen."
        ),
        "param.sort": "Orden del listado: volume, change, price o symbol.",
        "tool.liquidation_map.description": (
            "Cúmulos estimados de liquidación para un perpetuo: qué niveles de precio cerrarían "
            "las posiciones abiertas en la ventana, cuánto nocional hay en cada uno y a qué "
            "distancia están del precio de marca. Devuelve kind=estimate con sus supuestos."
        ),
        "tool.positioning.description": (
            "Quién está agolpado, medido y no estimado: ratios long/short por cuentas, por "
            "mejores operadores y por mejores posiciones, flujo taker, tasa de funding y base."
        ),
        "tool.open_interest_history.description": (
            "La serie de interés abierto con la que se construye el mapa, intervalo a intervalo, "
            "con el flujo atribuido al lado que abrió."
        ),
        "tool.list_symbols.description": (
            "Buscar entre los perpetuos USD-M negociables, con precio de marca, variación de "
            "24 h, volumen en cotizada y número de operaciones, para encontrar el símbolo antes "
            "de mapearlo."
        ),
        "side.long": "long",
        "side.short": "short",
        "flow.long_added": "se abrieron longs",
        "flow.short_added": "se abrieron shorts",
        "flow.long_closed": "se cerraron longs",
        "flow.short_closed": "se cerraron shorts",
        "flow.unclear": "dirección poco clara",
        "flow.flat": "sin cambios",
        "flow.forming": "aún en curso",
        "verdict.longs_crowded": "los longs están agolpados",
        "verdict.shorts_crowded": "los shorts están agolpados",
        "verdict.balanced": "el posicionamiento está equilibrado",
        "confidence.high": "confianza alta",
        "confidence.medium": "confianza media",
        "confidence.low": "confianza baja",
        "crowd.signal.accounts": "cuentas {now} frente a {average} de media ({tilt}%)",
        "crowd.signal.top_traders": (
            "mejores operadores {now} frente a {average} de media ({tilt}%)"
        ),
        "crowd.signal.top_positions": (
            "mejores posiciones {now} frente a {average} de media ({tilt}%)"
        ),
        "crowd.signal.taker": "taker compra/venta {now} frente a {average} de media ({tilt}%)",
        "msg.map_summary": (
            "{symbol} en {mark}: {levels} niveles dentro del {band}% — lado long {long}, lado "
            "short {short}; long más cercano {long_price} ({long_distance}%), short más cercano "
            "{short_price} ({short_distance}%)"
        ),
        "msg.oi_summary": (
            "{symbol} {period}: interés abierto de {first} a {last} ({change}%, {change_usd}) "
            "mientras el precio se movió {price_change}% en {buckets} intervalos"
        ),
        "msg.pos_summary": (
            "{symbol}: {verdict} ({score}), fondeo {funding}%, takers {taker}"
        ),
        "method.attribute": (
            "Interés abierto que sube con precio que sube se lee como longs abriendo; interés "
            "que sube con precio que baja, como shorts abriendo. Una caída del interés es un "
            "cierre, no una liquidación, y no se mapea."
        ),
        "method.liquidation": (
            "La entrada de un intervalo de apertura es el precio medio ponderado por volumen de "
            "ese intervalo, y su precio de liquidación es entrada x (1 - (1 - mmr) / "
            "apalancamiento) para un long, y el espejo para un short."
        ),
        "method.mmr": (
            "El margen de mantenimiento es {mmr}% — el tramo más bajo. Las posiciones grandes usan "
            "tramos mayores, así que sus liquidaciones reales quedan algo más cerca de la entrada "
            "que las mostradas."
        ),
        "method.clusters": (
            "Los niveles más cercanos que {cluster}% se fusionan, y el nivel fusionado es la "
            "media ponderada por nocional de las entradas que contiene."
        ),
        "method.coverage": (
            "Se pudo atribuir a un lado el {share}% del flujo de interés abierto; el resto se "
            "informa como poco claro en lugar de adivinarse."
        ),
        "method.cross": (
            "Esto supone margen aislado por posición. Las cuentas de margen cruzado se liquidan "
            "según el estado de la cuenta entera, que ningún endpoint público revela."
        ),
        "method.no_force_orders": (
            "Binance ya no publica órdenes forzadas: /fapi/v1/allForceOrders responde 404. Todo "
            "aquí se calcula desde el interés abierto, nunca se lee de un canal de liquidaciones."
        ),
        "note.estimate": (
            "Una estimación construida con historial de interés abierto y de precio, no una lista "
            "de liquidaciones confirmadas por la plataforma."
        ),
        "note.empty": (
            "Ningún nivel cayó dentro de la banda: o no se abrió nada en esta ventana, o todo lo "
            "que se abrió está a más de {band}% del precio de marca."
        ),
        "note.crossed": (
            "{count} niveles estimados ya habían sido atravesados por el precio de marca y quedan "
            "fuera: esas posiciones ya no existen y su margen tampoco."
        ),
        "err.empty_symbol": "da un símbolo de perpetuo, por ejemplo BTCUSDT",
        "err.invalid_symbol": "{value} no parece un símbolo de perpetuo",
        "err.invalid_mmr": "mmr debe estar entre 0 y 0,1, y llegó {value}",
        "err.invalid_number": "{field} debe ser un número, y llegó {value}",
        "err.invalid_period": "{value} no es un intervalo; usa uno de {allowed}",
        "err.invalid_limit": "limit debe estar entre {minimum} y {maximum}, y llegó {value}",
        "err.invalid_leverage": (
            "leverage debe ser escalones entre 2 y 125, por ejemplo 10,25,50,100; y llegó {value}"
        ),
        "err.invalid_band": "band_pct debe estar entre 0,1 y 100, y llegó {value}",
        "err.invalid_cluster": "cluster_pct debe estar entre 0,01 y 5, y llegó {value}",
        "err.invalid_sort": "sort debe ser volume, change, price o symbol, y llegó {value}",
        "err.unknown_symbol": (
            "No hay ningún perpetuo USD-M con el ticker {symbol}; lo más parecido: {near}."
        ),
        "err.no_data": "la plataforma no devolvió datos para {symbol}",
        "err.upstream": (
            "la plataforma no respondió ({code}); es pública y no necesita clave, así que casi "
            "siempre es un límite de peticiones o un problema de red"
        ),
    }

    ru = {
        "server.instructions": (
            "Карта того, где закроются плечевые позиции на перпетуалах Binance USD-M. Binance "
            "перестал публиковать принудительные закрытия, поэтому сервер не делает вид, что "
            "знает их: он читает публичные ряды открытого интереса и цены, по их совместному "
            "движению определяет, какая сторона открывалась в каждом интервале, и считает цену, "
            "по которой эти входы были бы ликвидированы при обычных плечах. Каждый ответ "
            "помечен «оценка» и несёт свои допущения. Позиционирование (соотношения long/short, "
            "поток тейкеров, фандинг) — это измерение, а не оценка, и отдаётся отдельно. Здесь "
            "ничего не выставляет ордера, не подписывает и не требует ключа API."
        ),
        "param.symbol": (
            "Символ перпетуала: BTCUSDT, btc/usdt или просто btc — к базовому активу без "
            "квоты добавляется USDT, как у большинства контрактов биржи."
        ),
        "param.leverage": (
            "Ступени плеча для карты, например 10,25,50,100. Каждая — отдельная строка, потому "
            "что каждая попадает на своё расстояние от входа."
        ),
        "param.period": (
            "Интервал ряда: 5m, 15m, 30m, 1h, 2h, 4h, 6h, 12h или 1d. Короткие дают больше шума, "
            "длинные — больше самой позиции."
        ),
        "param.limit": (
            "Сколько интервалов читать, от старых к новым. Биржа не отдаёт больше 500, а её "
            "история уходит только на 30 дней назад."
        ),
        "param.band_pct": (
            "Оставить только уровни в пределах этого процента от марки. Оценка на пятнадцать "
            "процентов в стороне — это уже другой рынок."
        ),
        "param.cluster_pct": (
            "Объединять уровни ближе этого процента в один. Без этого каждый интервал станет "
            "отдельной строкой, и карта превратится в шум."
        ),
        "param.mmr": (
            "Поддерживающая маржа в формуле ликвидации, по умолчанию 0,004. Настоящая таблица "
            "ступеней требует подписанного запроса, поэтому берётся самая низкая, и крупные "
            "позиции получаются слегка заниженными."
        ),
        "param.query": (
            "Часть символа или базового актива без учёта регистра. Пусто — сначала самые "
            "оборотные рынки."
        ),
        "param.sort": "Порядок списка: volume, change, price или symbol.",
        "tool.liquidation_map.description": (
            "Оценка кластеров ликвидации для одного перпетуала: какие уровни цены закроют "
            "позиции, открытые в окне, сколько ноционала на каждом и насколько они далеко от "
            "марки. Возвращает kind=estimate вместе с допущениями."
        ),
        "tool.positioning.description": (
            "Кто перекошен, измерением, а не оценкой: соотношения long/short по счетам, по "
            "крупным трейдерам и по крупным позициям, поток тейкеров, ставка фандинга и базис."
        ),
        "tool.open_interest_history.description": (
            "Тот ряд открытого интереса, из которого строится карта, интервал за интервалом, с "
            "потоком, отнесённым к стороне, которая открывалась."
        ),
        "tool.list_symbols.description": (
            "Поиск по торгуемым перпетуалам USD-M: марка, изменение за 24 часа, оборот в "
            "квоте и число сделок — чтобы найти символ до построения карты."
        ),
        "side.long": "long",
        "side.short": "short",
        "flow.long_added": "открывались лонги",
        "flow.short_added": "открывались шорты",
        "flow.long_closed": "закрывались лонги",
        "flow.short_closed": "закрывались шорты",
        "flow.unclear": "направление неясно",
        "flow.flat": "без изменений",
        "flow.forming": "ещё формируется",
        "verdict.longs_crowded": "лонги перекошены",
        "verdict.shorts_crowded": "шорты перекошены",
        "verdict.balanced": "позиционирование сбалансировано",
        "confidence.high": "высокая уверенность",
        "confidence.medium": "средняя уверенность",
        "confidence.low": "низкая уверенность",
        "crowd.signal.accounts": "счета {now} против {average} в среднем ({tilt}%)",
        "crowd.signal.top_traders": "крупные трейдеры {now} против {average} в среднем ({tilt}%)",
        "crowd.signal.top_positions": "крупные позиции {now} против {average} в среднем ({tilt}%)",
        "crowd.signal.taker": "тейкеры покупка/продажа {now} против {average} в среднем ({tilt}%)",
        "msg.map_summary": (
            "{symbol} на {mark}: уровни в пределах {band}% — {levels}; лонги {long}, шорты "
            "{short}; ближайший лонг {long_price} ({long_distance}%), ближайший шорт "
            "{short_price} ({short_distance}%)"
        ),
        "msg.oi_summary": (
            "{symbol} {period}: открытый интерес с {first} до {last} ({change}%, {change_usd}), "
            "ход цены {price_change}%, интервалов: {buckets}"
        ),
        "msg.pos_summary": "{symbol}: {verdict} ({score}), фандинг {funding}%, тейкеры {taker}",
        "method.attribute": (
            "Рост открытого интереса при росте цены читается как открытие лонгов, рост "
            "интереса при падении цены — как открытие шортов. Падение интереса — это закрытие, "
            "а не ликвидация, и на карту не попадает."
        ),
        "method.liquidation": (
            "Входом интервала открытия считается средневзвешенная по объёму цена этого "
            "интервала, а цена ликвидации — вход x (1 - (1 - mmr) / плечо) для лонга и зеркально "
            "для шорта."
        ),
        "method.mmr": (
            "Поддерживающая маржа взята {mmr}% — самая низкая ступень. Крупные позиции попадают "
            "в более высокие ступени, поэтому их настоящие ликвидации чуть ближе к входу, чем "
            "показанные."
        ),
        "method.clusters": (
            "Уровни ближе {cluster}% объединены, а объединённый уровень — это средневзвешенная "
            "по ноционалу цена входов внутри него."
        ),
        "method.coverage": (
            "К стороне удалось отнести {share}% потока открытого интереса; остальное показано "
            "как неясное, а не угаданное."
        ),
        "method.cross": (
            "Здесь предполагается изолированная маржа по каждой позиции. Кросс-счета "
            "ликвидируются по состоянию всего счёта, а его не показывает ни один публичный "
            "эндпоинт."
        ),
        "method.no_force_orders": (
            "Binance больше не публикует принудительные закрытия: /fapi/v1/allForceOrders "
            "отвечает 404. Всё здесь считается по открытому интересу и никогда не читается из "
            "ленты ликвидаций."
        ),
        "note.estimate": (
            "Оценка по истории открытого интереса и цены, а не список подтверждённых биржей "
            "ликвидаций."
        ),
        "note.empty": (
            "В полосу не попал ни один уровень: либо в этом окне ничего не открывалось, либо "
            "всё открытое дальше {band}% от марки."
        ),
        "note.crossed": (
            "{count} оценённых уровней марка уже прошла, поэтому они не показаны: этих позиций "
            "больше нет, и их маржа тоже."
        ),
        "err.empty_symbol": "укажите символ перпетуала, например BTCUSDT",
        "err.invalid_symbol": "{value} не похоже на символ перпетуала",
        "err.invalid_mmr": "mmr должен быть от 0 до 0,1, получено {value}",
        "err.invalid_number": "{field} должно быть числом, получено {value}",
        "err.invalid_period": "{value} — не интервал; используйте один из {allowed}",
        "err.invalid_limit": "limit должен быть от {minimum} до {maximum}, получено {value}",
        "err.invalid_leverage": (
            "leverage — это ступени от 2 до 125, например 10,25,50,100; получено {value}"
        ),
        "err.invalid_band": "band_pct должен быть от 0,1 до 100, получено {value}",
        "err.invalid_cluster": "cluster_pct должен быть от 0,01 до 5, получено {value}",
        "err.invalid_sort": "sort должен быть volume, change, price или symbol, получено {value}",
        "err.unknown_symbol": (
            "Перпетуала USD-M с тикером {symbol} нет; ближайшее: {near}."
        ),
        "err.no_data": "биржа не вернула данных по {symbol}",
        "err.upstream": (
            "биржа не ответила ({code}); она публичная и не требует ключа, так что это почти "
            "всегда ограничение запросов или сеть"
        ),
    }

    return {"en": en, "es": es, "ru": ru}


MESSAGES: dict[str, dict[str, str]] = _catalogue()


def detect_locale(candidates: Iterable[Any] | Any | None = None) -> str:
    """Pick the first supported locale among the candidates, else English.

    A bare string is one candidate, not a sequence of characters.
    """
    if candidates is None:
        candidates = [os.getenv("MCP_LOCALE")]
    elif isinstance(candidates, (str, bytes)):
        candidates = [candidates]
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        text = candidate.strip().lower().replace("_", "-")
        if not text:
            continue
        base = text.split("-")[0]
        if base in SUPPORTED_LOCALES:
            return base
    return DEFAULT_LOCALE


class Locale:
    """A resolved locale with a lookup that cannot fail."""

    def __init__(self, code: str | None = None) -> None:
        self.code = detect_locale(code)
        self._table = MESSAGES[self.code]
        self._fallback = MESSAGES[DEFAULT_LOCALE]

    def t(self, key: str, **kwargs: Any) -> str:
        template = self._table.get(key)
        if template is None:
            template = self._fallback.get(key, key)
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            # A template that lost a placeholder must not take the tool down with it.
            return template
