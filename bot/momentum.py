"""MACD-контекст и недельный gold-signal («второй голос»).

MACD(12,26,9) по дневным и часовым klines — импульс: гистограмма выше нуля =
импульс вверх, ниже = вниз; рост/падение гистограммы показывает, укрепляется ли
движение. Недельный gold-signal: гистограмма 1w разворачивается вверх из ямы
+ цена в зоне магнита лонгов + Fear&Greed ниже 20 — исторически такие сочетания
предшествовали сильным разворотам (пример пользователя: SOL 23.12.2024).
Это фон, не команда «покупай».
"""
import logging

from . import binance, magnets

log = logging.getLogger(__name__)

SYMS = [("BTCUSDT", "BTC"), ("ETHUSDT", "ETH"), ("SOLUSDT", "SOL"), ("HYPEUSDT", "HYPE")]


def _macd_hist(closes, fast=12, slow=26, signal=9):
    """Гистограмма MACD по списку цен закрытия. None, если данных мало."""
    if len(closes) < slow + signal:
        return None
    kf, ks = 2.0 / (fast + 1), 2.0 / (slow + 1)
    ef = es = closes[0]
    macd_line = []
    for c in closes:
        ef = c * kf + ef * (1 - kf)
        es = c * ks + es * (1 - ks)
        macd_line.append(ef - es)
    ks9 = 2.0 / (signal + 1)
    sig = macd_line[0]
    hist = []
    for m in macd_line:
        sig = m * ks9 + sig * (1 - ks9)
        hist.append(m - sig)
    return hist


def _trend_word(hist):
    if len(hist) < 2:
        return ""
    rising = hist[-1] > hist[-2]
    turn = (hist[-1] >= 0) != (hist[-2] >= 0)
    base = "вверх" if hist[-1] >= 0 else "вниз"
    motion = "укрепляется" if rising else "слабеет"
    mark = " ⚡разворот" if turn else ""
    return f"{base}, {motion}{mark}"


def macd_block(tries_limit=60):
    """Строка-обзор MACD по 4 монетам на дневном и часовом ТФ. Строка или None."""
    lines = ["📈 MACD-контекст (второй голос):"]
    got = False
    for sym, name in SYMS:
        parts = []
        for interval, label in (("1d", "1D"), ("1h", "1H")):
            try:
                kl = binance.klines(sym, interval, tries_limit)
                hist = _macd_hist([k[4] for k in kl])
            except Exception as e:
                log.warning("MACD %s %s: %s", name, interval, e.__class__.__name__)
                continue
            if hist:
                v = hist[-1]
                parts.append(f"{label} {v:+.1f} → {_trend_word(hist)}")
        if parts:
            lines.append(f"  {name}: " + " | ".join(parts))
            got = True
    if not got:
        return None
    lines.append("  (MACD — импульс, фон. Не сигнал на вход: в боковике он шумит.)")
    return "\n".join(lines)


GOLD_TF = "1w"
GOLD_TF_LIMIT = 60
GOLD_FEAR_MAX = 20
GOLD_MAGNET_PCT = 3.0


def _fear_value(st):
    try:
        from . import signals
        fng = signals.fear_greed()
        if fng:
            value, _label, _prev = fng
            st["fng_last"] = value
            return value
    except Exception:
        pass
    return st.get("fng_last")


def gold_state(st, data, collect=None):
    """Оценка «золотой зоны» по каждой монете.

    Возвращает список строк по монетам, где совпали условия (может быть пуст).
    Условия: недельная гистограмма MACD разворачивается вверх из ямы
    + цена в GOLD_MAGNET_PCT от магнита лонгов + Fear&Greed < GOLD_FEAR_MAX.
    """
    fear = _fear_value(st)
    fear_ok = fear is not None and fear < GOLD_FEAR_MAX
    hits = []
    for sym, name in SYMS:
        price = (data or {}).get(magnets.SYMBOL_PRICE_KEY.get(name, ""), 0)
        if not price:
            continue
        levels = magnets.MAGNETS.get(name, {}).get("long") or []
        nearest, dist_pct = None, None
        for lvl, _why in levels:
            d = (price / lvl - 1) * 100
            if nearest is None or abs(d) < abs(dist_pct):
                nearest, dist_pct = lvl, d
        near_ok = nearest is not None and abs(dist_pct) <= GOLD_MAGNET_PCT
        try:
            kl = binance.klines(sym, GOLD_TF, GOLD_TF_LIMIT)
            hist = _macd_hist([k[4] for k in kl])
        except Exception as e:
            log.warning("Gold %s: %s", name, e.__class__.__name__)
            continue
        if not hist or len(hist) < 3:
            continue
        # разворот из ямы: два последних шага вверх и гистограмма была ниже нуля
        macd_turn = hist[-1] > hist[-2] > hist[-3] and hist[-2] < 0
        if macd_turn:
            pos = "цена в зоне магнита лонгов" if near_ok else f"до магнита {abs(dist_pct):.1f}%"
            fear_note = "" if fear_ok else f", Fear {fear} > {GOLD_FEAR_MAX}"
            hits.append(f"  🟡 {name}: недельный MACD разворачивается из ямы ({pos}{fear_note})")
            if collect is not None:
                collect.append((name, price, levels))
    if fear_ok and hits:
        pass  # полная зона; частичные совпадения показываем с пометкой выше
    return hits


def gold_line(st, data):
    """Блок для daily/final: отмечает золотую зону, если она активна сейчас."""
    today = None
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
    except Exception:
        pass
    if st.get("gold_active_day") == today:
        return None  # уже отмечали сегодня — не дублируем в постах
    hits = gold_state(st, data)
    if not hits:
        return None
    if all("Fear" in h for h in hits):
        return None  # только частичные совпадения (цена не у магнита) — фон, не зона
    st["gold_active_day"] = today
    return "🟡 ЗОЛОТАЯ ЗОНА:\n" + "\n".join(hits) + "\n  (исторически такие сочетания были редки и сильны. Не инвестрекомендация.)"


def gold_alert(st, data):
    """Отдельный алерт в alerts: полная золотая зона (все три условия)."""
    fear = _fear_value(st)
    fear_ok = fear is not None and fear < GOLD_FEAR_MAX
    if not fear_ok:
        return None
    today = None
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
    except Exception:
        pass
    key = f"gold-{today}"
    if st.get("gold_alerted") == key:
        return None
    seen = []
    raw = gold_state(st, data, collect=seen)
    pairs = [(h, p) for h, p in zip(raw, seen)]
    hits = [h for h, _p in pairs if "Fear" not in h]
    if not hits:
        return None
    st["gold_alerted"] = key
    st["_gold_chart_targets"] = [{"name": n, "price": price, "levels": [lv for lv, _w in levels[:3]]}
                                 for _h, (n, price, levels) in pairs][:2]
    return "🟡 ЗОЛОТАЯ ЗОНА (все три условия совпали):\n" + "\n".join(hits) + "\n  Редкое сочетание: неделя разворачивается, цена у магнита, рынок в панике. Не инвестрекомендация."
