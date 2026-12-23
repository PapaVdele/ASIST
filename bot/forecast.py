"""v16: прогноз дня «Куда идём сегодня».

Голосование сигналов: каждый инструмент голосует вверх/вниз/воздержался со своим
весом. Веса — крутилка пользователя: config.FORECAST_WEIGHTS, имя сигнала -> вес.
Утром бот публикует прогноз (с открытой таблицей голосов), на следующий день сам
проверяет себя: подтвердился или ошибся, и ведёт личную статистику каждого сигнала.
Прогноз — мнение машины, не команда на вход.
"""
import logging
from datetime import datetime, timedelta, timezone

from . import binance, config, magnets, momentum, ratio, signals

log = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))
COINS = momentum.SYMS  # (BTCUSDT, BTC), (ETHUSDT, ETH), (SOLUSDT, SOL), (HYPEUSDT, HYPE)

LONG_MIN = 1.5   # сумма голосов выше — бычий день
SHORT_MIN = -1.5  # ниже — медвежий
HIST_MAX = 120   # сколько прогнозов хранить в истории


def _now():
    return datetime.now(MSK)


def _hist(sym, interval):
    kl = binance.klines(sym, interval, 60)
    return momentum._macd_hist([k[4] for k in kl])


def _macd_vote(sym, interval, name):
    hist = _hist(sym, interval)
    if not hist:
        return None, "нет данных"
    v = hist[-1]
    prev = hist[-2]
    motion = "укрепляется" if v > prev else "слабеет"
    turn = " ⚡разворот" if (v >= 0) != (prev >= 0) else ""
    return (1.0 if v >= 0 else -1.0), f"{v:+.1f} {motion}{turn}"


def _fng_vote(st):
    try:
        fng = signals.fear_greed()
        if fng:
            value, _label, prev = fng
            st["fng_last"] = value
        else:
            value = st.get("fng_last")
            prev = None
    except Exception as e:
        log.warning("fng: %s", e.__class__.__name__)
        value = st.get("fng_last")
    if value is None:
        return None, "нет данных"
    if value < 25:
        return 1.0, f"{value} — экстремальный страх, топливо отскока"
    if value < 45:
        return 0.5, f"{value} — страх умеренный"
    if value > 55:
        return -1.0, f"{value} — жадность, топливо коррекции"
    return -0.25, f"{value} — нейтрально"


def _crowd_vote():
    rows = ratio.collect()
    if not rows:
        return None, "срезы бирж молчат"
    g = sum(r["avg_long"] for r in rows) / len(rows) * 100
    if g > 60:
        return -1.0, f"лонгов {g:.0f}% — толпа загружена в лонг, топливо вниз"
    if g > 55:
        return -0.5, f"лонгов {g:.0f}% — перекос в лонг"
    if g < 40:
        return 1.0, f"лонгов {g:.0f}% — толпа в шортах, топливо вверх"
    return 0.0, f"лонгов {g:.0f}% — сбалансированно"


def _funding_vote():
    total, detail = 0.0, []
    for sym, name in (("BTCUSDT", "BTC"), ("ETHUSDT", "ETH"), ("SOLUSDT", "SOL")):
        d = binance._get("https://fapi.binance.com/fapi/v1/premiumIndex", {"symbol": sym})
        fr = float(d["lastFundingRate"]) * 100
        total += fr
        detail.append(f"{name} {fr:+.3f}%")
    avg = total / 3
    if avg > 0.10:
        return -1.0, f"перегрев лонгов (средний {avg:+.3f}%): {', '.join(detail)}"
    if avg > 0.05:
        return -0.5, f"лонги платят (средний {avg:+.3f}%): {', '.join(detail)}"
    if avg < -0.05:
        return 1.0, f"шорты платят (средний {avg:+.3f}%): {', '.join(detail)}"
    return 0.0, f"нейтрально (средний {avg:+.3f}%): {', '.join(detail)}"


def _magnet_vote(data):
    price = (data or {}).get("btc_price", 0)
    if not price:
        return None, "нет цены BTC"
    levels = magnets.MAGNETS.get("BTC", {}).get("long") or []
    if not levels:
        return None, "нет магнитов"
    nearest, dist, why = None, None, ""
    for lvl, w in levels:
        d = (price / lvl - 1) * 100
        if nearest is None or abs(d) < abs(dist):
            nearest, dist, why = lvl, d, w
    if abs(dist) <= 3.0:
        return 1.0, f"цена у магнита {nearest:,.0f}$ ({why}), {dist:+.1f}% — отскок вероятен"
    if abs(dist) <= 6.0:
        return 0.5, f"до магнита {nearest:,.0f}$ ({why}) {dist:+.1f}%"
    return 0.0, f"до магнита {nearest:,.0f}$ ({why}) {dist:+.1f}% — далеко"


def _trend_vote():
    kl = binance.klines("BTCUSDT", "1d", 8)
    chg = (kl[-1][4] / kl[0][4] - 1) * 100
    if chg > 2:
        return 1.0, f"за 7 дней {chg:+.1f}% — тренд вверх"
    if chg < -2:
        return -1.0, f"за 7 дней {chg:+.1f}% — тренд вниз"
    return 0.0, f"за 7 дней {chg:+.1f}% — боковик"


def _taker_vote():
    d = binance._get("https://fapi.binance.com/futures/data/takerlongshortRatio",
                     {"symbol": "BTCUSDT", "period": "1h", "limit": 1})
    v = float((d or [{}])[-1].get("buySellRatio", 0))
    if not v:
        return None, "нет данных"
    if v > 1.1:
        return 1.0, f"тейкеры 1.1+: покупают агрессивно ({v:.2f})"
    if v < 0.9:
        return -1.0, f"тейкеры 0.9-: продают агрессивно ({v:.2f})"
    return 0.0, f"тейкеры сбалансированы ({v:.2f})"


def _whales_vote(st):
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
        return None, "киты спят или нет данных"
    net = long_sum - short_sum
    if net > 1e6:
        return 1.0, f"киты в лонгах на {long_sum/1e6:.1f} млн против шортов {short_sum/1e6:.1f} млн"
    if net < -1e6:
        return -1.0, f"киты в шортах на {short_sum/1e6:.1f} млн против лонгов {long_sum/1e6:.1f} млн"
    return 0.0, "киты сбалансированы"


def _voters(st, data):
    vs = []
    for sym, name in COINS:
        vs.append((f"MACD 1D {name}", 1.0, lambda s=sym, n=name: _macd_vote(s, "1d", n)))
        vs.append((f"MACD 1H {name}", 0.5, lambda s=sym, n=name: _macd_vote(s, "1h", n)))
    vs.append(("Fear&Greed", 1.0, lambda: _fng_vote(st)))
    vs.append(("Толпа лонг/шорт", 1.0, _crowd_vote))
    vs.append(("Funding", 1.0, _funding_vote))
    vs.append(("Магнит BTC", 1.0, lambda: _magnet_vote(data)))
    vs.append(("Тренд 7д BTC", 1.0, _trend_vote))
    vs.append(("Тейкеры BTC", 0.5, _taker_vote))
    vs.append(("Киты Hyperliquid", 0.5, lambda: _whales_vote(st)))
    return vs


def _direction(total):
    if total > LONG_MIN:
        return "БЫЧИЙ"
    if total < SHORT_MIN:
        return "МЕДВЕЖИЙ"
    return "ФЛЭТ"


def _confidence(total):
    return min(95, int(50 + abs(total) * 6))


def make_forecast(st, data):
    """Собирает прогноз и сохраняет в state. Возвращает (прогноз, текст)."""
    total = 0.0
    vote_rows = []
    for name, w_default, fn in _voters(st, data):
        w = float((config.FORECAST_WEIGHTS or {}).get(name, w_default))
        try:
            vote, detail = fn()
        except Exception as e:
            log.warning("voter %s: %s", name, e.__class__.__name__)
            vote, detail = None, "сбой источника"
        if vote is None:
            vote_rows.append({"name": name, "weight": w, "vote": 0.0, "weighted": 0.0,
                              "detail": detail or "нет данных", "abstained": True})
            continue
        v = max(-1.0, min(1.0, vote))
        vote_rows.append({"name": name, "weight": w, "vote": v, "weighted": v * w, "detail": detail})
        total += v * w
    fc = {
        "date": _now().date().isoformat(),
        "ts": _now().isoformat(timespec="seconds"),
        "price": float((data or {}).get("btc_price") or 0),
        "direction": _direction(total),
        "sum": round(total, 2),
        "confidence": _confidence(total),
        "votes": vote_rows,
        "audited": False,
    }
    st["forecast_today"] = fc
    return fc, forecast_text(fc)


def forecast_text(fc, prev_line=None):
    icon = {"БЫЧИЙ": "🟢", "МЕДВЕЖИЙ": "🔴", "ФЛЭТ": "⚪"}[fc["direction"]]
    lines = [f"🔮 ПРОГНОЗ ДНЯ: {icon} {fc['direction']} · уверенность {fc['confidence']}%", ""]
    for v in fc["votes"]:
        if v.get("abstained"):
            lines.append(f"  ⚪ {v['name']} — {v['detail']} (вес {v['weight']:.1f})")
        else:
            mark = "🟢" if v["weighted"] > 0 else "🔴"
            lines.append(f"  {mark} {v['name']}: {v['detail']} · вес {v['weight']:.1f} · голос {v['weighted']:+.2f}")
    lines.append("")
    lines.append(f"  ⚖️ Сумма голосов: {fc['sum']:+.1f}")
    if prev_line:
        lines.append("")
        lines.append(f"  {prev_line}")
    lines.append("  _Прогноз — мнение машины, не команда на вход._")
    return "\n".join(lines)


def audit(st, data):
    """Проверяет вчерашний прогноз. Возвращает строку отчёта или None."""
    fc = st.get("forecast_today")
    if not fc or fc.get("audited"):
        return None
    today = _now().date().isoformat()
    if fc.get("date") == today:
        return None  # вчерашнего прогноза нет — проверять нечего
    price_now = float((data or {}).get("btc_price") or 0)
    price_then = float(fc.get("price") or 0)
    if not price_now or not price_then:
        fc["audited"] = True  # цены нет — помечаем проверенным, чтобы не зависло навсегда
        return None
    move = (price_now / price_then - 1) * 100
    band = float(getattr(config, "FORECAST_FLAT_BAND", 0.5))
    d = fc["direction"]
    if d == "БЫЧИЙ":
        hit = move > band
    elif d == "МЕДВЕЖИЙ":
        hit = move < -band
    else:
        hit = abs(move) <= band
    fc["audited"] = True
    fc["result_move"] = round(move, 2)
    fc["result_hit"] = bool(hit)
    history = st.get("forecast_history") or []
    history.append({"date": fc["date"], "direction": d, "move": round(move, 2), "hit": bool(hit),
                    "sum": fc.get("sum"), "confidence": fc.get("confidence")})
    st["forecast_history"] = history[-HIST_MAX:]
    # личная статистика каждого сигнала
    stats = st.get("forecast_signal_stats") or {}
    for v in fc.get("votes") or []:
        if v.get("abstained"):
            continue
        raw = v.get("vote") or 0
        if abs(raw) < 0.3:
            continue
        rec = stats.setdefault(v["name"], {"wins": 0, "total": 0})
        rec["total"] += 1
        if (raw > 0 and move > band) or (raw < 0 and move < -band):
            rec["wins"] += 1
    st["forecast_signal_stats"] = stats
    word = "подтвердился" if hit else "ОШИБСЯ"
    emoji = "✅" if hit else "❌"
    return (f"{emoji} Прогноз вчера: {d} → рынок {move:+.2f}% — {word}. "
            f"Счёт бота: {len([h for h in history if h['hit']])}/{len(history)}")


def daily_forecast(st, data):
    """Блок для daily: аудит вчерашнего + свежий прогноз. Строка или None."""
    audit_line = None
    try:
        audit_line = audit(st, data)
    except Exception as e:
        log.error("forecast audit: %s: %s", e.__class__.__name__, e)
    fc, text = make_forecast(st, data)
    return forecast_text(fc, prev_line=audit_line)


def _stats_text(st):
    history = st.get("forecast_history") or []
    if not history:
        return None
    wins = sum(1 for h in history if h["hit"])
    acc = wins / len(history) * 100
    last5 = history[-5:]
    streak = sum(1 for h in last5 if h["hit"])
    lines = ["📊 СТАТИСТИКА ПРОГНОЗОВ", "",
             f"Всего: {len(history)} · верных {wins} ({acc:.0f}%) · последние 5: {streak}/5", ""]
    stats = st.get("forecast_signal_stats") or {}
    rows = []
    for name, rec in stats.items():
        if rec["total"] >= 3:
            rows.append((rec["wins"] / rec["total"], name, rec))
    if rows:
        rows.sort(reverse=True)
        lines.append("Личные счёты сигналов (минимум 3 прогноза):")
        for acc_s, name, rec in rows[:8]:
            lines.append(f"  {'🟢' if acc_s >= 0.55 else '🔴' if acc_s <= 0.45 else '⚪'} "
                         f"{name}: {rec['wins']}/{rec['total']} ({acc_s * 100:.0f}%)")
    lines.append("")
    lines.append("_Меньше 30 прогнозов — цифры сырые. Не инвестрекомендация._")
    return "\n".join(lines)


def forecast_command(st, data):
    """Для /forecast и задачи forecast: свежий прогноз + статистика."""
    fc = st.get("forecast_today")
    parts = []
    if not fc or fc.get("date") != _now().date().isoformat():
        try:
            fc, text = make_forecast(st, data)
            parts.append(text)
        except Exception as e:
            log.error("forecast command: %s", e)
            fc = st.get("forecast_today")
    else:
        parts.append(forecast_text(fc))
    st_text = _stats_text(st)
    if st_text:
        parts.append(st_text)
    return "\n\n".join(parts) if parts else None
