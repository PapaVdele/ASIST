"""Фьючерсы и klines: Binance -> фоллбеки Bybit / CoinGecko + ретраи.

fapi.binance.com из раннеров GitHub иногда недоступен (гео-ограничения/сбои) —
поэтому каждый запрос дублирован альтернативным источником. Отчёт честно
показывает, какой источник сработал.
поэтому каждый запрос дублирован альтернативным источником. Отчёт честно
показывает, какой источник сработал. v6: у klines третий фоллбек — CoinGecko
market_chart: 1h — часовые точки, 1d — суточные свечи из часовых точек
(реальные минимумы дня), 1w — недельные свечи из дневных.
"""
import logging
import time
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


CG_IDS = {"BTCUSDT": "bitcoin", "ETHUSDT": "ethereum", "SOLUSDT": "solana", "HYPEUSDT": "hyperliquid"}


def _cg_market_chart(cg_id, days):
    """CoinGecko market_chart с паузами (лимиты бесплатного API ценны)."""
    url = f"https://api.coingecko.com/api/v3/coins/{cg_id}/market_chart"
    last = None
    for i in range(3):
        r = None
        try:
            time.sleep(2)
            r = requests.get(url, params={"vs_currency": "usd", "days": days}, timeout=30, headers=UA)
            r.raise_for_status()
            return r.json() or {}
        except Exception as e:
            last = e
            log.warning("CoinGecko market_chart %s days=%s (попытка %d/3): %s",
                        cg_id, days, i + 1, e.__class__.__name__)
            try:
                if r is not None and r.status_code == 429:
                    time.sleep(30)
                else:
                    time.sleep(3)
            except Exception:
                pass
    raise last


def _daily_candles(prices, limit):
    """Суточные свечи [ms, open, high, low, close, 0] из серии [ts, price] по UTC-дням."""
    from collections import OrderedDict
    by_day = OrderedDict()
    for ts, v in prices:
        try:
            by_day.setdefault(int(ts) // 86400000, []).append((int(ts), float(v)))
        except (TypeError, ValueError):
            continue
    rows = []
    for day, pts in by_day.items():
        vals = [v for _, v in pts]
        rows.append([pts[-1][0], vals[0], max(vals), min(vals), vals[-1], 0.0])
    return rows[-limit:] if limit else rows


def _cg_klines(symbol, interval, limit):
    """Фоллбек klines на CoinGecko: список [ms, open, high, low, close, volume]."""
    cg = CG_IDS.get(symbol)
    if not cg:
        raise ValueError(f"CoinGecko-фоллбека нет для {symbol}")
    if interval == "1h":
        days = max(2, min(30, (limit + 23) // 24 + 1))
        prices = (_cg_market_chart(cg, days).get("prices") or [])
        rows = [[int(ts), float(v), float(v), float(v), float(v), 0.0] for ts, v in prices]
        if len(rows) < 5:
            raise ValueError("мало точек истории")
        return rows[-limit:]
    if interval == "1d":
        days = max(2, min(90, limit + 2))
        prices = (_cg_market_chart(cg, days).get("prices") or [])
        if len(prices) < 5:
            raise ValueError("мало точек истории")
        return _daily_candles(prices, limit)
    if interval == "1w":
        days = max(95, min(365, limit * 7 + 7))
        prices = (_cg_market_chart(cg, days).get("prices") or [])
        if len(prices) < 40:
            raise ValueError("мало точек истории")
        daily = _daily_candles(prices, None)
        out = []
        for i in range(0, len(daily) - 6, 7):
            chunk = daily[i:i + 7]
            out.append([chunk[-1][0], chunk[0][1], max(c[2] for c in chunk),
                        min(c[3] for c in chunk), chunk[-1][4], 0.0])
        if len(out) < 5:
            raise ValueError("мало недельных свечей")
        return out
    raise ValueError(f"интервал {interval} не поддержан фоллбеком")


def klines(symbol, interval, limit):
    """Список [ms, open, high, low, close, volume]; фоллбеки Binance -> Bybit -> CoinGecko."""
    try:
        kl = _get("https://api.binance.com/api/v3/klines",
                  params={"symbol": symbol, "interval": interval, "limit": limit},
                  timeout=25) or []
        return [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in kl]
    except Exception as e:
        log.warning("Klines %s %s: Binance недоступен (%s), пробую Bybit", symbol, interval, e.__class__.__name__)
    try:
        data = _get("https://api.bybit.com/v5/market/kline",
                    params={"category": "linear", "symbol": symbol,
                            "interval": BYBIT_INTERVAL.get(interval, interval), "limit": limit},
                    timeout=25) or {}
        rows = (data.get("result") or {}).get("list") or []
        # Bybit отдаёт от свежих к старым — переворачиваем
        out = [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in reversed(rows)]
        if out:
            return out
        raise ValueError("Bybit вернул пустой список")
    except Exception as e:
        log.warning("Klines %s %s: Bybit недоступен (%s), пробую CoinGecko", symbol, interval, e.__class__.__name__)
        return _cg_klines(symbol, interval, limit)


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
