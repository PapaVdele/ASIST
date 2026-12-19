"""Календарь разблокировок токенов (vesting unlocks).

Данные — вручную поддерживаемый список; обновляется вместе с релизами бота.
"""
from datetime import date

UNLOCKS = [
    ("2027-01-01", "LDO",   48_900_000,  "5.9%",  "$15.9M",  "восстановленные хакнутые монеты", True),
    ("2027-01-01", "SUI",   12_800_000,  "0.31%", "$11.1M",  "ежемесячно: ранние инвесторы, резервы, Mysten Labs", False),
    ("2027-01-03", "KITE",  66_700_000,  "2.79%", "$7.7M",   "команда + инвесторы, ежемесячно", False),
    ("2027-01-05", "ENA",   93_800_000,  "0.70%", "$15.9M",  "команда, ежемесячно", False),
    ("2027-01-06", "HYPE",   9_920_000,  "1.0%",  "$645M",   "Core Contributors — крупная разовая", True),
    ("2027-01-11", "SOL",     204_000,   "0.035%","$18.7M",  "окончание стейк-лока, ежемесячно", False),
    ("2027-01-12", "APT",    4_540_000,  "0.51%", "$2.8M",   "сообщество + фонд, ежемесячно", False),
    ("2027-01-12", "PUMP",  625_000_000, "0.14%", "$2.5M",   "аллокационный кошелёк, ежемесячно", False),
    ("2027-01-15", "STRK", 127_000_000,  "1.67%", "$5.1M",   "команда + инвесторы", False),
    ("2027-01-15", "SEI",   97_800_000,  "1.45%", "$4.5M",   "команда + инвесторы", False),
    ("2027-01-16", "ARB",   92_700_000,  "1.34%", "$14.1M",  "команда, инвесторы, фонды (до марта 2027)", False),
    ("2027-01-18", "ONDO", 1_710_000_000,"35.1%", "$655M",   "экосистемный фонд, Foundation, инвесторы — КРУПНЕЙШИЙ", True),
    ("2027-01-20", "KAITO", 17_600_000,  "1.76%", "$3.1M",   "экосистема и ключевые участники, ежемесячно", False),
    ("2027-01-20", "ZRO",   23_300_000,  "5.83%", "$39.7M",  "команда + инвесторы — низкий float, чувствительно", True),
    ("2027-01-24", "MON",  863_000_000,  "7.30%", "$15.0M",  "Monad, ранние аллокации", True),
    ("2027-01-25", "XPL",  228_000_000,  "4.78%", "$14.2M",  "Plasma, ранние аллокации", False),
]

DISCLAIMER = ("\n\n💡 Разблокировка ≠ распродажа: токены лишь становятся передаваемыми. "
              "Показатель день X — рост объёма без роста цены: значит, распродают.")


def _parse(dstr):
    y, m, d = (int(x) for x in dstr.split("-"))
    return date(y, m, d)


def _fmt_usd(usd):
    return usd.lstrip("$")


def _items(days=30):
    today = date.today()
    out = []
    for dstr, tick, amt, pct, usd, who, big in UNLOCKS:
        d = _parse(dstr)
        delta = (d - today).days
        if 0 <= delta <= days:
            out.append({
                "delta": delta, "date": d.strftime("%d.%m"), "tick": tick,
                "pct": pct, "usd": usd.lstrip("$"), "who": who, "big": big,
            })
    return out


def _short(i):
    return f"{i['tick']} {i['date']}"


def upcoming_line(days=10):
    items = _items(days)
    if not items:
        nxt = _items(60)
        if nxt:
            i = nxt[0]
            return f"📅 Разблокировки: тихо. Ближайшее — {i['tick']} {i['date']} (через {i['delta']} дн.): {i['pct']} supply, ~${i['usd']}"
        return None
    big = [i for i in items if i["big"]]
    small = [i for i in items if not i["big"]]
    if big:
        lines = [f"📅 Разблокировки ({days} дн.): 🔥 {', '.join(_short(i) for i in big)}"
                 + (f" + мелочь: {', '.join(_short(i) for i in small)}" if small else "")]
    else:
        lines = [f"📅 Разблокировки ({days} дн.): тихо, фон — {', '.join(_short(i) for i in small)}"]
    return "\n".join(lines)


def report(days=60):
    items = _items(days)
    if not items:
        return f"📆 В ближайшие {days} дней разблокировок нет — чистое небо."
    big = [i for i in items if i["big"]]
    small = [i for i in items if not i["big"]]

    parts = [f"📆 Разблокировки: {len(items)} событий в {days} дн." + (", из них крупных — " + str(len(big)) if big else ", все мелкие")]

    if big:
        parts.append("🔥 Главное:")
        for i in big:
            parts.append(f"  {i['tick']} — {i['date']} ({i['delta']} дн.): {i['pct']} supply, ~${i['usd']} — {i['who']}")

    if small:
        first3 = small[:3]
        rest = small[3:]
        parts.append("  А ещё в фоне: " + ", ".join(_short(i) for i in first3)
                     + (f" и ещё {len(rest)} шт. суммарно на ~${sum(float(r['usd'].rstrip('M')) for r in rest):.0f}M"
                        if rest else "") + " — фон, не событие.")

    parts.append("📌 На что смотреть: не сам факт разблокировки, а день X — если объём вырос при том, что цена держится, значит, распределяют спокойно; объём + падение — смывают.")
    return "\n\n".join(parts) + DISCLAIMER
