"""Фьючерсы и klines: Binance -> фоллбеки Bybit / CoinGecko + ретраи.

fapi.binance.com из раннеров GitHub иногда недоступен (гео-ограничения/сбои) —
поэтому каждый запрос дублирован альтернативным источником. Отчёт честно
показывает, какой источник сработал.
"""
import logging
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)

UA = {"User-Agent": "Mozilla/5.0 (crypto-assist bot)"}


def _get(url, params=None, timeout=30, tries=3):
    """GET с ретраями. Возвращает json или поднимает последнее исключение."""
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, timeout=timeout, headers=UA)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            log.warning("GET %s попытка %d/%d: %s", url, i + 1, tries, e.__class__.__name__)
    raise last


# ---------- funding ----------

def _funding_binance():
    rows = _get("https://fapi.binance.com/fapi/v1/premiumIndex", timeout=30) or []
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


def _funding_bybit():
    data = _get("https://api.bybit.com/v5/market/tickers", params={"category": "linear"}, timeout=30) or {}
    out = []
    for d in (data.get("result") or {}).get("list") or []:
        sym = d.get("symbol") or ""
        if not sym.endswith("USDT"):
            continue
        try:
            rate = float(d.get("fundingRate") or 0) * 100
        except (TypeError, ValueError):
            continue
        out.append((sym[:-4], rate))
    return out


def _funding_okx():
    """OKX funding rate по четырём основным монетам."""
    out = []
    for base in ("BTC", "ETH", "SOL", "HYPE"):
        d = _get("https://www.okx.com/api/v5/public/funding-rate",
                 params={"instId": base + "-USDT-SWAP"}, timeout=25) or {}
        if d.get("code") != "0":
            continue
        rows = d.get("data") or []
        if rows:
            out.append((base, float(rows[0]["fundingRate"]) * 100))
    return out


def _funding_coingecko():
    rows = _get("https://api.coingecko.com/api/v3/derivatives", timeout=30) or []
    out = []
    for d in rows:
        sym = (d.get("symbol") or "").upper().replace("-", "")
        base = sym[:-4] if sym.endswith("USDT") else sym
        if not base:
            continue
        try:
            rate = float(d.get("funding_rate") or 0) * 100
        except (TypeError, ValueError):
            continue
        out.append((base, rate))
    return out


FUNDING_SOURCES = [
    ("Binance", _funding_binance),
    ("Bybit", _funding_bybit),
    ("OKX", _funding_okx),
    ("CoinGecko", _funding_coingecko),
]


def funding_extremes():
    """Экстремальные funding rates на фьючерсах. Строка отчёта или None."""
    rows = None
    for name, fn in FUNDING_SOURCES:
        try:
            rows = fn()
            if rows:
                source = name
                break
        except Exception as e:
            log.warning("Funding источник %s недоступен: %s", name, e.__class__.__name__)
    if not rows:
        log.error("Funding: все источники недоступны")
        return None

    def fmt(pair):
        base, rate = pair
        sign = "+" if rate >= 0 else ""
        return f"{base} {sign}{rate:.3f}%"

    parts = [f"🔄 Фьючерсы ({source}):"]
    for base_name, label in (("BTC", "BTC"), ("ETH", "ETH"), ("SOL", "SOL"), ("HYPE", "HYPE")):
        pair = next((r for r in rows if r[0] == base_name), None)
        if pair:
            _, rate = pair
            sign = "+" if rate >= 0 else ""
            parts.append(f"  {label} funding: {sign}{rate:.3f}%")

    others = [r for r in rows if r[0] not in ("BTC", "ETH", "SOL", "HYPE")]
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


# ---------- klines с фоллбеком ----------

BYBIT_INTERVAL = {"1h": "60", "1d": "D", "1w": "W"}


OKX_BAR = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D", "1w": "1W"}


def _okx_inst(symbol):
    return symbol.replace("USDT", "-USDT")


def _okx_candles(symbol, interval, limit):
    """OKX candles: строки [ts,o,h,l,c,vol,...] от свежих к старым -> [ms,o,h,l,c,vol]."""
    data = _get("https://www.okx.com/api/v5/market/candles",
                params={"instId": _okx_inst(symbol), "bar": OKX_BAR.get(interval, interval),
                        "limit": min(limit, 300)},
                timeout=25) or {}
    if data.get("code") != "0":
        raise ValueError("OKX отказался: " + str(data.get("msg")))
    rows = data.get("data") or []
    out = []
    for k in reversed(rows):
        out.append([int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])])
    return out


def klines(symbol, interval, limit):
    """Список [ms, open, high, low, close, volume]; фоллбек Binance -> OKX -> Bybit.

    Binance и Bybit режут 451 на IP GitHub-раннеров, поэтому OKX обязателен.
    """
    try:
        kl = _get("https://api.binance.com/api/v3/klines",
                  params={"symbol": symbol, "interval": interval, "limit": limit},
                  timeout=25) or []
        return [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in kl]
    except Exception as e:
        log.warning("Klines %s %s: Binance недоступен (%s), пробую OKX", symbol, interval, e.__class__.__name__)
    try:
        return _okx_candles(symbol, interval, limit)
    except Exception as e:
        log.warning("Klines %s %s: OKX недоступен (%s), пробую Bybit", symbol, interval, e.__class__.__name__)
    data = _get("https://api.bybit.com/v5/market/kline",
                params={"category": "linear", "symbol": symbol,
                        "interval": BYBIT_INTERVAL.get(interval, interval), "limit": limit},
                timeout=25) or {}
    rows = (data.get("result") or {}).get("list") or []
    # Bybit отдаёт от свежих к старым — переворачиваем
    return [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in reversed(rows)]


SWEEP_SYMBOLS = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL", "HYPEUSDT": "HYPE"}


def sweep_report(symbols=None, days=30):
    """Снятия ликвидности: дневной прокол минимума предыдущего дня с возвратом."""
    out = ["🧹 Снятия ликвидности (свипы) за последние %d дней:" % days]
    found = False
    for sym, name in (symbols or SWEEP_SYMBOLS).items():
        try:
            kl = klines(sym, "1d", days + 1)
        except Exception as e:
            out.append(f"  {name}: данные недоступны ({e.__class__.__name__})")
            continue
        lows = [k[3] for k in kl]
        closes = [k[4] for k in kl]
        times = [k[0] for k in kl]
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
