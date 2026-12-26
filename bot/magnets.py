"""Магниты ликвидаций — зоны кластеров ликвидаций (источник: карты Coinglass).

Уровни вшиты вручную и обновляются при каждом релизе (пользователь присылает
скриншот карты -> уровни переносятся в этот список). Помечены EST — оценка.
"""
import logging
from datetime import date, datetime, timezone

log = logging.getLogger(__name__)

MAGNETS = {
    "BTC": {
        "long":  [(42459, "капитуляция 05.12 / свипы"), (38534, "глубокий кластер (модель 3)")],
        "short": [(85568, "максимум шорт-кластера (модель 1)"), (92625, "максимум шорт-кластера (модель 3)")],
    },
    "ETH": {
        "long":  [(1417, "ближайший кластер лонгов (модель 1, 1 год)"), (1208, "глубокий кластер (модель 2)")],
        "short": [(2596, "крупный шорт-кластер (модель 1)"), (2955, "максимум шорт-кластеров (модель 3, 7.4B)")],
    },
    "HYPE": {
        "long":  [(54.9, "кластер лонгов (модель 1)"), (53.0, "дно 05.12 / модель 2"), (50.1, "глубокий кластер (модель 3)")],
        "short": [(98.1, "крупный шорт-кластер (модель 1)"), (103.8, "максимум шортов (модель 2, 1.11B)")],
    },
    "SOL": {
        "long":  [(50.4, "нижняя зона лонг-кластеров (модель 2)"), (53.1, "зона лоёв и свипов")],
        "short": [(125.4, "крупный шорт-кластер (модель 2, ~5.2B)")],
    },
}

SYMBOL_PRICE_KEY = {"BTC": "btc_price", "ETH": "eth_price", "SOL": "sol_price", "HYPE": "hype_price"}
TRIGGER_PCT = 2.0   # ближе чем на 2% — алерт
RESET_PCT = 4.0     # дальше чем на 4% — снимаем блокировку повтора


def _fmt_level(level):
    return f"{level:,.2f}" if level < 100 else f"{level:,.0f}"


def _fmt_dist(dist):
    arrow = "▲" if dist > 0 else "▼"
    return f"{arrow} {abs(dist):.1f}%"


def _rows():
    """(coin, kind, level, note, price_key)"""
    for coin, sides in MAGNETS.items():
        for kind, key in (("лонг", "long"), ("шорт", "short")):
            for level, note in sides.get(key, []):
                yield coin, kind, level, note


def magnets_report(st=None, data=None):
    """Карта магнитов (ручные модели Coinglass) + свежие автомагниты, если есть."""
    lines = ["🧲 Магниты ликвидаций (оценка по картам Coinglass):"]
    today_iso = date.today().isoformat()
    for coin, kind, level, note in _rows():
        price = (data or {}).get(SYMBOL_PRICE_KEY.get(coin, ""), 0) or 0
        if price:
            dist = (price / level - 1) * 100
            lines.append(f"  {coin} {kind}: {_fmt_level(level)} ({_fmt_dist(dist)}) — {note}".replace(",", " "))
        else:
            lines.append(f"  {coin} {kind}: {_fmt_level(level)} — {note}".replace(",", " "))
    try:
        auto = auto_magnets(st) if st else None
    except Exception as e:
        log.warning("auto magnets in report: %s", e)
        auto = None
    if auto:
        return "\n".join(lines) + "\n\n" + auto
    return "\n".join(lines)


def check_magnets(st, data):
    """Алерт при подходе цены к магниту. Один раз на уровень, сброс при отдалении."""
    alerted = st.setdefault("magnets_alerted", [])
    today_iso = date.today().isoformat()
    fired = []
    for coin, kind, level, note in _rows():
        price = data.get(SYMBOL_PRICE_KEY.get(coin, ""), 0) or 0
        if not price:
            continue
        dist = (price / level - 1) * 100
        key = f"{coin}-{kind}-{level}"
        if abs(dist) > RESET_PCT:
            if key in alerted:
                alerted.remove(key)
            continue
        if abs(dist) <= TRIGGER_PCT and key not in alerted:
            alerted.append(key)
            emoji = "🧨" if kind == "лонг" else "🚀"
            side = "ЛИКВИДАЦИИ ЛОНГОВ (пробой вниз возможен)" if kind == "лонг" else "ШОРТ-СКВИЗ (каскад вверх)"
            fired.append(
                f"{emoji} {coin} в {_fmt_dist(dist)} от магнита {_fmt_level(level)} ({kind}, {note}).".replace(",", " ")
                + f"\n  В зоне: {side}."
            )
    return "\n\n".join(fired) if fired else None


AUTO_COINS = {
    "BTC": {"uly": "BTC-USDT", "ct_val": 0.01, "bin": 100, "pages": 55},
    "ETH": {"uly": "ETH-USDT", "ct_val": 0.1, "bin": 5, "pages": 55},
    "SOL": {"uly": "SOL-USDT", "ct_val": 1, "bin": 1, "pages": 30},
    "HYPE": {"uly": "HYPE-USDT", "ct_val": 0.1, "bin": 0.5, "pages": 30},
}


def _num_usd(x):
    return ("%s" % round(x)).replace(",", " ")


def auto_magnets(st, hours=24, max_pages=55, min_cluster=200000.0):
    """Магниты из РЕАЛЬНЫХ ликвидаций OKX за N часов (без ключей, Coinglass не нужен).

    Раз в сутки тянет и агрегирует кластеры в st["magnets_auto"], возвращает текстовый
    блок. Сбой сети — None: спит = молчит. Кластеры ниже min_cluster отбрасываем.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    saved = st.get("magnets_auto") or {}
    if saved.get("date") == today and saved.get("text"):
        return saved["text"]
    import requests as _rq
    import time as _time
    blocks = []
    auto_levels = {}
    for coin, meta in AUTO_COINS.items():
        try:
            base = ("https://www.okx.com/api/v5/public/liquidation-orders"
                    "?instType=SWAP&uly=%s&state=filled&limit=100" % meta["uly"])
            r = _rq.get(base, timeout=30)
            r.raise_for_status()
            payload = r.json().get("data") or []
            d = (payload[0].get("details") if payload else []) or []
            if not d:
                continue
            recs = list(d)
            cut = int(d[-1]["ts"])
            stop = int(d[0]["ts"]) - hours * 3600 * 1000
            for _p in range(meta.get("pages", max_pages)):
                _time.sleep(0.12)
                rr = _rq.get(base + "&after=" + str(cut), timeout=30)
                rr.raise_for_status()
                pp = rr.json().get("data") or []
                dd = (pp[0].get("details") if pp else []) or []
                if not dd:
                    break
                recs.extend(dd)
                cut = int(dd[-1]["ts"])
                if cut < stop or len(dd) < 100:
                    break
            tick = _rq.get("https://www.okx.com/api/v5/market/ticker?instId=%s" % meta["uly"],
                           timeout=30).json()["data"][0]["last"]
            price = float(tick)
            per_side = {"шорт": {}, "лонг": {}}
            for rec in recs:
                try:
                    px = float(rec["bkPx"])
                    if px <= 0:
                        continue
                    usd = float(rec["sz"]) * meta["ct_val"] * px
                except Exception:
                    continue
                side = "шорт" if rec.get("posSide") == "short" else "лонг"
                b = int(px // meta["bin"]) * meta["bin"]
                per_side[side][b] = per_side[side].get(b, 0.0) + usd
            lines = []
            for side in ("шорт", "лонг"):
                sel = [(b, u) for b, u in per_side[side].items() if u >= min_cluster]
                sel.sort(key=lambda x: abs(x[0] - price))
                if sel:
                    parts = ["%s–%s$ (%.1fM)" % (_num_usd(b), _num_usd(b + meta["bin"]), u / 1e6)
                             for b, u in sel[:3]]
                    lines.append("  %s %s: %s" % (coin, side, ", ".join(parts)))
                    auto_levels.setdefault(coin, {})[side] = [b for b, _u in sel[:3]]
            if lines:
                blocks.append("\n".join(lines))
        except Exception as e:
            log.warning("auto magnets %s: %s: %s", coin, e.__class__.__name__, e)
    if not blocks:
        return None
    text = "🧲 Автомагниты — реальные ликвидации OKX за 24ч:\n" + "\n".join(blocks)
    st["magnets_auto"] = {"date": today, "text": text, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "levels": auto_levels}
    return text
