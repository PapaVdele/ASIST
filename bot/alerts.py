
import logging
import random
from datetime import datetime, timedelta, timezone

from . import config

log = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))


def parse_iso(s):
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def anomaly_alerts(st, data):
    if not data["all_coins"]:
        return None
    blocks = []
    now_utc = datetime.now(timezone.utc)
    msk_hour = now_utc.astimezone(MSK).hour
    is_night = msk_hour < 10 or msk_hour >= 22
    min_monets = 4 if is_night else 2
    min_change = 5
    min_volume_diff = 5

    last_alerts = st.setdefault("last_alerts", {})

    # Анализ прошлых сигналов
    past_analysis = ""
    for coin_id, info in list(last_alerts.items()):
        if not isinstance(info, dict):
            continue
        history = info.get("history") or []
        if len(history) < 2:
            continue
        changes = []
        for i in range(1, len(history)):
            prev_price, curr_price = history[i - 1]["price"], history[i]["price"]
            if prev_price > 0:
                changes.append((curr_price - prev_price) / prev_price * 100)
        if changes:
            avg_change = sum(changes) / len(changes)
            if abs(avg_change) > 5:
                coin_name = next((c["name"] for c in data["all_coins"] if c["id"] == coin_id), coin_id.upper())
                first, lastp = history[0]["price"], history[-1]["price"]
                total_change = ((lastp - first) / first * 100) if first > 0 else 0
                direction = "рост" if avg_change > 0 else "падение"
                past_analysis += (
                    f"По истории {coin_name} ({len(history) - 1} сигналов): среднее {direction} "
                    f"{abs(avg_change):.2f}% на сигнал, общий {total_change:+.2f}% от первого. "
                    f"{random.choice(config.analysis_comments)}\n"
                )
    if past_analysis:
        past_analysis = (
            "Анализ прошлых сигналов (только значимые изменения >5%):\n"
            + past_analysis + "\n"
        )

    for coin in data["all_coins"]:
        volume = coin.get("total_volume", 0)
        price_change = coin.get("price_change_percentage_24h") or 0
        market_cap = coin.get("market_cap") or 1
        ath_change = coin.get("ath_change_percentage") or 0
        price = coin.get("current_price") or 0
        coin_id = coin["id"]
        if not (volume > 10_000_000 and market_cap > 100_000_000 and price > 0.001 and ath_change < -70):
            continue

        coin_data = last_alerts.get(coin_id, {"history": []})
        if not isinstance(coin_data, dict):
            coin_data = {"history": []}
        history = coin_data.get("history") or []
        entry = {"t": now_utc.isoformat(timespec="seconds"), "price": price}
        history.append(entry)

        long_fomo = ""
        for prev in history[:-1]:
            prev_dt = parse_iso(prev["t"])
            if prev_dt is None:
                continue
            time_diff = now_utc - prev_dt.replace(tzinfo=prev_dt.tzinfo)
            days = time_diff.days
            if days <= 0:
                continue
            diff_percent = ((price - prev["price"]) / prev["price"]) * 100 if prev["price"] > 0 else 0
            if abs(diff_percent) > 20:
                months = days // 30
                weeks = days // 7
                period = f"{months} месяц(а)" if months > 0 else f"{weeks} недел(и)" if weeks > 0 else f"{days} день(дня)"
                direction = "Рост" if diff_percent > 0 else "Падение"
                long_fomo += (
                    f"{direction} на {abs(diff_percent):.2f}% за {period} "
                    f"(с ${'{:,.2f}'.format(prev['price'])} до ${'{:,.2f}'.format(price)})! "
                    f"{random.choice(config.analysis_comments)}\n"
                )

        fomo = ""
        status = ""
        if len(history) > 1:
            last_entry = history[-2]
            last_dt = parse_iso(last_entry["t"])
            time_diff = (now_utc - last_dt) if last_dt else timedelta(hours=99)
            if time_diff < timedelta(hours=3):
                history.pop()
                continue
            price_diff = ((price - last_entry["price"]) / last_entry["price"]) * 100 if last_entry["price"] > 0 else 0
            last_volume = coin_data.get("last_volume", 0)
            volume_diff = ((volume - last_volume) / last_volume) * 100 if last_volume > 0 else 0
            if abs(price_diff) < min_change and abs(volume_diff) < min_volume_diff:
                history.pop()
                continue
            hours = time_diff.total_seconds() / 3600
            period_str = f"{int(hours)} часов" if hours < 48 else f"{int(hours // 24)} дней"
            price_str = (
                f"{price_diff:+.2f}% за {period_str} от прошлого сигнала "
                f"(было ${'{:,.2f}'.format(last_entry['price'])})"
            )
            volume_str = f"{volume_diff:+.2f}% за {period_str} (было ${last_volume:,.0f})"
            status = (
                "сигнал усиливается \U0001F525"
                if price_diff > 0 and volume_diff > 0
                else "сигнал слабеет ⚠️"
            )
            if price_diff > 10:
                fomo = (
                    f"От прошлого сигнала {coin['name']} +{price_diff:+.2f}% к цене и "
                    f"{volume_diff:+.2f}% объёма. {random.choice(config.alert_phrases)}"
                )
            elif price_diff < -10:
                fomo = (
                    f"От прошлого сигнала {coin['name']} {price_diff:+.2f}% к цене... "
                    f"Объём держится. {random.choice(config.alert_phrases)}"
                )
        else:
            if not (-15 < price_change < 12 and volume > market_cap * 0.1):
                history.pop()
                continue
            price_str = f"{price_change:+.2f}% за 24ч"
            percent_market = round(volume / market_cap * 100)
            volume_str = f"{percent_market}% market_cap"
            status = "новый сигнал — возможная аккумуляция!"

        hype_flag = ""
        if coin in data["top_growth"] and volume > market_cap * 0.15:
            hype_flag = "Хайп в соцсетях растёт! \U0001F525"

        humor = "" if fomo else random.choice(config.alert_phrases)
        reason = (
            f"Выбран за высокий объём > {round(volume / market_cap * 100)}% market_cap, "
            f"на дне {ath_change:.1f}% от ATH."
        )
        block = f"🚨 АНОМАЛЬНЫЙ ОБЪЁМ — {status} 🚨\n\n"
        block += f"{coin['name']} ({coin['symbol'].upper()})\n"
        block += f"Цена: ${'{:,.2f}'.format(price)} ({price_str})\n"
        block += f"Объём 24h: ${volume:,.0f} ({volume_str})\n"
        block += "Надёжный аккумулятор на дне — киты грузят, ждут мощного отскока.\n"
        if ath_change < -80:
            block += f"На дне: {ath_change:.1f}% от ATH \U0001F525\n"
        block += f"Причина отбора: {reason}\n"
        block += long_fomo + fomo
        if hype_flag:
            block += hype_flag + "\n"
        block += f"\n{humor}\n"
        block += "Подробности: CoinGecko"
        blocks.append(block)

        last_alerts[coin_id] = {"history": history, "last_volume": volume}
        if len(blocks) >= 3:
            break

    if len(blocks) < min_monets:
        return None
    full_msg = "🚨 Свежие аккумуляторы с аномальным объёмом — киты в деле! 🚨\n\n"
    full_msg += past_analysis
    full_msg += "\n\n".join(blocks)
    return full_msg


def past_analysis(st, data):
    last_alerts = st.get("last_alerts") or {}
    now_utc = datetime.now(timezone.utc)
    week_ago = now_utc - timedelta(days=7)
    msg = "📈 Анализ прошлых сигналов за неделю (только значимые >5%):\n\n"
    found = False
    for coin_id, info in last_alerts.items():
        if not isinstance(info, dict):
            continue
        history = info.get("history") or []
        if len(history) < 2:
            continue
        parsed = []
        for h in history:
            dt = parse_iso(h["t"])
            if dt is not None:
                parsed.append((dt, h["price"]))
        parsed.sort()
        week_history = [p for p in parsed if p[0] > week_ago]
        if len(week_history) > 1:
            first_price = week_history[0][1]
            last_price = week_history[-1][1]
            if first_price > 0:
                change = (last_price - first_price) / first_price * 100
                if abs(change) > 5:
                    coin_name = next(
                        (c["name"] for c in data["all_coins"] if c["id"] == coin_id),
                        coin_id.upper(),
                    )
                    direction = "рост" if change > 0 else "падение"
                    msg += (
                        f"{coin_name}: {abs(change):.2f}% {direction} за неделю "
                        f"(с ${'{:,.2f}'.format(first_price)} до ${'{:,.2f}'.format(last_price)}). "
                        f"{random.choice(config.analysis_comments)}\n"
                    )
                    found = True
    if not found:
        return None
    msg += "\nПодробности: CoinGecko"
    return msg
