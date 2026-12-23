import io
import logging
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import requests

log = logging.getLogger(__name__)

# v15: общая картина лонг/шорт по срезам бирж.
# Источники без ключей: Binance fapi (все аккаунты + топ-трейдеры), OKX rubik.
# Каждый источник в try-обёртке: спит — молчит, считаем по тем, что ответили.

COINS = [
    ("BTCUSDT", "BTC"),
    ("ETHUSDT", "ETH"),
    ("SOLUSDT", "SOL"),
    ("XRPUSDT", "XRP"),
    ("DOGEUSDT", "DOGE"),
]

TIMEOUT = 15


def _get(url, **params):
    r = requests.get(url, params=params, timeout=TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


def _binance_global(sym):
    """Все аккаунты фьючерсов Binance: доля лонгов/шортов."""
    d = _get("https://fapi.binance.com/futures/data/globalLongShortAccountRatio",
             symbol=sym, period="1h", limit=1)
    v = (d or [{}])[-1]
    return float(v["longAccount"]), float(v["shortAccount"])


def _binance_top(sym):
    """Позиции топ-трейдеров Binance (по объёму): доля лонгов/шортов."""
    d = _get("https://fapi.binance.com/futures/data/topLongShortPositionRatio",
             symbol=sym, period="1h", limit=1)
    v = (d or [{}])[-1]
    return float(v["longAccount"]), float(v["shortAccount"])


def _okx(ccy):
    """OKX: отношение лонг/шорт -> доли. ratio R: доля лонга = R/(1+R)."""
    d = _get("https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
             ccy=ccy, instId=f"{ccy}-USDT-SWAP", period="1H")
    if d.get("code") != "0":
        raise ValueError(d.get("msg") or "OKX отказался")
    r = float(d["data"][0][1])
    long_part = r / (1 + r) if r > 0 else 0.5
    return long_part, 1 - long_part


def collect():
    """Собирает лонг/шорт по монетам из всех доступных источников.
    Возвращает список словарей; по монете без источников записи не будет."""
    rows = []
    for sym, name in COINS:
        sources = []
        for label, fn in (
            ("Binance", lambda s=sym: _binance_global(s)),
            ("Binance топы", lambda s=sym: _binance_top(s)),
            ("OKX", lambda c=name: _okx(c)),
        ):
            try:
                long_part, short_part = fn()
                if 0 <= long_part <= 1 and abs(long_part + short_part - 1) < 0.01:
                    sources.append((label, long_part, short_part))
            except Exception as e:
                log.error("ratio %s %s: %s", name, label, e)
        if sources:
            avg = sum(s[1] for s in sources) / len(sources)
            rows.append({
                "name": name,
                "sources": sources,
                "avg_long": avg,
                "avg_short": 1 - avg,
            })
    rows.sort(key=lambda r: r["avg_long"], reverse=True)
    return rows


def _verdict(rows):
    if not rows:
        return None
    market_avg = sum(r["avg_long"] for r in rows) / len(rows)
    if market_avg > 0.55:
        return f"Толпа стоит в лонгах ({market_avg * 100:.0f}%)"
    if market_avg < 0.45:
        return f"Толпа стоит в шортах ({(1 - market_avg) * 100:.0f}%)"
    return f"Рынок у балансира ({market_avg * 100:.0f} / {(1 - market_avg) * 100:.0f})"


def _global_avg(rows):
    return sum(r["avg_long"] for r in rows) / len(rows) if rows else 0.5


def ratio_text(rows):
    if not rows:
        return None
    g = _global_avg(rows)
    lines = ["🌐 ОБЩИЙ ЛОНГ/ШОРТ ПО РЫНКУ", "",
             f"Лонг {g * 100:.0f}% · Шорт {(1 - g) * 100:.0f}%", ""]
    for r in rows:
        src = ", ".join(f"{lbl} {l * 100:.0f}%" for lbl, l, _ in r["sources"])
        lines.append(f"{'🟢' if r['avg_long'] >= 0.5 else '🔴'} {r['name']}: "
                     f"лонг {r['avg_long'] * 100:.0f}% / шорт {r['avg_short'] * 100:.0f}%  ({src})")
    v = _verdict(rows)
    if v:
        lines.append("")
        lines.append("⚖️ Средняя по рынку: " + v)
    lines.append("_HYPE в срезах бирж нет — он живёт только на Hyperliquid. Не копируй вслепую._")
    return "\n".join(lines)


def build_ratio_chart(rows):
    """Тёмный график: доля лонгов vs шортов по монетам (среднее по источникам). bytes или None."""
    try:
        if not rows:
            return None
        # глобал — среднее по всем монетам, крупная строка сверху
        g = _global_avg(rows) * 100
        names = ["ГЛОБАЛ"] + [r["name"] for r in rows]
        longs = [g] + [r["avg_long"] * 100 for r in rows]
        shorts = [100 - g] + [r["avg_short"] * 100 for r in rows]
        heights = [0.95] + [0.62] * len(rows)

        fig, ax = plt.subplots(figsize=(8, max(2.8, 0.62 * len(rows) + 1.6)), dpi=110)
        fig.patch.set_facecolor("#141821")
        ax.set_facecolor("#141821")
        y = list(range(len(rows), -1, -1))
        for yi, l, s, h in zip(y, longs, shorts, heights):
            ax.barh(yi, l, color="#3fb950", height=h)
            ax.barh(yi, s, left=l, color="#f85149", height=h)
        ax.set_yticks(y)
        ax.set_yticklabels(names, color="#e6edf3", fontsize=12)
        ax.set_xlim(0, 100)
        ax.set_xticks([0, 25, 50, 75, 100])
        ax.axvline(50, color="#f2cc60", linewidth=1.0, linestyle="--")
        for yi, l, s in zip(y, longs, shorts):
            ax.text(l / 2, yi, f"{l:.0f}", va="center", ha="center",
                    fontsize=12, color="#0b0e13", fontweight="bold")
            ax.text(l + s / 2, yi, f"{s:.0f}", va="center", ha="center",
                    fontsize=12, color="#0b0e13", fontweight="bold")
        msk_t = datetime.now(timezone(timedelta(hours=3)))
        ax.set_title(f"Куда толпа: лонг/шорт по биржам · {msk_t.strftime('%d.%m %H:%M')} МСК",
                     color="#e6edf3", fontsize=12)
        ax.grid(color="#2d333b", axis="x", linewidth=0.6)
        for spine in ax.spines.values():
            spine.set_color("#2d333b")
        ax.tick_params(colors="#8b949e", labelsize=9)
        ax.text(0.01, -0.06, "зелёный — лонг · красный — шорт", transform=ax.transAxes,
                ha="left", va="top", fontsize=8, color="#8b949e")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf.getvalue()
    except Exception as e:
        log.error("build_ratio_chart: %s: %s", e.__class__.__name__, e)
        return None


def ratio_task():
    """Для задачи и команды /ratio: (текст, png_bytes или None)."""
    try:
        rows = collect()
    except Exception as e:
        log.error("ratio collect: %s", e)
        return None, None
    return ratio_text(rows), build_ratio_chart(rows)
