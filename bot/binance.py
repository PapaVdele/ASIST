import logging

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
