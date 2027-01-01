# -*- coding: utf-8 -*-
"""v19.14.14: печатный станок — эмиссия USDT и USDC под присмотром.

DefiLlama stablecoins API (без ключа): текущая эмиссия, дельта за 24ч и 7д,
плюс по-цепочечно — USDT на Tron это и есть TRC-20.
Свежие печати = чьи-то деньги заходят в рынок: на хаях это часто топливо
под раздачу. Сжигания = монеты уходят из оборота. Бот показывает факты —
выводы за тобой.
"""

import logging

import requests

from . import config

log = logging.getLogger(__name__)

_URL = "https://stablecoins.llama.fi/stablecoins?includePrices=false"


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def fetch_stables():
    try:
        r = requests.get(_URL, timeout=30)
        j = r.json()
    except Exception as e:
        log.error("stables fetch: %s", e.__class__.__name__)
        return None
    if not isinstance(j, dict):
        return None
    out = {}
    for x in j.get("peggedAssets", []):
        sym = x.get("symbol")
        if sym not in ("USDT", "USDC"):
            continue
        cur = _num((x.get("circulating") or {}).get("peggedUSD"))
        day = cur - _num((x.get("circulatingPrevDay") or {}).get("peggedUSD"))
        week = cur - _num((x.get("circulatingPrevWeek") or {}).get("peggedUSD"))
        entry = {"total": cur, "day": day, "week": week}
        # v19.14.14: USDT на Tron = TRC-20. Ключ в API — "Tron", ищем без учёта регистра.
        for cname, cv in (x.get("chainCirculating") or {}).items():
            if str(cname).lower() == "tron":
                entry["tron"] = _num(((cv or {}).get("current") or {}).get("peggedUSD"))
        out[sym] = entry
    return out or None


def _b(v):
    return f"{abs(_num(v)) / 1e9:,.1f}"


def _m(v):
    return f"{abs(_num(v)) / 1e6:,.0f}"


def _signed_m(v):
    sign = "+" if _num(v) >= 0 else "-"
    return sign + "$" + _m(v) + " млн"


def _verdict(u_day, c_day):
    mint = max(_num(u_day), 0) + max(_num(c_day), 0)
    burn = max(-_num(u_day), 0) + max(-_num(c_day), 0)
    if mint >= config.STABLE_MINT_ALERT:
        return ("Станки молотят: +$" + _m(mint) + " млн за сутки. Свежие печати часто готовят "
                "топливо под раздачу на хаях — следи за крупными сливами.")
    if burn >= config.STABLE_MINT_ALERT:
        return ("Пожгли хорошо: -$" + _m(burn) + " млн за сутки ушло из оборота. "
                "Топлива в обороте меньше — цена бывает интересная: такое жжение чаще "
                "видят перед ростом. Факт на столе, вывод за тобой.")
    return "Штатный режим: движения на $" + _m(max(mint, burn)) + " млн за сутки — без сюрпризов."


def stable_command(st):
    """Команда /станок: карточка эмиссии USDT/USDC."""
    s = fetch_stables()
    if not s or "USDT" not in s or "USDC" not in s:
        return "😴 Станок не отвечает — DefiLlama не отдал данные. Попробуй позже."
    u, c = s["USDT"], s["USDC"]
    lines = [
        "🖨 Печатный станок (DefiLlama):",
        "",
        "USDT: $" + _b(u["total"]) + " млрд · за 24ч " + _signed_m(u["day"]) + " · за 7д " + _signed_m(u["week"]),
    ]
    if _num(u.get("tron")):
        lines.append("  в том числе TRC-20 (Tron): $" + _b(u["tron"]) + " млрд")
    lines.append("USDC: $" + _b(c["total"]) + " млрд · за 24ч " + _signed_m(c["day"]) + " · за 7д " + _signed_m(c["week"]))
    lines.append("")
    lines.append(_verdict(u["day"], c["day"]))
    return "\n".join(lines)


def mint_line():
    """Добавка к посту транзакций: только при заметной печати или сжигании."""
    s = fetch_stables()
    if not s:
        return None
    u = _num((s.get("USDT") or {}).get("day"))
    c = _num((s.get("USDC") or {}).get("day"))
    mint = max(u, 0) + max(c, 0)
    burn = max(-u, 0) + max(-c, 0)
    if mint >= config.STABLE_MINT_ALERT:
        return ("🖨 Станок: за сутки напечатали +$" + _m(mint) + " млн (USDT " + _signed_m(u) +
                ", USDC " + _signed_m(c) + "). Свежие печати — часто топливо под раздачу на хаях.")
    if burn >= config.STABLE_MINT_ALERT:
        wu = _num((s.get("USDT") or {}).get("week"))
        wc = _num((s.get("USDC") or {}).get("week"))
        burn_week = max(-wu, 0) + max(-wc, 0)
        tail = ""
        if burn_week >= config.STABLE_MINT_ALERT * 2:
            tail = " За неделю — -$" + _m(burn_week) + " млн: сжигают не в один день."
        return ("🖨 Станок: за сутки сожгли -$" + _m(burn) + " млн (USDT " + _signed_m(u) +
                ", USDC " + _signed_m(c) + "). Меньше топлива в обороте — цена бывает "
                "интересная: такое жжение чаще видят перед ростом." + tail)
    return None
