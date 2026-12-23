"""Прогноз дня (v16): голосование сигналов + сам-аудит + статистика.

Каждый сигнал голосует ВВЕРХ (+) / ВНИЗ (-) / ВОЗДЕРЖАЛСЯ (0) с весом из
config.FORECAST_WEIGHTS (правятся прямо на GitHub). Сумма голосов выше порога
= бычий день, ниже = медвежий, между = флэт. На следующий день daily
аудитирует вчерашний прогноз и пишет счёт. По каждому сигналу копится личный
winrate — после 20 голосов веса автоматически подкручиваются (x1.2 / x0.8).

Фон и упражнение в честном учёте, не инвестрекомендация.
"""
import logging
import time
from datetime import datetime, timezone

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
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        try:
            d = binance._get("https://fapi.binance.com/fapi/v1/premiumIndex",
                             params={"symbol": sym})
            fr = float(d["lastFundingRate"]) * 100
        except Exception as e:
            log.warning("forecast funding %s: %s", sym, e.__class__.__name__)
            continue
        total += -1.0 if fr > 0.10 else (-0.5 if fr > 0.05 else (1.0 if fr < -0.05 else 0.0))
        detail.append(f"{sym.replace('USDT', '')} {fr:+.3f}%")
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
    try:
        d = binance._get("https://fapi.binance.com/futures/data/takerlongshortRatio",
                         params={"symbol": "BTCUSDT", "period": "1h", "limit": 1})
        r = float(d[-1]["buySellRatio"])
    except Exception as e:
        log.warning("forecast taker: %s", e.__class__.__name__)
        return 0.0, ""
    vote = 0.5 if r > 1.05 else (-0.5 if r < 0.95 else 0.0)
    return vote, f"агрессия покупателей {r:.2f}"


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
        for name, raw_vote in (prev.get("votes_list") or []):
            if raw_vote == 0:
                continue
            rec = vstats.setdefault(name, {"hits": 0, "total": 0})
            rec["total"] += 1
            ok = (raw_vote > 0 and move >= FLAT_PCT) or (raw_vote < 0 and move <= -FLAT_PCT)
            if ok:
                rec["hits"] += 1
        parts.append(
            f"\U0001F9ED Аудит вчерашнего: {DIRECTIONS.get(direction, direction)} → "
            f"рынок {move:+.1f}% → {'\u2705 подтвердился' if hit else '\u274C ошибся'}. "
            f"Счёт всего: {stats['hits']}/{stats['total']}.")

    try:
        total, votes = collect_votes(st, data)
    except Exception as e:
        log.error("forecast collect: %s", e)
        return "\n\n".join(parts) if parts else None
    if not price_now:
        return "\n\n".join(parts) if parts else None
    direction = "LONG" if total >= THRESHOLD else ("SHORT" if total <= -THRESHOLD else "FLAT")
    lines = [f"\U0001F9ED ПРОГНОЗ НА СУТКИ: {DIRECTIONS[direction]}",
             f"Уверенность: {_conf_word(total)} · сумма голосов {total:+.1f} (порог \u00B1{THRESHOLD:.1f})",
             "Голоса:"]
    for name, raw_vote, note, base in votes:
        b = _bonus_for(st, name)
        w = base * b
        sign = "\U0001F7E2" if raw_vote > 0.2 else ("\U0001F534" if raw_vote < -0.2 else "\u26AA")
        lines.append(f" {sign} {name} \u00D7{w:.2f}: голос {raw_vote:+.1f} — {note or 'источник недоступен'}")
    stats = st.get("forecast_stats") or {}
    if stats.get("total"):
        wr = stats["hits"] / stats["total"] * 100
        lines.append(f"Счёт прогнозов: {stats['hits']}/{stats['total']} ({wr:.0f}%)")
    lines.append("Фон, не команда на вход. Счёт ведётся честно — провалы публикуются как победы.")
    parts.append("\n".join(lines))

    st["forecast"] = {"date": today, "ts": int(time.time()), "price": price_now,
                      "direction": direction, "sum": round(total, 2),
                      "votes_list": [(n_, v_) for n_, v_, _n, _b in votes],
                      "rows": [(n_, v_, _n, _b) for n_, v_, _n, _b in votes]}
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
    return (f"\U0001F9ED Прогноз дня: {DIRECTIONS.get(f['direction'], f['direction'])} \u00B7 "
            f"BTC {move:+.1f}% с момента прогноза — {state}.")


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
    return "\U0001F4CA Сам-статистика прогнозов:\n\n" + _stats_block(st)

# Алиасы для main.py (v16): daily_forecast — то же, что morning;
# forecast_command(st, data) — то же, что forecast_report(st).
daily_forecast = morning


def forecast_command(st, data=None):
    return forecast_report(st)

# v16.2: карточка прогноза в стиле ratio-карточки: тёмный PIL-рендер, герой-панель
# (направление крупно + чипы уверенность/сумма/порог), строки голосов, чипы справа.
# Контроль наложений встроен: карточка с пересечением текстов не рисуется — при
# любом сбое возвращается None и daily просто уходит текстом.
import io
import os as _card_os

import matplotlib as _card_mpl

_FDIR = _card_os.path.join(_card_os.path.dirname(_card_mpl.__file__), "mpl-data", "fonts", "ttf")
_FCREG = _card_os.path.join(_FDIR, "DejaVuSans.ttf")
_FCBOLD = _card_os.path.join(_FDIR, "DejaVuSans-Bold.ttf")

_CB = "#0b0e13"; _CP = "#141821"; _CBR = "#2a2f36"; _CL = "#1c2128"
_CX = "#f5f5f7"; _CM = "#9ba1a6"; _CF = "#6e7681"
_CY = "#e3b341"; _CG = "#3fb950"; _CR = "#f85149"

_RU_DIR = {"LONG": "БЫЧИЙ", "SHORT": "МЕДВЕЖИЙ", "FLAT": "ФЛЭТ"}
_AR_DIR = {"LONG": "▲", "SHORT": "▼", "FLAT": "—"}


def build_forecast_card(total, votes, direction, conf_word, threshold, date_str):
    """votes: [(name, raw_vote, note, base)]. PNG bytes или None."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        rects = []

        def _rect(x0, y0, x1, y1, tag):
            rects.append((x0, y0, x1, y1, tag))

        def _chip(dd, xr, yc, text_, color, font, tag):
            w = dd.textlength(text_, font=font) + 30
            dd.rounded_rectangle([xr - w, yc - 21, xr, yc + 21], radius=14,
                                 outline=color, width=2)
            dd.text((xr - w + 15, yc - 15), text_, font=font, fill=color)
            _rect(xr - w, yc - 21, xr, yc + 21, tag)
            return xr - w

        def _text(dd, x, y, s, font, fill, tag):
            dd.text((x, y), s, font=font, fill=fill)
            bb = dd.textbbox((x, y), s, font=font)
            _rect(bb[0], bb[1], bb[2], bb[3], tag)

        W, M = 1080, 64
        row_h, hero_h = 76, 186
        rows = [v for v in votes]
        H = 118 + 20 + hero_h + 18 + len(rows) * row_h + 112
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(bg).rounded_rectangle([0, 0, W, H], radius=36, fill=_CB)
        img.alpha_composite(bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=36, outline=_CBR, width=2)

        f_tag = ImageFont.truetype(_FCBOLD, 27)
        f_date = ImageFont.truetype(_FCREG, 25)
        f_big = ImageFont.truetype(_FCBOLD, 62)
        f_chip = ImageFont.truetype(_FCBOLD, 23)
        f_name = ImageFont.truetype(_FCBOLD, 28)
        f_note = ImageFont.truetype(_FCREG, 23)
        f_val = ImageFont.truetype(_FCBOLD, 26)
        f_foot = ImageFont.truetype(_FCREG, 24)

        d.ellipse([M, 46, M + 15, 61], fill=_CY)
        _text(d, M + 28, 40, "ПРОГНОЗ ДНЯ", f_tag, _CY, "заголовок")
        d.text((W - M - d.textlength(date_str, font=f_date), 42), date_str, font=f_date, fill=_CF)
        d.line([M, 104, W - M, 104], fill=_CL, width=2)

        y0 = 122
        d.rounded_rectangle([M, y0, W - M, y0 + hero_h], radius=20, fill=_CP, outline=_CBR, width=1)
        col = _CG if direction == "LONG" else (_CR if direction == "SHORT" else _CM)
        ru = _RU_DIR.get(direction, direction)
        ar = _AR_DIR.get(direction, "—")
        _text(d, M + 32, y0 + 24, f"{ar} {ru}", f_big, col, "направление")
        chips = [f"УВЕРЕННОСТЬ: {conf_word.upper()}", f"СУММА {total:+.2f}", f"ПОРОГ {threshold:.2f}"]
        xr = W - M - 32
        for i, ctext in enumerate(chips):
            ccol = _CY if i == 0 else col if i == 1 else _CF
            xr = _chip(d, xr, y0 + 140, ctext, ccol, f_chip, "чип" + str(i)) - 14

        y = y0 + hero_h + 18
        for name, rv, note, base in sorted(rows, key=lambda v: -abs(v[1] * v[3])):
            weighted = rv * base
            d.rounded_rectangle([M, y, W - M, y + row_h - 8], radius=16,
                                fill=_CP, outline=_CBR, width=1)
            vcol = _CG if weighted > 0.01 else (_CR if weighted < -0.01 else _CF)
            mark = "▲" if weighted > 0.01 else ("▼" if weighted < -0.01 else "·")
            chip_w = d.textlength(f"{mark} {weighted:+.2f}", font=f_val) + 30
            _chip(d, W - M - 24, y + (row_h - 8) // 2, f"{mark} {weighted:+.2f}", vcol, f_val, "чип-" + name)
            _text(d, M + 28, y + 11, name, f_name, _CX, "имя-" + name)
            note_s = note or "воздержался"
            max_note_w = (W - M - 24 - chip_w - 16) - (M + 28)
            while d.textlength(note_s, font=f_note) > max_note_w and len(note_s) > 3:
                note_s = note_s[:-1]
            if note_s != (note or "воздержался"):
                note_s += "…"
            _text(d, M + 28, y + 40, note_s, f_note, _CM, "нота-" + name)
            y += row_h

        fy = H - 74
        d.line([M, fy - 16, W - M, fy - 16], fill=_CL, width=2)
        foot_l = "КРИПТОАСИСТ · прогноз не команда на вход"
        _text(d, M, fy, foot_l, f_foot, _CF, "подвал-левый")
        foot_r = "НЕ КОПИРУЙ ВСЛЕПУЮ"
        xr = W - M - d.textlength(foot_r, font=f_foot)
        if xr > M + d.textlength(foot_l, font=f_foot) + 40:
            _text(d, xr, fy, foot_r, f_foot, _CF, "подвал-правый")

        overlaps = []
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                    overlaps.append((a[4], b[4]))
        if overlaps:
            log.error("forecast card overlaps: %s", overlaps)
            return None
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log.error("build_forecast_card: %s: %s", e.__class__.__name__, e)
        return None


def forecast_card_png(st):
    """Карточка сегодняшнего прогноза из state. bytes или None."""
    try:
        f = st.get("forecast") or {}
        rows = f.get("rows")
        if not rows:
            return None
        total = float(f.get("sum") or 0)
        return build_forecast_card(total, rows, f.get("direction") or "FLAT",
                                   _conf_word(total),
                                   float(THRESHOLD if not isinstance(THRESHOLD, float) else THRESHOLD),
                                   f.get("date") or "")
    except Exception as e:
        log.error("forecast_card_png: %s: %s", e.__class__.__name__, e)
        return None
