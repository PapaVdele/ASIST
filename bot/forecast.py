"""Прогноз дня (v16): голосование сигналов + сам-аудит + статистика.

Каждый сигнал голосует ВВЕРХ (+) / ВНИЗ (-) / ВОЗДЕРЖАЛСЯ (0) с весом из
config.FORECAST_WEIGHTS (правятся прямо на GitHub). Сумма голосов выше порога
= бычий день, ниже = медвежий, между = флэт. На следующий день daily
аудитирует вчерашний прогноз и пишет счёт. По каждому сигналу копится личный
winrate — после 20 голосов веса автоматически подкручиваются (x1.2 / x0.8).

Фон и упражнение в честном учёте, не инвестрекомендация.
"""
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from . import binance, config, magnets, momentum

log = logging.getLogger(__name__)

THRESHOLD = getattr(config, "FORECAST_THRESHOLD", 2.0)
FLAT_PCT = getattr(config, 'FORECAST_FLAT_BAND', 0.5)

DIRECTIONS = {"LONG": "\U0001F7E2 БЫЧИЙ ДЕНЬ", "SHORT": "\U0001F534 МЕДВЕЖИЙ ДЕНЬ", "FLAT": "\u26AA ФЛЭТ — наблюдаем"}


def _fng():
    try:
        import json
        import urllib.request
        req = urllib.request.Request("https://api.alternative.me/fng/?limit=2",
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8"))
        return int(d["data"][0]["value"]), int(d["data"][1]["value"])
    except Exception as e:
        log.warning("forecast fng: %s", e.__class__.__name__)
        return None, None


def _macd_votes():
    """Отдельный голос на каждую монету и таймфрейм — у каждого свой вес в config."""
    out = []
    for sym, name in momentum.SYMS:
        for interval, label in (("1d", "1D"), ("1h", "1H")):
            try:
                hist = momentum._macd_hist([k[4] for k in binance.klines(sym, interval, 60)])
            except Exception as e:
                log.warning("forecast macd %s %s: %s", name, interval, e.__class__.__name__)
                continue
            if not hist:
                continue
            v = hist[-1]
            vote = 1.0 if v > 0 else -1.0
            tail = ""
            try:
                prev = hist[-2]
                if v > 0 >= prev:
                    tail = " — разворот вверх"
                elif v < 0 <= prev:
                    tail = " — разворот вниз"
            except Exception:
                pass
            out.append((f"MACD {label} {name}", vote, f"{v:+.1f}{tail}"))
    return out


def _funding_votes():
    total, detail = 0.0, []
    okx_rates = None
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        base = sym.replace("USDT", "")
        try:
            d = binance._get("https://fapi.binance.com/fapi/v1/premiumIndex",
                             params={"symbol": sym})
            fr = float(d["lastFundingRate"]) * 100
        except Exception:
            # Binance часто даёт 451 с раннеров GitHub — фолбэк OKX
            if okx_rates is None:
                try:
                    okx_rates = {r[0]: r[1] for r in binance._funding_okx()}
                except Exception as e2:
                    log.warning("forecast funding okx: %s", e2.__class__.__name__)
                    okx_rates = {}
            if base not in okx_rates:
                log.warning("forecast funding %s: недоступен", sym)
                continue
            fr = okx_rates[base]
        total += -1.0 if fr > 0.10 else (-0.5 if fr > 0.05 else (1.0 if fr < -0.05 else 0.0))
        detail.append(base + " " + ("%+.3f%%" % fr))
    if not detail:
        return 0.0, ""
    return max(-1.0, min(1.0, total / 3.0)), ", ".join(detail)


def _ratio_votes():
    try:
        from . import ratio as _ratio
        rows = _ratio.collect()
    except Exception as e:
        log.warning("forecast ratio: %s", e.__class__.__name__)
        return 0.0, ""
    if not rows:
        return 0.0, ""
    g = sum(r["avg_long"] for r in rows) / len(rows) * 100
    vote = -1.0 if g > 60 else (-0.5 if g > 55 else (1.0 if g < 40 else 0.0))
    return vote, f"глобал лонгов {g:.0f}% по {len(rows)} монетам"


def _magnet_votes(data):
    price = (data or {}).get("btc_price", 0)
    if not price:
        return 0.0, ""
    levels = magnets.MAGNETS.get("BTC", {}).get("long") or []
    nearest, dist = None, None
    for lvl, why in levels:
        d = (price / lvl - 1) * 100
        if nearest is None or abs(d) < abs(dist):
            nearest, dist = lvl, d
    if nearest is None:
        return 0.0, ""
    if abs(dist) <= 3.0:
        vote = -1.0 if dist > 0 else 1.0
        return vote, f"цена у магнита {nearest:,.0f}$ ({dist:+.1f}%)"
    return 0.0, f"до магнита {nearest:,.0f}$ ({dist:+.1f}%)"


def _trend7(data):
    try:
        kl = binance.klines("BTCUSDT", "1d", 8)
        chg = (kl[-1][4] / kl[0][4] - 1) * 100
    except Exception as e:
        log.warning("forecast trend7: %s", e.__class__.__name__)
        return 0.0, ""
    vote = 1.0 if chg > 2.0 else (-1.0 if chg < -2.0 else 0.0)
    return vote, f"BTC за 7 дней {chg:+.1f}%"


def _taker_votes():
    note_src = ""
    try:
        d = binance._get("https://fapi.binance.com/futures/data/takerlongshortRatio",
                         params={"symbol": "BTCUSDT", "period": "1h", "limit": 1})
        r = float(d[-1]["buySellRatio"])
    except Exception as e:
        log.warning("forecast taker binance: %s", e.__class__.__name__)
        try:
            # OKX: агрегат по всем BTC-контрактам, строки [ts, sellVol, buyVol], шаг 5 минут.
            # buy = колонка 2 (проверено сверкой с эталоном Binance по часовым окнам).
            o = binance._get("https://www.okx.com/api/v5/rubik/stat/taker-volume",
                             params={"ccy": "BTC", "instType": "CONTRACTS"})
            rows = (o or {}).get("data") or []
            now_ms = time.time() * 1000
            win = [x for x in rows if int(x[0]) and now_ms - int(x[0]) <= 3600_000]
            if len(win) < 6:
                return 0.0, ""
            sell_sum = sum(float(x[1]) for x in win)
            buy_sum = sum(float(x[2]) for x in win)
            if sell_sum <= 0:
                return 0.0, ""
            r = buy_sum / sell_sum
            note_src = " (OKX)"
        except Exception as e2:
            log.warning("forecast taker okx: %s", e2.__class__.__name__)
            return 0.0, ""
    vote = 0.5 if r > 1.05 else (-0.5 if r < 0.95 else 0.0)
    return vote, f"агрессия покупателей {r:.2f}{note_src}"


def _top_votes():
    try:
        d = binance._get("https://fapi.binance.com/futures/data/topLongShortPositionRatio",
                         params={"symbol": "BTCUSDT", "period": "1h", "limit": 1})
        lp = float(d[-1]["longAccount"]) * 100
    except Exception as e:
        log.warning("forecast top: %s", e.__class__.__name__)
        return 0.0, ""
    vote = -0.5 if lp > 60 else (0.5 if lp < 45 else 0.0)
    return vote, f"топ-трейдеры в лонгах {lp:.0f}%"


def _whales_votes(st):
    """Голос китов Hyperliquid по уже найденным китам (st["whale_discovered"])."""
    found = st.get("whale_discovered") or []
    long_sum = short_sum = 0.0
    seen = 0
    for d in found:
        pos = (d or {}).get("pos") or {}
        side = pos.get("side")
        val = abs(float(pos.get("value") or 0))
        if side in ("long", "short") and val > 0:
            seen += 1
            if side == "long":
                long_sum += val
            else:
                short_sum += val
    if not seen:
        return 0.0, "киты спят или нет данных"
    net = long_sum - short_sum
    if net > 1e6:
        return 1.0, f"киты в лонгах на {long_sum/1e6:.1f} млн против шортов {short_sum/1e6:.1f} млн"
    if net < -1e6:
        return -1.0, f"киты в шортах на {short_sum/1e6:.1f} млн против лонгов {long_sum/1e6:.1f} млн"
    return 0.0, "киты сбалансированы"


def _price(data):
    price = (data or {}).get("btc_price", 0)
    if not price:
        try:
            d = binance._get("https://fapi.binance.com/fapi/v1/premiumIndex",
                             params={"symbol": "BTCUSDT"})
            price = float(d.get("markPrice") or 0)
        except Exception as e:
            log.warning("forecast price: %s", e.__class__.__name__)
    return price


def collect_votes(st, data):
    out = list(_macd_votes())
    singles = (
        ("Fear&Greed", lambda: _fng_votes()),
        ("Толпа лонг/шорт", lambda: _ratio_votes()),
        ("Funding BTC/ETH/SOL", lambda: _funding_votes()),
        ("Магнит BTC", lambda: _magnet_votes(data)),
        ("Тренд 7д BTC", lambda: _trend7(data)),
        ("Taker-агрессия BTC", lambda: _taker_votes()),
        ("Топы позиций BTC", lambda: _top_votes()),
        ("Киты Hyperliquid", lambda: _whales_votes(st)),
    )
    for name, fn in singles:
        try:
            vote, note = fn()
            out.append((name, vote, note))
        except Exception as e:
            log.warning("forecast vote %s: %s", name, e.__class__.__name__)
    total = 0.0
    weighted = []
    for name, raw_vote, note in out:
        base = config.FORECAST_WEIGHTS.get(name, 0.5)
        weighted.append((name, raw_vote, note, base))
        total += raw_vote * base
    return total, weighted


def _fng_votes():
    val, prev = _fng()
    if val is None:
        return 0.0, ""
    vote = 1.0 if val < 25 else (0.5 if val < 45 else (-1.0 if val > 55 else -0.25))
    return vote, f"сейчас {val}, вчера {prev}"


def _bonus_for(st, name):
    vs = st.get("vote_stats") or {}
    rec = vs.get(name) or {}
    total, hits = rec.get("total", 0), rec.get("hits", 0)
    if total >= 20:
        wr = hits / total
        return 1.2 if wr > 0.55 else (0.8 if wr < 0.45 else 1.0)
    return 1.0


def _conf_word(total):
    a = abs(total)
    if a >= 5.0:
        return "максимальная"
    if a >= 3.5:
        return "высокая"
    if a >= THRESHOLD:
        return "средняя"
    return "низкая (порог не пройден)"



def weekly_digest(st, now=None):
    """Воскресная редакторская колонка: итоги недели по прогнозам, голосам,
    сигналам и китам. None — если не воскресенье или данных нет (спит = молчит)."""
    dt = now or datetime.now(timezone.utc)
    if dt.weekday() != 6:  # воскресенье
        return None
    today = dt.date()
    wk = today.isocalendar()
    week_key = "%d-W%02d" % (wk[0], wk[1])
    cutoff = (today - timedelta(days=7)).isoformat()
    recent = [r for r in (st.get("forecast_recent") or []) if (r.get("date") or "") >= cutoff]
    sig = st.get("open_signals") or {}
    new_sig = [v for v in sig.values() if (v.get("opened") or "")[:10] >= cutoff]
    whales = [w for w in (st.get("whale_discovered") or []) if (w.get("date") or "") >= cutoff]
    wvw = st.get("vote_week") if isinstance(st.get("vote_week"), dict) else {}
    if wvw.get("week") != week_key and not recent and not new_sig and not whales:
        return None
    lines = ["🧾 ИТОГИ НЕДЕЛИ"]
    if recent:
        hits = sum(1 for r in recent if r.get("hit"))
        avg = sum(abs(r.get("move") or 0) for r in recent) / len(recent)
        wr = hits / len(recent)
        if wr >= 0.6:
            verdict = "Прогнозы удались — рынок качнуло, но мы удержались."
        elif wr >= 0.4:
            verdict = "Ровно пополам — рынок то в плюс, то в минус по волнам."
        else:
            verdict = "Рынок нас качал — зато счёт копится и ни дня не соврал."
        lines += ["", verdict, ""]
        lines.append("🎯 Прогнозы (аудиты за 7 дней): %d/%d в плюс (%d%%) · средний ход ±%.1f%%"
                     % (hits, len(recent), wr * 100, avg))
    wstats = (wvw.get("stats") or {})
    if wstats:
        def mark(h, t):
            wr2 = h / t if t else 0.0
            return "🟢" if wr2 >= 0.6 else ("🔴" if wr2 < 0.45 else "⚪")
        scored = [(n, r.get("hits", 0), r.get("total", 0))
                  for n, r in wstats.items() if r.get("total")]
        if scored:
            scored.sort(key=lambda x: -(x[1] / x[2] if x[2] else 0.0))
            parts = []
            for i, (n, h, t) in enumerate(scored[:4]):
                parts.append(("🥇 " if i == 0 else "") + "%s %s %d/%d" % (mark(h, t), n, h, t))
            lines.append("🧭 Голоса недели: " + " · ".join(parts))
            if len(scored) >= 2:
                worst = min(scored, key=lambda x: (x[1] / x[2] if x[2] else 1.0, -x[2]))
                if worst[2] >= 2:
                    lines.append("📉 Худший за неделю: %s %d/%d" % (worst[0], worst[1], worst[2]))
    lines.append("🚨 Сигналы: %d открытых, %d добавлены за неделю" % (len(sig), len(new_sig)))
    if whales:
        top = max(whales, key=lambda w: w.get("eq") or 0)
        pos = top.get("pos") or {}
        side = "шорт" if pos.get("side") == "short" else "лонг"
        n_wh = len(whales)
        lines.append("🐋 Киты: %d %s за неделю (топ: %s %s ~%.1fM$)"
                     % (n_wh, _plural(n_wh, "новый кошелёк", "новых кошелька", "новых кошельков"),
                        pos.get("coin", "?"), side, (top.get("eq") or 0) / 1e6))
    stats = st.get("forecast_stats") or {}
    if stats.get("total"):
        lines.append("📊 Общий счёт прогнозов: %d/%d (%d%%)"
                     % (stats["hits"], stats["total"], stats["hits"] / stats["total"] * 100))
    lines.append("Фон, не команда на вход.")
    return "\n".join(lines)

def _archive_period(st, kind, bucket, votes):
    """Ролловер периода: перед обнулением счётчика уводим итог в digest_archive."""
    total, hits = bucket.get("total", 0), bucket.get("hits", 0)
    if not total:
        return
    entry = {"kind": kind, "key": bucket.get("month") or bucket.get("year"),
             "total": total, "hits": hits, "moves": bucket.get("moves", 0.0)}
    if isinstance(votes, dict) and votes.get("stats"):
        scored = [(n, r.get("hits", 0), r.get("total", 0))
                  for n, r in votes["stats"].items() if r.get("total")]
        if scored:
            best = max(scored, key=lambda x: (x[1] / x[2], x[2]))
            worst = min(scored, key=lambda x: (x[1] / x[2], -x[2]))
            entry["best"] = "%s %d/%d" % (best[0], best[1], best[2])
            entry["worst"] = "%s %d/%d" % (worst[0], worst[1], worst[2])
    st["digest_archive"] = (st.get("digest_archive") or []) + [entry]
    st["digest_archive"] = st["digest_archive"][-48:] if kind == "month" else st["digest_archive"][-20:]


def _plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


RU_MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]


def _digest_verdict(wr, word):
    if wr >= 0.6:
        return word + " в плюс — прогнозы удались: рынок качнуло, но мы удержались."
    if wr >= 0.4:
        return word + " ровно пополам: рынок то в плюс, то в минус по волнам."
    return word + " рынок нас качал — зато счёт копится и ни дня не соврал."


def _digest_block(title, word, stats, vstats, sig_since, sig_open, whales, total_all, tail, st):
    lines = [title]
    if stats and stats.get("total"):
        wr = stats["hits"] / stats["total"]
        avg = (stats.get("moves") or 0.0) / stats["total"]
        lines += ["", _digest_verdict(wr, word), ""]
        lines.append("🎯 Прогнозы: %d/%d в плюс (%d%%) · средний ход ±%.1f%%"
                     % (stats["hits"], stats["total"], wr * 100, avg))
    if vstats:
        scored = [(n, r.get("hits", 0), r.get("total", 0))
                  for n, r in vstats.items() if r.get("total")]
        if scored:
            scored.sort(key=lambda x: -(x[1] / x[2] if x[2] else 0.0))
            def mark(h, t):
                wr2 = h / t if t else 0.0
                return "🟢" if wr2 >= 0.6 else ("🔴" if wr2 < 0.45 else "⚪")
            label = "месяца" if tail == "month" else "года"
            lines.append("🧭 Голоса " + label + ": " + " · ".join(
                "%s %s %d/%d" % (mark(h, t), n, h, t) for n, h, t in scored[:4]))
            if len(scored) >= 2:
                worst = min(scored, key=lambda x: (x[1] / x[2] if x[2] else 1.0, -x[2]))
                if worst[2] >= 2:
                    lines.append("📉 Худший: %s %d/%d" % (worst[0], worst[1], worst[2]))
    lines.append("🚨 Сигналы: %d открытых, %d добавлены за %s" % (sig_open, sig_since, "месяц" if tail == "month" else "год"))
    if whales:
        top = max(whales, key=lambda w: w.get("eq") or 0)
        pos = top.get("pos") or {}
        side = "шорт" if pos.get("side") == "short" else "лонг"
        n_wh = len(whales)
        lines.append("🐋 Киты: %d %s (топ: %s %s ~%.1fM$)"
                     % (n_wh, _plural(n_wh, "новый кошелёк", "новых кошелька", "новых кошельков"),
                        pos.get("coin", "?"), side, (top.get("eq") or 0) / 1e6))
    if total_all and total_all.get("total"):
        lines.append("📊 Общий счёт прогнозов: %d/%d (%d%%)"
                     % (total_all["hits"], total_all["total"],
                        total_all["hits"] / total_all["total"] * 100))
    if tail == "month":
        arch = [a for a in (st.get("digest_archive") or []) if a.get("kind") == "month"]
        if len(arch) >= 2:
            lines.append("🗃 В архиве: %d %s истории — учёт ведётся годами"
                         % (len(arch), _plural(len(arch), "месяц", "месяца", "месяцев")))
    else:
        arch = [a for a in (st.get("digest_archive") or []) if a.get("kind") == "year"]
        if len(arch) >= 2:
            lines.append("🗃 В архиве: %d %s истории" % (len(arch), _plural(len(arch), "год", "года", "лет")))
    lines.append("Фон, не команда на вход.")
    return "\n".join(lines)


def monthly_digest(st, now=None):
    """Итоги месяца — в финальном отчёте последнего дня месяца. None — не тот день."""
    dt = now or datetime.now(timezone.utc)
    today = dt.date()
    nxt = today + timedelta(days=1)
    if nxt.month == today.month:
        return None
    mkey = today.isoformat()[:7]
    month_start = today.replace(day=1).isoformat()
    sig = st.get("open_signals") or {}
    new_sig = [v for v in sig.values() if (v.get("opened") or "")[:10] >= month_start]
    whales = [w for w in (st.get("whale_discovered") or []) if (w.get("date") or "") >= month_start]
    vstats = (st.get("vote_month") or {}).get("stats") or {}
    if not (st.get("month_stats") or {}).get("total") and not new_sig and not whales:
        return None
    title = "📅 ИТОГИ МЕСЯЦА · " + RU_MONTHS[today.month - 1] + " " + str(today.year)
    block = _digest_block(title, "Месяц", st.get("month_stats"), vstats,
                          len(new_sig), len(sig), whales, st.get("forecast_stats"), "month", st)
    since = (st.get("month_stats") or {}).get("since")
    if since and since > month_start and "\n\n" in block:
        block = block.replace("\n\n",
            "\nУчёт ведётся с " + since + " — итог месяца честно неполный.\n\n", 1)
    return block


def yearly_digest(st, now=None):
    """Итоги года — в финальном отчёте 31 декабря. None — не тот день."""
    dt = now or datetime.now(timezone.utc)
    today = dt.date()
    if today.month != 12 or today.day != 31:
        return None
    ykey = today.isoformat()[:4]
    sig = st.get("open_signals") or {}
    year_start = ykey + "-01-01"
    new_sig = [v for v in sig.values() if (v.get("opened") or "")[:10] >= year_start]
    whales = [w for w in (st.get("whale_discovered") or []) if (w.get("date") or "") >= year_start]
    vstats = (st.get("vote_year") or {}).get("stats") or {}
    yst = st.get("year_stats") or {}
    if not yst.get("total") and not new_sig and not whales:
        return None
    if yst.get("total", 0) < 14:
        # Учёт начался недавно — честный пролог вместо смешного итога года.
        since = yst.get("since") or (ykey + "-01-01")
        lines = ["🧾 ИТОГИ ГОДА · " + ykey, "",
                 "Учёт ведётся с " + since + " — полный итог года ждёт в конце " + str(int(ykey) + 1) + "."]
        if yst.get("total"):
            wr = yst["hits"] / yst["total"]
            lines.append("Пока: %d/%d прогнозов в плюс (%d%%)." % (yst["hits"], yst["total"], wr * 100))
        lines.append("Фон, не команда на вход.")
        return "\n".join(lines)
    title = "🎆 ИТОГИ ГОДА · " + ykey
    block = _digest_block(title, "Год", st.get("year_stats"), vstats,
                          len(new_sig), len(sig), whales, st.get("forecast_stats"), "year", st)
    months = [a for a in (st.get("digest_archive") or [])
              if a.get("kind") == "month" and (a.get("key") or "").startswith(ykey) and a.get("total")]
    if months:
        best = max(months, key=lambda a: (a["hits"] / a["total"], a["total"]))
        bm = int(best["key"].split("-")[1])
        block = block.replace("📊 Общий счёт прогнозов",
            "🏆 Лучший месяц года: %s %d/%d (%d%%)\n📊 Общий счёт прогнозов"
            % (RU_MONTHS[bm - 1], best["hits"], best["total"], best["hits"] / best["total"] * 100))
    return block


def morning(st, data):
    """Аудит вчерашнего прогноза + новый прогноз. Блок текста или None."""
    today = datetime.now(timezone.utc).date().isoformat()
    if (st.get("forecast") or {}).get("date") == today:
        return None
    price_now = _price(data)
    parts = []

    prev = st.get("forecast")
    if prev and prev.get("price") and price_now:
        move = (price_now / prev["price"] - 1) * 100
        direction = prev.get("direction", "FLAT")
        if direction == "LONG":
            hit = move >= FLAT_PCT
        elif direction == "SHORT":
            hit = move <= -FLAT_PCT
        else:
            hit = abs(move) < FLAT_PCT
        stats = st.setdefault("forecast_stats", {"total": 0, "hits": 0})
        stats["total"] += 1
        if hit:
            stats["hits"] += 1
        stats["last"] = {"date": prev.get("date"), "direction": direction,
                         "move": round(move, 2), "hit": hit}
        recent = st.setdefault("forecast_recent", [])
        recent.append({"date": prev.get("date"), "direction": direction,
                       "move": round(move, 2), "hit": hit})
        if len(recent) > 90:
            st["forecast_recent"] = recent[-90:]
        vstats = st.setdefault("vote_stats", {})
        wkd = datetime.now(timezone.utc).date()
        week_key = "%d-W%02d" % (wkd.isocalendar()[0], wkd.isocalendar()[1])
        vw = st.get("vote_week")
        if not isinstance(vw, dict) or vw.get("week") != week_key:
            vw = {"week": week_key, "stats": {}}
            st["vote_week"] = vw
        wstats = vw.setdefault("stats", {})
        mkey, ykey = wkd.isoformat()[:7], wkd.isoformat()[:4]
        try:
            st.setdefault("digest_archive", [])
            mst = st.get("month_stats")
            if not isinstance(mst, dict) or mst.get("month") != mkey:
                if isinstance(mst, dict) and mst.get("month") and mst.get("total"):
                    _archive_period(st, "month", mst, st.get("vote_month"))
                st["month_stats"] = {"month": mkey, "total": 0, "hits": 0, "moves": 0.0, "since": wkd.isoformat()}
                st["vote_month"] = {"month": mkey, "stats": {}}
            mst = st["month_stats"]
            mst["total"] += 1
            if hit:
                mst["hits"] += 1
            mst["moves"] = round(mst.get("moves", 0.0) + abs(move), 2)
            yst = st.get("year_stats")
            if not isinstance(yst, dict) or yst.get("year") != ykey:
                if isinstance(yst, dict) and yst.get("year") and yst.get("total"):
                    _archive_period(st, "year", yst, st.get("vote_year"))
                st["year_stats"] = {"year": ykey, "total": 0, "hits": 0, "moves": 0.0, "since": wkd.isoformat()}
                st["vote_year"] = {"year": ykey, "stats": {}}
            yst = st["year_stats"]
            yst["total"] += 1
            if hit:
                yst["hits"] += 1
            yst["moves"] = round(yst.get("moves", 0.0) + abs(move), 2)
        except Exception as e:
            log.warning("digest counters: %s", e.__class__.__name__)
        vmstats = (st.get("vote_month") or {}).get("stats") or {}
        vystats = (st.get("vote_year") or {}).get("stats") or {}
        for name, raw_vote in (prev.get("votes_list") or []):
            if raw_vote == 0:
                continue
            rec = vstats.setdefault(name, {"hits": 0, "total": 0})
            rec["total"] += 1
            ok = (raw_vote > 0 and move >= FLAT_PCT) or (raw_vote < 0 and move <= -FLAT_PCT)
            if ok:
                rec["hits"] += 1
            wrec = wstats.setdefault(name, {"hits": 0, "total": 0})
            wrec["total"] += 1
            if ok:
                wrec["hits"] += 1
            mrec = vmstats.setdefault(name, {"hits": 0, "total": 0})
            mrec["total"] += 1
            if ok:
                mrec["hits"] += 1
            yrec = vystats.setdefault(name, {"hits": 0, "total": 0})
            yrec["total"] += 1
            if ok:
                yrec["hits"] += 1
        ok_word = "\u2705 подтвердился" if hit else "\u274C ошибся"
        parts.append(
            f"\U0001F9ED Аудит вчерашнего: {DIRECTIONS.get(direction, direction)} → "
            f"рынок {move:+.1f}% → {ok_word}. "
            f"Счёт всего: {stats['hits']}/{stats['total']}.")

    try:
        total, votes = collect_votes(st, data)
    except Exception as e:
        log.error("forecast collect: %s", e)
        total, votes = 0.0, []
    direction = "LONG" if total >= THRESHOLD else ("SHORT" if total <= -THRESHOLD else "FLAT")
    lines = [f"\U0001F9ED ПРОГНОЗ НА СУТКИ: {DIRECTIONS[direction]}",
             f"Уверенность: {_conf_word(total)} · сумма голосов {total:+.1f} (порог \u00B1{THRESHOLD:.1f})"]
    if votes:
        lines.append("Голоса:")
        for name, raw_vote, note, base in votes:
            b = _bonus_for(st, name)
            w = base * b
            sign = "\U0001F7E2" if raw_vote > 0.2 else ("\U0001F534" if raw_vote < -0.2 else "\u26AA")
            lines.append(f" {sign} {name} \u00D7{w:.2f}: голос {raw_vote:+.1f} — {note or 'источник недоступен'}")
    else:
        lines.append("Источники сегодня недоступны — уверенность нулевая, держим FLAT. Честный ноль вместо пропуска: прогноз публикуется каждый день, счёт ведётся без дыр.")
    stats = st.get("forecast_stats") or {}
    if stats.get("total"):
        wr = stats["hits"] / stats["total"] * 100
        lines.append(f"Счёт прогнозов: {stats['hits']}/{stats['total']} ({wr:.0f}%)")
    # зона входа от свежих автомагнитов OKX — честная оценка, не команда
    auto = st.get("magnets_auto") or {}
    if price_now and auto.get("date") == today and (auto.get("levels") or {}).get("BTC"):
        longs = sorted((float(l) for l in (auto["levels"]["BTC"].get("лонг") or []) if float(l) <= price_now), reverse=True)
        shorts = sorted(float(s) for s in (auto["levels"]["BTC"].get("шорт") or []) if float(s) > price_now)
        z = []
        if longs:
            z.append("лонг-магнит %s$" % f"{longs[0]:,.0f}".replace(",", " "))
        if shorts:
            z.append("шорт-магнит %s$" % f"{shorts[0]:,.0f}".replace(",", " "))
        if z:
            lines.append("🎯 Зона входа (оценка): " + " · ".join(z))
    lines.append("Фон, не команда на вход. Счёт ведётся честно — провалы публикуются как победы.")
    parts.append("\n".join(lines))

    st["forecast"] = {"date": today, "ts": int(time.time()), "price": price_now,
                      "direction": direction, "sum": round(total, 2),
                      "votes_list": [(n_, v_) for n_, v_, _n, _b in votes],
                      "votes_full": [[n_, v_, note_] for n_, v_, note_, _b in votes]}
    return "\n\n".join(parts)


def intraday(st, data):
    """Промежуточная проверка прогноза для final."""
    f = st.get("forecast")
    if not f or f.get("date") != datetime.now(timezone.utc).date().isoformat():
        return None
    price = _price(data)
    if not f.get("price") or not price:
        return None
    move = (price / f["price"] - 1) * 100
    if f["direction"] == "LONG":
        state = "в его сторону" if move >= 0 else "против него"
    elif f["direction"] == "SHORT":
        state = "в его сторону" if move <= 0 else "против него"
    else:
        state = "держится" if abs(move) < 1.0 else "выходит из флэта"
    dir_word = DIRECTIONS.get(f["direction"], f["direction"])
    if f["direction"] == "FLAT":
        head = "обещали флет — наблюдали"
    else:
        head = "обещали %s от $%s" % (dir_word.lower(), f"{f['price']:,.0f}")
    return (f"\U0001F9ED Прогноз дня: {head} \u00B7 BTC сейчас ${price:,.0f}, "
            f"ход {move:+.1f}% — {state}.")


def _stats_block(st, limit=30):
    stats = st.get("forecast_stats") or {}
    if not stats.get("total"):
        return "Прогнозов ещё не было — счётчик стартует с ближайшего утреннего отчёта."
    total, hits = stats["total"], stats["hits"]
    lines = [f"\U0001F4C8 Точность прогнозов: {hits}/{total} ({hits / total * 100:.0f}%)"]
    recent = (st.get("forecast_recent") or [])[-limit:]
    if recent:
        rh = sum(1 for x in recent if x.get("hit"))
        lines.append(f"Последние {len(recent)}: {rh}/{len(recent)} верных ({rh / len(recent) * 100:.0f}%)")
    lines.append("Личные счёты сигналов (после 20 голосов веса подкручиваются сами):")
    vstats = st.get("vote_stats") or {}
    if not vstats:
        lines.append("  пока пусто — копим данные")
    for name in sorted(vstats, key=lambda n_: -(vstats[n_].get("total", 0))):
        rec = vstats[name]
        t, h = rec.get("total", 0), rec.get("hits", 0)
        if not t:
            continue
        pct = h / t * 100
        mark = "\U0001F525" if pct >= 60 and t >= 10 else ("\U0001F480" if pct < 40 and t >= 10 else "")
        lines.append(f"  {mark} {name}: {h}/{t} ({pct:.0f}%)")
    lines.append("Веса правятся в config.py: FORECAST_WEIGHTS.")
    return "\n".join(lines)


def forecast_report(st):
    f = st.get("forecast")
    if f:
        head = (f"\U0001F9ED Прогноз на {f['date']}: {DIRECTIONS.get(f['direction'], f['direction'])} "
                f"(сумма голосов {f.get('sum', 0):+.1f})")
    else:
        head = "\U0001F9ED Прогноз ещё не сделан — выйдет в ближайшем утреннем отчёте (7:00 МСК)."
    return head + "\n\n" + _stats_block(st)


def stats_report(st):
    return "\U0001F4CA Статистика прогнозов:\n\n" + _stats_block(st)

# Алиасы для main.py (v16): daily_forecast — то же, что morning;
# forecast_command(st, data) — то же, что forecast_report(st).
daily_forecast = morning


def forecast_command(st, data=None):
    return forecast_report(st)


# v16.1: карточка прогноза — PIL, тёмный стиль (как MACD-карточка)
_FC_BG, _FC_PANEL, _FC_BORDER, _FC_LINE = "#0b0e13", "#141821", "#2a2f36", "#1c2128"
_FC_TXT, _FC_MUT, _FC_DIM, _FC_ACC = "#f5f5f7", "#9ba1a6", "#6e7681", "#e3b341"
_FC_UP, _FC_DOWN = "#3fb950", "#f85149"
_FC_DIR = {"LONG": "БЫЧИЙ", "SHORT": "МЕДВЕЖИЙ", "FLAT": "ФЛЭТ"}
_FC_ARR = {"LONG": "▲", "SHORT": "▼", "FLAT": "—"}


def forecast_card_png(st):
    """PNG-карточка прогноза дня или None (при сбое — молча, без фото)."""
    try:
        f = st.get("forecast") or {}
        if not f or f.get("date") != datetime.now(timezone.utc).date().isoformat():
            return None
        rows = f.get("votes_full") or [[n, v, ""] for n, v in (f.get("votes_list") or [])]
        if not rows:
            return None
        import io
        import matplotlib
        from PIL import Image, ImageDraw, ImageFont
        fdir = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf")
        f_tag = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 27)
        f_date = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 25)
        f_big = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 62)
        f_chip = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 23)
        f_name = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 28)
        f_note = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 23)
        f_val = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 26)
        f_foot = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 24)

        M, W = 64, 1080
        row_h, hero_h = 76, 186
        H = 118 + 20 + hero_h + 18 + len(rows) * row_h + 112
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(bg).rounded_rectangle([0, 0, W, H], radius=36, fill=_FC_BG)
        img.alpha_composite(bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=36, outline=_FC_BORDER, width=2)

        d.ellipse([M, 46, M + 15, 61], fill=_FC_ACC)
        d.text((M + 28, 40), "ПРОГНОЗ ДНЯ", font=f_tag, fill=_FC_ACC)
        date_s = f.get("date", "")
        d.text((W - M - d.textlength(date_s, font=f_date), 42), date_s, font=f_date, fill=_FC_DIM)
        d.line([M, 104, W - M, 104], fill=_FC_LINE, width=2)

        y0 = 122
        d.rounded_rectangle([M, y0, W - M, y0 + hero_h], radius=20, fill=_FC_PANEL, outline=_FC_BORDER, width=1)
        direction = f.get("direction", "FLAT")
        col = _FC_UP if direction == "LONG" else (_FC_DOWN if direction == "SHORT" else _FC_MUT)
        d.text((M + 32, y0 + 24), _FC_ARR[direction] + " " + _FC_DIR[direction], font=f_big, fill=col)
        total = f.get("sum", 0.0)
        word = _conf_word(total)
        chips = ["УВЕРЕННОСТЬ: " + word.upper(), "СУММА %+.2f" % total, "ПОРОГ %.2f" % THRESHOLD]
        x_r = W - M - 32
        for i, ctext in enumerate(chips):
            ccol = _FC_ACC if i == 0 else (col if i == 1 else _FC_DIM)
            cw = d.textlength(ctext, font=f_chip) + 28
            d.rounded_rectangle([x_r - cw, y0 + 118, x_r, y0 + 162], radius=14, outline=ccol, width=2)
            d.text((x_r - cw + 14, y0 + 124), ctext, font=f_chip, fill=ccol)
            x_r -= cw + 14

        y = y0 + hero_h + 18
        for name, rv, note in rows:
            weighted = rv * config.FORECAST_WEIGHTS.get(name, 0.5) * _bonus_for(st, name)
            d.rounded_rectangle([M, y, W - M, y + row_h - 8], radius=16, fill=_FC_PANEL, outline=_FC_BORDER, width=1)
            vcol = _FC_UP if weighted > 0.01 else (_FC_DOWN if weighted < -0.01 else _FC_DIM)
            mark = "▲" if weighted > 0.01 else ("▼" if weighted < -0.01 else "·")
            chip_s = mark + " %+.2f" % weighted
            cw2 = d.textlength(chip_s, font=f_val) + 30
            d.rounded_rectangle([W - M - 24 - cw2, y + 16, W - M - 24, y + 60], radius=14, outline=vcol, width=2)
            d.text((W - M - 24 - cw2 + 15, y + 22), chip_s, font=f_val, fill=vcol)
            d.text((M + 28, y + 11), name, font=f_name, fill=_FC_TXT)
            note_s = note or "воздержался"
            max_w = (W - M - 24 - cw2 - 16) - (M + 28)
            while d.textlength(note_s, font=f_note) > max_w and len(note_s) > 3:
                note_s = note_s[:-1]
            if note_s != (note or "воздержался"):
                note_s += "…"
            d.text((M + 28, y + 40), note_s, font=f_note, fill=_FC_MUT)
            y += row_h

        fy = H - 74
        d.line([M, fy - 16, W - M, fy - 16], fill=_FC_LINE, width=2)
        foot_l = "КРИПТОАСИСТ · прогноз не команда на вход"
        d.text((M, fy), foot_l, font=f_foot, fill=_FC_DIM)
        foot_r = "НЕ КОПИРУЙ ВСЛЕПУЮ"
        xr = W - M - d.textlength(foot_r, font=f_foot)
        if xr > M + d.textlength(foot_l, font=f_foot) + 40:
            d.text((xr, fy), foot_r, font=f_foot, fill=_FC_DIM)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log.error("forecast card: %s: %s", e.__class__.__name__, e)
        return None


def streak_line(st):
    """v19.14.16: стрик прогноза дня — сколько аудитов подряд попали. None — если аудитов нет."""
    recent = st.get("forecast_recent") or []
    if not recent:
        return None
    n = 0
    for r in reversed(recent):
        if r.get("hit"):
            n += 1
        else:
            break
    if n == 0:
        return "🩹 Прогноз промазал — серия оборвалась. Завтра отыгрываемся."
    if n == 1:
        return "🔥 Прогноз попал — начинаем серию."
    if n == 2:
        return "🔥 Прогноз попал второй день подряд."
    return "🔥 Прогноз бьёт %d дней подряд — рынок о нас что-то знает." % n
