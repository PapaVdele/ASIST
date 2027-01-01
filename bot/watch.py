# -*- coding: utf-8 -*-
"""v19.14.14: /следить — ценовые цели на всю группу.

Пользователь пишет «/следить SOL 180» — бот запоминает цель в state.
На каждом прогоне проверяет цены (CoinGecko, один запрос на все цели) и
кричит в группу, когда цель пробита. Сработавшая цель снимается.
Лимит — WATCH_MAX живых целей, срок — WATCH_TTL_DAYS, потом снимается молча.
Цели общие: назначил один — вся банда в курсе. Государственный радар бомжей.
"""

import logging
from datetime import datetime, timedelta, timezone

import requests

from . import config, tg

log = logging.getLogger(__name__)

# Тикер -> CoinGecko id. Держим живые majors — длинный список хуже пустого.
COIN_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "XRP": "ripple",
    "DOGE": "dogecoin", "BNB": "binancecoin", "ADA": "cardano",
    "TON": "the-open-network", "TRX": "tron", "AVAX": "avalanche-2",
    "LINK": "chainlink", "DOT": "polkadot", "HYPE": "hyperliquid",
    "LTC": "litecoin", "SHIB": "shiba-inu", "PEPE": "pepe",
    "ARB": "arbitrum", "OP": "optimism", "APT": "aptos", "SUI": "sui",
    "NEAR": "near", "TIA": "celestia", "ATOM": "cosmos",
    "BCH": "bitcoin-cash", "XLM": "stellar", "ETC": "ethereum-classic",
    "FIL": "filecoin", "ALGO": "algorand", "UNI": "uniswap", "AAVE": "aave",
    "RENDER": "render-token", "RNDR": "render-token",
    "POL": "polygon-ecosystem-token", "MATIC": "polygon-ecosystem-token",
    "FET": "fetch-ai", "CRV": "curve-dao-token", "SEI": "sei-network",
    "NOT": "notcoin",
}


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _fmt(v):
    v = _num(v)
    if v >= 1000:
        return f"{v:,.0f}"
    if v >= 10:
        return f"{v:,.2f}"
    return f"{v:,.4f}"


def _price(cg_id):
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=" + cg_id + "&vs_currencies=usd",
            timeout=30,
        )
        j = r.json()
        val = ((j or {}).get(cg_id) or {}).get("usd")
        return _num(val) or None
    except Exception as e:
        log.error("watch price %s: %s", cg_id, e.__class__.__name__)
        return None


def _list_rules(rules):
    lines = []
    for r in rules:
        arrow = "на пробой вверх" if r.get("dir") == "up" else "на пробой вниз"
        lines.append(f"• {r.get('coin')} ${_fmt(r.get('target'))} ({arrow}) — с {(r.get('added') or '')[:10]}")
    return "\n".join(lines)


def watch_command(st, text=""):
    if not isinstance(st, dict):
        st = {}  # не терять мутации: пустой dict нельзя заменять новым объектом
    rules = st.get("price_watch") or []
    parts = (text or "").split()
    if len(parts) < 3:
        if not rules:
            return ("🎯 Слежка за ценой. Пиши: /следить SOL 180 — доехала до цели, "
                    "бот крикнет в группу. Цель общая: назначил один — видят все.\n"
                    f"Сейчас целей нет. Лимит: {config.WATCH_MAX}.")
        return ("🎯 Живые цели группы:\n" + _list_rules(rules) +
                f"\n\nЛимит: {len(rules)}/{config.WATCH_MAX}. Новая цель: /следить SOL 180.")
    sym = parts[1].upper().strip()
    try:
        target = float(parts[2].replace(",", "."))
    except ValueError:
        return "🤔 Цену не разобрал: пиши /следить SOL 180 — тикер и число."
    if target <= 0:
        return "🤔 Цель — положительное число: /следить SOL 180."
    cg = COIN_IDS.get(sym)
    if not cg:
        return "🤔 Монету " + sym + " не знаю. Понимаю: " + ", ".join(sorted(COIN_IDS)) + "."
    base = _price(cg)
    if not base:
        return "😴 Цену сейчас не добыл — рынок не отвечает. Попробуй позже."
    if abs(target - base) < 1e-9:
        return "🤔 Цель ровно по текущей цене ($" + _fmt(base) + ") — смысла в нуле нет. Ставь дальше от цены."
    up = target > base
    dist = abs(target - base) / base * 100.0
    now_iso = datetime.now(timezone.utc).isoformat()
    for i, r in enumerate(rules):
        if r.get("coin") == sym:
            old = r.get("target")
            rules[i] = {"coin": sym, "cg": cg, "target": target, "dir": "up" if up else "down",
                        "added": now_iso, "base": base}
            st["price_watch"] = rules
            return ("🎯 Обновил: " + sym + " было $" + _fmt(old) + ", теперь $" + _fmt(target) +
                    " (" + ("выше" if up else "ниже") + " на " + f"{dist:.1f}" + "% от цены $" + _fmt(base) +
                    "). Пробьёт — крикну в группу.")
    if len(rules) >= config.WATCH_MAX:
        return ("🎯 Слоты заняты: уже стоит " + str(len(rules)) + " из " + str(config.WATCH_MAX) +
                ". Жди срабатывания или меняй существующую той же командой.")
    rules.append({"coin": sym, "cg": cg, "target": target, "dir": "up" if up else "down",
                  "added": now_iso, "base": base})
    st["price_watch"] = rules
    return ("🎯 Записал: " + sym + " $" + _fmt(target) + " (" + ("на пробой вверх" if up else "на пробой вниз") +
            ", " + f"{dist:.1f}" + "% от цены $" + _fmt(base) + "). Пробьёт — крикну в группу. Целей: " +
            str(len(rules)) + "/" + str(config.WATCH_MAX) + ".")


def check_watches(st):
    """Проверка целей на каждом прогоне. Сработавшие — сообщение в группу и снятие."""
    rules = (st or {}).get("price_watch") or []
    if not rules:
        return None
    ids = sorted({r.get("cg") for r in rules if r.get("cg")})
    if not ids:
        return None
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=" + ",".join(ids) + "&vs_currencies=usd",
            timeout=30,
        )
        j = r.json()
    except Exception as e:
        log.error("watch check: %s", e.__class__.__name__)
        return None
    if not isinstance(j, dict):
        return None
    prices = {}
    for k, v in j.items():
        p = _num((v or {}).get("usd"))
        if p:
            prices[k] = p
    now = datetime.now(timezone.utc)
    fired, alive = [], []
    for rule in rules:
        added = rule.get("added") or ""
        age = timedelta()
        try:
            age = now - datetime.fromisoformat(added)
        except ValueError:
            pass
        if age > timedelta(days=config.WATCH_TTL_DAYS):
            log.info("watch: цель %s снята по сроку (%s дн)", rule.get("coin"), config.WATCH_TTL_DAYS)
            continue
        p = prices.get(rule.get("cg"))
        if not p:
            alive.append(rule)
            continue
        up = rule.get("dir") == "up"
        hit = (up and p >= rule["target"]) or (not up and p <= rule["target"])
        if hit:
            days = int(age.total_seconds() // 86400)
            when = "ставили при $" + _fmt(rule.get("base"))
            if days:
                when += ", " + str(days) + " дн назад"
            fired.append("• " + rule["coin"] + (" пробил $" if up else " уронил ниже $") +
                         _fmt(rule["target"]) + " — сейчас $" + _fmt(p) + " (" + when + ")")
        else:
            alive.append(rule)
    st["price_watch"] = alive
    if fired:
        msg = "🎯 Цели пробиты — смотри, не прозевай:\n" + "\n".join(fired)
        tg.send_message(config.GROUP_CHAT_ID, msg)
        return msg
    return None
