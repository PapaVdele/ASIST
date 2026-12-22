import logging
from datetime import datetime, timezone

import requests

from . import config, market

log = logging.getLogger(__name__)

DISCLAIMER = "\n\n⚠️ Информационная аналитика, не является инвестрекомендацией."

FNG_URL = "https://api.alternative.me/fng/"

LABEL_RU = {
    "extreme fear": "крайний страх",
    "fear": "страх",
    "neutral": "нейтрально",
    "greed": "жадность",
    "extreme greed": "крайняя жадность",
}


def _now():
    return datetime.now(timezone.utc)


def _parse(s):
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def fear_greed():
    """(value, label, prev_value) индекса страха и жадности либо None."""
    try:
        r = requests.get(FNG_URL, params={"limit": 2, "format": "json"}, timeout=20)
        data = r.json().get("data") or []
        if data:
            cur = int(data[0]["value"])
            label = data[0].get("value_classification", "")
            prev = int(data[1]["value"]) if len(data) > 1 else cur
            return cur, label, prev
    except Exception as e:
        log.error("Ошибка Fear&Greed: %s", e)
    return None


def fear_greed_line(st):
    """Строка настроения рынка для утреннего/вечернего отчёта."""
    fng = fear_greed()
    if not fng:
        return ""
    value, label, prev = fng
    st["fng_last"] = value
    line = f"\n\n🧭 Настроение рынка: {LABEL_RU.get(label, label)} ({value}/100)"
    change = value - prev
    if change:
        line += f" — вчера {prev} ({change:+d})"
    if abs(change) >= 10:
        if change > 0:
            line += "\n⚠️ Настроение резко улучшилось — на перегреве важно не гнаться за последним вагоном."
        else:
            line += "\n⚠️ Настроение резко ухудшилось — паника в рынке, осторожнее с рисками."
    return line


def scan_candidates(st, data):
    """Накапливает кандидатов и выдаёт сигнал, когда условия собраны.

    Логика: монета на дне (ath_change <= SIGNAL_BOTTOM_PCT), объём >= SIGNAL_MIN_VOL_RATIO
    капитализации, объёмы копятся >= SIGNAL_MIN_DAYS дней без затухания, цена не рухнула
    дальше чем на 10% от первой зафиксированной. После сигнала монета уходит в open_signals.
    """
    if not data or not data.get("all_coins"):
        return None, None
    now = _now()
    cands = st.setdefault("signals_candidates", {})
    opens = st.setdefault("open_signals", {})
    new_signals = []

    chart_ids = []
    for coin in data["all_coins"]:
        cid = coin["id"]
        if cid in opens:
            continue
        price = coin.get("current_price") or 0
        vol = coin.get("total_volume") or 0
        cap = coin.get("market_cap") or 0
        ath_change = coin.get("ath_change_percentage") or 0
        if ath_change > config.SIGNAL_BOTTOM_PCT or cap < config.SIGNAL_MIN_CAP or price <= 0:
            continue
        vol_ratio = vol / cap if cap else 0
        if vol_ratio < config.SIGNAL_MIN_VOL_RATIO:
            continue

        entry = cands.get(cid)
        if not entry:
            cands[cid] = {
                "name": coin.get("name", cid),
                "symbol": (coin.get("symbol") or "").upper(),
                "first_seen": now.isoformat(timespec="seconds"),
                "last_seen": now.isoformat(timespec="seconds"),
                "first_price": price,
                "last_price": price,
                "first_vol": vol,
                "last_vol": vol,
                "vol_ratio_max": vol_ratio,
            }
            log.info(
                "Кандидат сигнала: %s (дно %.0f%% от ATH, объём %.1f%% капы)",
                cid, ath_change, vol_ratio * 100,
            )
            continue

        entry["last_seen"] = now.isoformat(timespec="seconds")
        entry["last_price"] = price
        entry["last_vol"] = vol
        entry["vol_ratio_max"] = max(entry.get("vol_ratio_max", 0), vol_ratio)
        first_dt = _parse(entry["first_seen"])
        days = (now - first_dt).days if first_dt else 0

        # объём затух — наблюдение обнуляем (отсчёт заново)
        if vol < entry["first_vol"] * config.SIGNAL_VOL_KEEP:
            if days >= config.SIGNAL_MIN_DAYS:
                entry["first_seen"] = now.isoformat(timespec="seconds")
                entry["first_price"] = price
                entry["first_vol"] = vol
                entry["vol_ratio_max"] = vol_ratio
            continue
        # цена продолжает падать ниже точки входа наблюдения — не наш сценарий
        if price < entry["first_price"] * 0.9:
            cands.pop(cid, None)
            continue

        if days >= config.SIGNAL_MIN_DAYS:
            sig = {
                "name": entry["name"],
                "symbol": entry["symbol"],
                "opened": now.isoformat(timespec="seconds"),
                "entry_price": price,
                "ath_change": ath_change,
                "vol_ratio": vol_ratio,
                "observe_days": days,
                "notified": [],
                "max_change": 0.0,
                "dd_notified": False,
            }
            opens[cid] = sig
            cands.pop(cid, None)
            chart_ids.append(cid)
            new_signals.append(sig)
            log.info("Сигнал открыт: %s (дно %.0f%%, копилось %s дн.)", cid, ath_change, days)

    if not new_signals:
        return None, None
    btc_change = None
    for coin in data.get("all_coins") or []:
        if coin.get("id") == "bitcoin":
            btc_change = coin.get("price_change_percentage_24h")
    fng = fear_greed()

    msg = "🎯 НОВЫЕ СИГНАЛЫ — монета на дне, объёмы копились 🎯\n\n"
    for s in new_signals:
        msg += f"🪙 {s['name']} ({s['symbol']})\n"
        msg += f"Цена сигнала: {market.format_price(s['entry_price'])}\n"
        msg += f"На дне: {s['ath_change']:.0f}% от ATH\n"
        msg += f"Объём: {s['vol_ratio'] * 100:.1f}% капитализации, копился {s['observe_days']} дн.\n"
        msg += "Возможная аккумуляция китами на дне.\n"
        ctx = []
        if fng:
            ctx.append(f"настроение рынка: {LABEL_RU.get(fng[1], fng[1])} {fng[0]}/100")
        if btc_change is not None:
            sign = "+" if btc_change >= 0 else ""
            ctx.append(f"BTC за 24ч: {sign}{btc_change:.1f}%")
            if btc_change <= -5:
                msg += "⚠️ Контекст: BTC падает — алт-сигнал шумный, объёмы могут быть паникой, а не аккумуляцией. Размер позиции решай осторожно.\n"
        if ctx:
            msg += "Контекст: " + ", ".join(ctx) + ".\n"
        msg += "\n"
        msg += "Дальше слежу сам: +10% — подтверждение, +25% и выше — тема фиксации профита, "
        msg += "-20% — предупреждение о риске.\n\n"
    msg = msg.rstrip("\n") + "\n" + DISCLAIMER
    chart_targets = [
        {"id": cid, "name": s["name"], "symbol": s["symbol"], "entry_price": s["entry_price"]}
        for cid, s in zip(chart_ids, new_signals)
    ]
    return msg, chart_targets


def _fetch_prices(ids):
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ",".join(ids[:120]), "vs_currencies": "usd"},
            timeout=20,
        )
        raw = r.json() or {}
        return {cid: (row.get("usd") or 0) for cid, row in raw.items()}
    except Exception as e:
        log.error("Ошибка цен для отслеживания: %s", e)
        return {}


def track_signals(st, data=None):
    """Слежение за открытыми сигналами: подтверждения, профит, риски, откат от пика.

    Сообщение появляется только при пересечении нового уровня — без спама.
    """
    opens = st.setdefault("open_signals", {})
    if not opens:
        return None
    prices = {}
    if data and data.get("all_coins"):
        prices = {c["id"]: (c.get("current_price") or 0) for c in data["all_coins"]}
    missing = [cid for cid in opens if not prices.get(cid)]
    if missing:
        prices.update(_fetch_prices(missing))

    now = _now()
    lines = []
    for cid in list(opens):
        s = opens[cid]
        if not isinstance(s, dict):
            continue
        entry = s.get("entry_price") or 0
        price = prices.get(cid, 0)
        if entry <= 0 or not price:
            continue
        change = (price - entry) / entry * 100
        opened_dt = _parse(s.get("opened"))
        days = (now - opened_dt).days if opened_dt else 0

        if days >= config.SIGNAL_MAX_AGE_DAYS:
            _close(st, cid, change, "авто-закрытие по сроку")
            lines.append(f"🗃 {s.get('name', cid)}: сигнал закрыт по сроку ({config.SIGNAL_MAX_AGE_DAYS} дн.), итог {change:+.1f}%.")
            continue

        s["max_change"] = max(s.get("max_change", 0.0), change)
        notified = s.setdefault("notified", [])
        notes = []
        for lvl in config.SIGNAL_PROFIT_LEVELS:
            if change >= lvl and lvl not in notified:
                notified.append(lvl)
                if lvl >= 25:
                    notes.append(f"💰 +{lvl}%: разумно зафиксировать часть профита.")
                else:
                    notes.append(f"🔥 Подтверждение: +{lvl}% от точки сигнала.")
        for lvl in config.SIGNAL_RISK_LEVELS:
            if change <= lvl and lvl not in notified:
                notified.append(lvl)
                if lvl <= -20:
                    notes.append(f"🛡 {lvl:.0f}%: риск растёт — стоит рассмотреть выход или хедж.")
                else:
                    notes.append(f"⚠️ Слабеет: {lvl:.0f}% от точки сигнала — пересмотри идею.")
        mx = s.get("max_change", 0.0)
        if mx >= 15 and change < mx - 10 and not s.get("dd_notified"):
            s["dd_notified"] = True
            notes.append(f"📉 Откат с максимума сигнала ({mx:.1f}%): пик пройден, фиксация уместна.")
        if notes:
            lines.append(
                f"📌 {s.get('name', cid)} ({s.get('symbol', '?')}): {change:+.1f}% от сигнала "
                f"за {days} дн. ({market.format_price(entry)} → {market.format_price(price)}).\n"
                + "\n".join(notes)
            )
    if not lines:
        return None
    return "🔔 Обновление открытых сигналов:\n\n" + "\n\n".join(lines) + DISCLAIMER


def _close(st, cid, change, reason):
    opens = st.setdefault("open_signals", {})
    s = opens.pop(cid, None)
    if not s:
        return None
    record = {
        "name": s.get("name", cid),
        "symbol": s.get("symbol", "?"),
        "opened": s.get("opened"),
        "closed": _now().isoformat(timespec="seconds"),
        "entry_price": s.get("entry_price"),
        "final_change": round(change, 2),
        "reason": reason,
    }
    st.setdefault("signals_log", []).append(record)
    return record


def close_signal_command(st, full_text):
    """Обработка команды /закрыть ТИКЕР."""
    parts = (full_text or "").split()
    if len(parts) < 2:
        return "Укажи тикер, например: /закрыть BTC. Список открытых: /сигналы"
    opens = st.get("open_signals") or {}
    tick = parts[1].upper().lstrip("/")
    target = None
    for cid, s in opens.items():
        if (s.get("symbol") or "").upper() == tick or (s.get("name") or "").lower() == tick.lower():
            target = cid
            break
    if not target:
        return f"Открытого сигнала по {tick} нет. Открытые сигналы: /сигналы"
    s = opens[target]
    entry = s.get("entry_price") or 0
    price_map = _fetch_prices([target])
    price = price_map.get(target, 0)
    if not entry or not price:
        return f"Не удалось получить цену {tick} — попробуй позже."
    change = (price - entry) / entry * 100
    rec = _close(st, target, change, "закрыто командой")
    return (
        f"✅ Сигнал {rec['name']} ({rec['symbol']}) закрыт.\n"
        f"Вход: {market.format_price(entry)}, выход: {market.format_price(price)}.\n"
        f"Итог: {change:+.1f}%. Память бота пополнилась."
    ) + DISCLAIMER


def signals_report(st, data=None):
    """Для команды /сигналы: только значимое. Мелкие качели не мусорим —
    если все в боку, говорим об этом одной строкой."""
    opens = st.get("open_signals") or {}
    closed_log = st.get("signals_log") or []
    if not opens and not closed_log:
        return (
            "📭 Открытых сигналов нет, история пуста.\n"
            "Слежу за монетами на дне с копящимися объёмами — как только горизонт наберётся, пришлю сигнал."
        )
    prices = {}
    if opens:
        if data and data.get("all_coins"):
            prices = {c["id"]: (c.get("current_price") or 0) for c in data["all_coins"]}
        missing = [cid for cid in opens if not prices.get(cid)]
        if missing:
            prices.update(_fetch_prices(missing))
    now = _now()
    rows = []
    for cid, s in opens.items():
        entry = s.get("entry_price") or 0
        price = prices.get(cid, 0)
        change = (price - entry) / entry * 100 if entry and price else 0.0
        opened_dt = _parse(s.get("opened"))
        days = (now - opened_dt).days if opened_dt else 0
        rows.append((s, change, days))
    rows.sort(key=lambda r: abs(r[1]), reverse=True)

    MIN_MOVE = 2.0  # % — ниже уже не новость
    hot = [r for r in rows if abs(r[1]) >= MIN_MOVE or abs(r[0].get("max_change") or 0) >= 5.0]

    def _when(days):
        if days <= 0:
            return "с открытием сегодня"
        return f"в позиции {days} дн."

    def _state_line(s, change):
        notified = [l for l in (s.get("notified") or [])]
        if notified:
            lvl = notified[-1]
            return f"уровень {'+' if lvl > 0 else ''}{lvl}% уже взят"
        if change <= -3:
            return "проседает глубже плана — следим"
        if change < -MIN_MOVE:
            return "в минусе, копим выдержку"
        if abs(s.get("max_change") or 0) >= 5:
            return "уже топтал +5% — жадничать не надо"
        return "неспешно копит силу"

    lines = []
    if hot:
        lines.append(f"📋 Сигналы ({len(rows)} в работе):\n")
        for s, change, days in hot:
            lines.append(
                f"• {s.get('name', '?')} ({s.get('symbol', '?')}): {change:+.1f}% "
                f"{_when(days)} — {_state_line(s, change)}"
            )
        quiet = len(rows) - len(hot)
        if quiet:
            lines.append(f"\nЕщё {quiet} тихо сидят в копилке — не дёргаемся, копят силу.")
    else:
        lines.append(f"📋 Сигналы тихие: {len(rows)} монет у дна и никто не дёргается.")
        lines.append("Мелкие качели не новость — ждём настоящий ход.")

    msg = "\n".join(lines) + "\n\n"
    fng = fear_greed()
    if fng:
        msg += f"🧭 Настроение рынка: {LABEL_RU.get(fng[1], fng[1])} {fng[0]}/100\n\n"
    if closed_log:
        changes = [c.get("final_change", 0) for c in closed_log]
        wins = sum(1 for c in changes if c > 0)
        avg = sum(changes) / len(changes)
        msg += f"📚 Закрыто: {len(closed_log)}, прибыльных: {wins}, средний: {avg:+.1f}%\n\n"
        msg += "Последние закрытия:\n"
        for c in closed_log[-5:]:
            opened = (c.get("opened") or "?")[:10]
            msg += f"• {c['name']} ({c['symbol']}): {c['final_change']:+.1f}% (закрыт {opened}, {c.get('reason', '')})\n"
    return msg.rstrip() + DISCLAIMER



def signals_task(st, data):
    """Задача signals для ручного запуска. Возвращает (текст, chart_targets)."""
    parts = []
    chart_targets = None
    track = track_signals(st, data)
    if track:
        parts.append(track)
    scan_msg, scan_charts = scan_candidates(st, data)
    if scan_charts:
        chart_targets = scan_charts
    if scan_msg:
        parts.append(scan_msg)
    if not parts:
        parts.append(signals_report(st, data))
    return "\n\n".join(parts), chart_targets
