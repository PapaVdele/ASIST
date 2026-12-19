"""Магниты ликвидаций — зоны кластеров ликвидаций (источник: карты Coinglass).

Уровни вшиты вручную и обновляются при каждом релизе (пользователь присылает
скриншот карты -> уровни переносятся в этот список). Помечены EST — оценка.
"""
from datetime import date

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


def magnets_report(data=None):
    lines = ["🧲 Магниты ликвидаций (оценка по картам Coinglass):"]
    today_iso = date.today().isoformat()
    for coin, kind, level, note in _rows():
        price = (data or {}).get(SYMBOL_PRICE_KEY.get(coin, ""), 0) or 0
        if price:
            dist = (price / level - 1) * 100
            lines.append(f"  {coin} {kind}: {_fmt_level(level)} ({_fmt_dist(dist)}) — {note}".replace(",", " "))
        else:
            lines.append(f"  {coin} {kind}: {_fmt_level(level)} — {note}".replace(",", " "))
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
