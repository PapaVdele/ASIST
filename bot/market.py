
import logging
import random
import time

import requests

from . import config

log = logging.getLogger(__name__)

_cache = None


def get_crypto_data():
    global _cache
    if _cache is not None:
        return _cache
    for attempt in range(3):
        try:
            price_url = (
                "https://api.coingecko.com/api/v3/simple/price"
                "?ids=bitcoin,ethereum,solana,hyperliquid&vs_currencies=usd&include_24hr_change=true"
            )
            price_data = requests.get(price_url, timeout=30).json()
            btc = price_data.get("bitcoin", {})
            eth = price_data.get("ethereum", {})
            sol = price_data.get("solana", {})
            hype = price_data.get("hyperliquid", {})
            markets_url = (
                "https://api.coingecko.com/api/v3/coins/markets"
                "?vs_currency=usd&order=market_cap_desc&per_page=250&page=1"
                "&price_change_percentage=24h"
            )
            all_coins = requests.get(markets_url, timeout=30).json()
            if not isinstance(all_coins, list):
                raise ValueError("CoinGecko вернул не список")
            filtered = [c for c in all_coins if not is_stable(c)]
            sorted_growth = sorted(
                filtered, key=lambda x: x.get("price_change_percentage_24h") or 0, reverse=True
            )
            sorted_drop = sorted(
                filtered, key=lambda x: x.get("price_change_percentage_24h") or 0
            )
            _cache = {
                "btc_price": btc.get("usd", 0),
                "btc_change": round(btc.get("usd_24h_change") or 0, 2),
                "eth_price": eth.get("usd", 0),
                "eth_change": round(eth.get("usd_24h_change") or 0, 2),
                "sol_price": sol.get("usd", 0),
                "sol_change": round(sol.get("usd_24h_change") or 0, 2),
                "hype_price": hype.get("usd", 0),
                "hype_change": round(hype.get("usd_24h_change") or 0, 2),
                "all_coins": filtered,
                "top_growth": sorted_growth[:5],
                "top_drop": sorted_drop[:5],
            }
            return _cache
        except Exception as e:
            log.error("Ошибка CoinGecko (попытка %s/3): %s", attempt + 1, e)
            time.sleep(2)
    log.error("Все попытки CoinGecko провалились")
    _cache = {"all_coins": [], "top_growth": [], "top_drop": []}
    return _cache


def is_stable(coin):
    symbol = (coin.get("symbol") or "").upper()
    name = (coin.get("name") or "").lower()
    return any(kw in symbol or kw in name for kw in config.STABLE_KEYWORDS)


def format_price(price):
    if not price:
        return "$?"
    if price < 1:
        return f"${price:.8f}".rstrip("0").rstrip(".")
    return f"${price:,.2f}"


def top_cap(data, n=10):
    if not data["all_coins"]:
        return "⚠️ Проблема с данными — попробуй позже"
    msg = f"🏆 Топ-{n} по капитализации (без стейблов):\n\n"
    top = sorted(data["all_coins"], key=lambda x: x.get("market_cap") or 0, reverse=True)[:n]
    for i, coin in enumerate(top, 1):
        msg += (
            f"{i}. {coin['name']} ({coin['symbol'].upper()}) — "
            f"${coin['market_cap']:,.0f} ({format_price(coin['current_price'])})\n"
        )
    msg += "\nИсточник: CoinGecko"
    return msg


MIN_MOVE_PCT = 2.0  # % — движения мельче не новость


def top_growth(data, n=10):
    if not data["all_coins"]:
        return "⚠️ Проблема с данными — попробуй позже"
    movers = [c for c in data["all_coins"] if (c.get("price_change_percentage_24h") or 0) >= MIN_MOVE_PCT]
    movers.sort(key=lambda x: x.get("price_change_percentage_24h") or 0, reverse=True)
    movers = movers[:n]
    if not movers:
        return "🚀 Тихо: ростушек больше 2% за сутки нет. Рынок в боку — гоняться за пылью не будем."
    msg = f"🚀 Ростушки (от +2% за 24ч, всего {len(movers)}):\n\n"
    for i, coin in enumerate(movers, 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.1f}% ({format_price(coin['current_price'])})\n"
    msg += "\nИсточник: CoinGecko"
    return msg


def top_drop(data, n=10):
    if not data["all_coins"]:
        return "⚠️ Проблема с данными — попробуй позже"
    movers = [c for c in data["all_coins"] if (c.get("price_change_percentage_24h") or 0) <= -MIN_MOVE_PCT]
    movers.sort(key=lambda x: x.get("price_change_percentage_24h") or 0)
    movers = movers[:n]
    if not movers:
        return "📉 Тихо: падений больше 2% за сутки нет. Стакан спокойный — и хорошо."
    msg = f"📉 Падальщики (от −2% за 24ч, всего {len(movers)}):\n\n"
    for i, coin in enumerate(movers, 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.1f}% ({format_price(coin['current_price'])})\n"
    msg += "\nИсточник: CoinGecko"
    return msg


def daily_report(data):
    if not data["all_coins"]:
        return "⚠️ Проблема с данными — отчёт позже"
    msg = random.choice(config.daily_report_titles) + "\n\n"
    msg += "Основные:\n"
    msg += f"🟠 BTC: ${data['btc_price']:,} {data['btc_change']:+.2f}%\n"
    msg += f"🔷 ETH: ${data['eth_price']:,} {data['eth_change']:+.2f}%\n"
    msg += f"🟣 SOL: ${data['sol_price']:,} {data['sol_change']:+.2f}%\n\n"
    msg += "🚀 Топ-3 роста:\n"
    for i, coin in enumerate(data["top_growth"][:3], 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.2f}% ({format_price(coin['current_price'])})\n"
    msg += "\n📉 Топ-3 падения:\n"
    for i, coin in enumerate(data["top_drop"][:3], 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.2f}% ({format_price(coin['current_price'])})\n"
    msg += "\nИсточник: CoinGecko"
    return msg


def final_report(data):
    if not data["all_coins"]:
        return "⚠️ Проблема с данными — финальный отчёт позже"
    msg = "📊 Финальный отчёт за день — лидеры роста и дна:\n\n"
    msg += "🚀 Топ-5 роста за 24ч:\n"
    for i, coin in enumerate(data["top_growth"], 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.2f}% ({format_price(coin['current_price'])})\n"
    msg += "\n📉 Топ-5 падения за 24ч:\n"
    for i, coin in enumerate(data["top_drop"], 1):
        change = coin.get("price_change_percentage_24h") or 0
        msg += f"{i}. {coin['name']} ({coin['symbol'].upper()}) — {change:+.2f}% ({format_price(coin['current_price'])})\n"
    msg += f"\n{random.choice(config.final_report_phrases)}"
    msg += "\nИсточник: CoinGecko"
    return msg
