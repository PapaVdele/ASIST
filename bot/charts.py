import io
import logging
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import requests

try:
    from . import magnets
except Exception:
    magnets = None

log = logging.getLogger(__name__)

CG_URL = "https://api.coingecko.com/api/v3/coins/{cid}/market_chart"


def _history(cid, days=90):
    r = requests.get(
        CG_URL.format(cid=cid),
        params={"vs_currency": "usd", "days": days},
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
               label=f"Сигнал: ${entry_price:,.6g}")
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

def build_whale_chart(rows):
    """Тёмный горизонтальный график: нереализованный PnL позиций китов. bytes или None."""
    try:
        rows = [r for r in (rows or [])
                if isinstance(r, dict) and r.get("pnl") is not None and abs(_num2(r.get("pnl"))) > 1]
        if not rows:
            return None
        labels = [f"{r.get('label', '?')} · {r.get('coin', '?')} {r.get('side', '?')}" for r in rows]
        vals = [float(r["pnl"]) / 1e6 for r in rows]
        order = sorted(range(len(vals)), key=lambda i: vals[i])
        labels = [labels[i] for i in order]
        vals = [vals[i] for i in order]
        colors = ["#3fb950" if v >= 0 else "#f85149" for v in vals]

        fig, ax = plt.subplots(figsize=(8, max(2.4, 0.55 * len(vals))), dpi=110)
        fig.patch.set_facecolor("#141821")
        ax.set_facecolor("#141821")
        bars = ax.barh(labels, vals, color=colors, height=0.62)
        span = max(abs(v) for v in vals) or 1.0
        ax.set_xlim(-span * 1.3, span * 1.3)
        for b, v in zip(bars, vals):
            x = v + span * 0.02 if v >= 0 else v - span * 0.02
            ha = "left" if v >= 0 else "right"
            sign = "+" if v >= 0 else ""
            ax.text(x, b.get_y() + b.get_height() / 2, f"${sign}{v:,.2f} млн",
                    va="center", ha=ha, fontsize=9, color="#e6edf3")
        ax.axvline(0, color="#8b949e", linewidth=0.8)
        ax.set_title("Киты Hyperliquid — нереализованный PnL", color="#e6edf3", fontsize=12)
        ax.grid(color="#2d333b", axis="x", linewidth=0.6)
        for spine in ax.spines.values():
            spine.set_color("#2d333b")
        ax.tick_params(colors="#8b949e", labelsize=9)
        from datetime import timedelta
        msk = datetime.now(timezone(timedelta(hours=3)))
        ax.text(0.99, -0.15, f"{msk.strftime('%d.%m %H:%M')} МСК · не копируй вслепую",
                transform=ax.transAxes, ha="right", fontsize=8, color="#8b949e")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf.getvalue()
    except Exception as e:
        log.error("build_whale_chart: %s: %s", e.__class__.__name__, e)
        return None


def _num2(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def build_gold_chart(days=90, st=None):
    """PNG: цена BTC за 90 дней + магниты ликвидаций (лонг/шорт) + текущая цена.
    Для алерта «Золотая зона». Возвращает bytes или None."""
    try:
        xs, ys = _history("bitcoin", days)
    except Exception as e:
        log.error("Ошибка золотого графика: %s", e)
        return None
    levels = []
    for coin, kind, level, note in (magnets._rows() if magnets else []):
        if coin != "BTC":
            continue
        levels.append((kind, float(level), note))
    # свежие автомагниты OKX за 24ч приоритетнее годовой карты Coinglass
    auto = (st or {}).get("magnets_auto") or {}
    if auto.get("date") == datetime.now(timezone.utc).date().isoformat() and (auto.get("levels") or {}).get("BTC"):
        auto_btc = []
        for kind, ls in (auto.get("levels") or {}).get("BTC", {}).items():
            for lv in ls:
                auto_btc.append((kind, float(lv), "OKX 24ч"))
        if auto_btc:
            levels = auto_btc
    # ближайшие к цене 4 уровня, чтобы не засорять график
    last = ys[-1] if ys else 0
    levels = sorted(levels, key=lambda lv: abs(lv[1] - last))[:4]

    fig, ax = plt.subplots(figsize=(8, 4.4), dpi=110)
    fig.patch.set_facecolor("#141821")
    ax.set_facecolor("#141821")
    ax.plot(xs, ys, color="#58a6ff", linewidth=1.6, label="Цена BTC (90 дней)")
    for kind, level, note in levels:
        col = "#f85149" if kind == "шорт" else "#3fb950"
        ax.axhline(level, color=col, linewidth=1.0, linestyle="--",
                   label="Магнит %s $%s (%s)" % (kind, f"{level:,.0f}".replace(",", " "), note))
    ax.scatter([xs[-1]], [ys[-1]], color="#e3b341", zorder=5, s=45,
               label="Сейчас $%s" % f"{ys[-1]:,.0f}".replace(",", " "))
    ax.set_title("BTC — золотая зона: цена у магнита ликвидаций", color="#e6edf3", fontsize=12)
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


def build_flow_week_chart(rows):
    """v19.14.16: карта недели — покупки и продажи китов по дням. bytes или None."""
    try:
        from datetime import timedelta
        rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("date")]
        if len(rows) < 3:
            return None
        rows = rows[-7:]
        labels = []
        buys = []
        sells = []
        for r in rows:
            try:
                d = datetime.strptime(str(r["date"]), "%Y-%m-%d")
            except ValueError:
                continue
            labels.append(d.strftime("%d.%m"))
            buys.append((r.get("buy") or 0) / 1e6)
            sells.append((r.get("sell") or 0) / 1e6)
        if not labels:
            return None
        x = list(range(len(labels)))
        w = 0.38
        fig, ax = plt.subplots(figsize=(8, 4.2), dpi=110)
        fig.patch.set_facecolor("#141821")
        ax.set_facecolor("#141821")
        ax.bar([i - w / 2 for i in x], buys, width=w, color="#3fb950", label="купили")
        ax.bar([i + w / 2 for i in x], sells, width=w, color="#f85149", label="продали")
        for i, (b, s) in enumerate(zip(buys, sells)):
            top = max(b, s)
            if top > 0:
                ax.text(i, top * 1.04, "$%s" % _num2(top * 1e6),
                        ha="center", fontsize=8, color="#8b949e")
        ax.set_xticks(x)
        ax.set_xticklabels(labels)
        ax.set_title("Китовый поток недели — покупки против продаж", color="#e6edf3", fontsize=12)
        ax.set_ylabel("$ млн", color="#8b949e", fontsize=9)
        ax.grid(color="#2d333b", axis="y", linewidth=0.6)
        for spine in ax.spines.values():
            spine.set_color("#2d333b")
        ax.tick_params(colors="#8b949e", labelsize=9)
        leg = ax.legend(facecolor="#141821", edgecolor="#2d333b", fontsize=9)
        for t in leg.get_texts():
            t.set_color("#e6edf3")
        msk = datetime.now(timezone(timedelta(hours=3)))
        ax.text(0.99, -0.18, f"{msk.strftime('%d.%m %H:%M')} МСК · не копируй вслепую",
                transform=ax.transAxes, ha="right", fontsize=8, color="#8b949e")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        return buf.getvalue()
    except Exception as e:
        log.error("build_flow_week_chart: %s: %s", e.__class__.__name__, e)
        return None
