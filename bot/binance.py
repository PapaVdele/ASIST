import logging
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)

BASE = "https://fapi.binance.com/fapi/v1"


def _funding_all():
    r = requests.get(f"{BASE}/premiumIndex", timeout=30)
    r.raise_for_status()
    rows = r.json() or []
    out = []
    for d in rows:
        sym = d.get("symbol") or ""
        if not sym.endswith("USDT"):
            continue
        try:
            rate = float(d.get("lastFundingRate") or 0) * 100
        except (TypeError, ValueError):
            continue
        out.append((sym[:-4], rate))
    return out


def funding_extremes():
    """Экстремальные funding rates на фьючерсах. Строка отчёта или None."""
    try:
        rows = _funding_all()
    except Exception as e:
        log.error("Ошибка Binance funding: %s", e)
        return None
    if not rows:
        return None

    def fmt(pair):
        base, rate = pair
        sign = "+" if rate >= 0 else ""
        return f"{base} {sign}{rate:.3f}%"

    parts = ["🔄 Фьючерсы (Binance):"]
    for base_name, label in (("BTC", "BTC"), ("ETH", "ETH")):
        pair = next((r for r in rows if r[0] == base_name), None)
        if pair:
            _, rate = pair
            sign = "+" if rate >= 0 else ""
            parts.append(f"  {label} funding: {sign}{rate:.3f}%")

    others = [r for r in rows if r[0] not in ("BTC", "ETH")]
    top_pos = sorted(others, key=lambda x: x[1], reverse=True)[:3]
    top_neg = sorted(others, key=lambda x: x[1])[:3]
    hot = [p for p in top_pos if p[1] >= 0.05]
    cold = [p for p in top_neg if p[1] <= -0.05]
    if hot:
        parts.append("  🔥 Толпа в лонгах (funding переплачен): " + ", ".join(fmt(p) for p in hot))
        parts.append("     → при развороте возможен слив лонгов; осторожнее с покупкой")
    if cold:
        parts.append("  🥶 Толпа в шортах (funding отрицательный): " + ", ".join(fmt(p) for p in cold))
        parts.append("     → при развороте вверх возможен шорт-сквиз; для монет на дне — усилитель сигнала")
    if len(parts) == 1:
        parts.append("  Экстремумов нет — настроения толпы умеренные.")
    return "\n".join(parts)


SWEEP_SYMBOLS = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL", "HYPEUSDT": "HYPE"}


def sweep_report(symbols=None, days=30):
    """Снятия ликвидности: дневной прокол минимума предыдущего дня с возвратом."""
    import requests as _requests
    out = ["🧹 Снятия ликвидности (свипы) за последние %d дней:" % days]
    found = False
    for sym, name in (symbols or SWEEP_SYMBOLS).items():
        try:
            r = _requests.get(
                "https://api.binance.com/api/v3/klines",
                params={"symbol": sym, "interval": "1d", "limit": days + 1},
                timeout=25,
            )
            r.raise_for_status()
            kl = r.json()
        except Exception as e:
            out.append(f"  {name}: данные недоступны ({e.__class__.__name__})")
            continue
        lows = [float(k[3]) for k in kl]
        closes = [float(k[4]) for k in kl]
        times = [int(k[0]) for k in kl]
        for i in range(1, len(lows)):
            if lows[i] < lows[i - 1] and closes[i] > lows[i - 1]:
                d = datetime.fromtimestamp(times[i] / 1000, tz=timezone.utc).strftime("%d.%m")
                bounce = (closes[i] / lows[i] - 1) * 100
                out.append(f"  {name} {d}: пробил {lows[i-1]:,.2f} -> закрытие {closes[i]:,.2f} (+{bounce:.1f}%)".replace(",", " "))
                found = True
    if not found:
        out.append("  свежих чистых свипов нет — цена держится выше последних снятий.")
    out.append("\nСвип = снятие ликвидности: пробой поддержек выносит стопы, затем цена возвращается. Часто предвещает разворот.")
    return "\n".join(out)
