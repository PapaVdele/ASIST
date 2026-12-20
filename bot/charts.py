import io
import logging
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import requests

log = logging.getLogger(__name__)

CG_URL = "https://api.coingecko.com/api/v3/coins/{cid}/market_chart"


def _history(cid, days=90):
    r = requests.get(
        CG_URL.format(cid=cid),
        params={"vs_currency": "usd", "days": days, "interval": "daily"},
        timeout=30,
    )
    r.raise_for_status()
    prices = r.json().get("prices") or []
    if len(prices) < 5:
        raise ValueError("мало точек истории")
    xs = [datetime.fromtimestamp(p[0] / 1000, tz=timezone.utc) for p in prices]
    ys = [p[1] for p in prices]
    return xs, ys


def build_signal_chart(cid, name, entry_price, days=90):
    """PNG истории цены с отметкой точки сигнала. Возвращает bytes или None."""
    try:
        xs, ys = _history(cid, days)
    except Exception as e:
        log.error("Ошибка графика для %s: %s", cid, e)
        return None
    if entry_price <= 0:
        entry_price = ys[-1]

    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=110)
    fig.patch.set_facecolor("#141821")
    ax.set_facecolor("#141821")
    ax.plot(xs, ys, color="#58a6ff", linewidth=1.6, label="Цена (90 дней)")
    ax.axhline(entry_price, color="#f2cc60", linewidth=1.1, linestyle="--",
               label=f"Сигнал: {entry_price:,.6g}$")
    ax.scatter([xs[-1]], [ys[-1]], color="#3fb950", zorder=5, s=28, label="Сейчас")
    ax.set_title(f"{name} — от точки сигнала", color="#e6edf3", fontsize=12)
    ax.grid(color="#2d333b", linewidth=0.6)
    for spine in ax.spines.values():
        spine.set_color("#2d333b")
    ax.tick_params(colors="#8b949e", labelsize=8)
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(20)
    leg = ax.legend(loc="upper left", fontsize=8, facecolor="#1c2128", edgecolor="#2d333b")
    for text in leg.get_texts():
        text.set_color("#c9d1d9")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


def build_gold_chart(cid, name, price, levels=None, days=90):
    """PNG «золотой зоны»: цена 90 дней + ближайшие магниты лонгов + текущая отметка."""
    try:
        xs, ys = _history(cid, days)
    except Exception as e:
        log.error("Ошибка gold-графика для %s: %s", cid, e)
        return None
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=110)
    fig.patch.set_facecolor("#141821")
    ax.set_facecolor("#141821")
    ax.plot(xs, ys, color="#58a6ff", linewidth=1.6, label=f"Цена {name} ({days} дней)")
    for lvl in list(levels or [])[:3]:
        ax.axhline(lvl, color="#f2cc60", linewidth=1.0, linestyle=":",
                   label=f"Магнит лонгов {lvl:,.6g}$")
    if price:
        ax.axhline(price, color="#3fb950", linewidth=0.8, linestyle="--", alpha=0.6)
    ax.scatter([xs[-1]], [ys[-1]], color="#3fb950", zorder=5, s=30, label="Сейчас")
    ax.set_title(f"{name} — золотая зона", color="#e6edf3", fontsize=12)
    ax.grid(color="#2d333b", linewidth=0.6)
    for spine in ax.spines.values():
        spine.set_color("#2d333b")
    ax.tick_params(colors="#8b949e", labelsize=8)
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(20)
    leg = ax.legend(loc="upper left", fontsize=8, facecolor="#1c2128", edgecolor="#2d333b")
    for text in leg.get_texts():
        text.set_color("#c9d1d9")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()
