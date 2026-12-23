"""MACD-контекст и недельный gold-signal («второй голос»).

MACD(12,26,9) по дневным и часовым klines — импульс: гистограмма выше нуля =
импульс вверх, ниже = вниз; рост/падение гистограммы показывает, укрепляется ли
движение. Недельный gold-signal: гистограмма 1w разворачивается вверх из ямы
+ цена в зоне магнита лонгов + Fear&Greed ниже 20 — исторически такие сочетания
предшествовали сильным разворотам (пример пользователя: SOL 23.12.2024).
Это фон, не команда «покупай».
"""
import logging

from . import binance, magnets

log = logging.getLogger(__name__)

SYMS = [("BTCUSDT", "BTC"), ("ETHUSDT", "ETH"), ("SOLUSDT", "SOL"), ("HYPEUSDT", "HYPE")]


def _macd_hist(closes, fast=12, slow=26, signal=9):
    """Гистограмма MACD по списку цен закрытия. None, если данных мало."""
    if len(closes) < slow + signal:
        return None
    kf, ks = 2.0 / (fast + 1), 2.0 / (slow + 1)
    ef = es = closes[0]
    macd_line = []
    for c in closes:
        ef = c * kf + ef * (1 - kf)
        es = c * ks + es * (1 - ks)
        macd_line.append(ef - es)
    ks9 = 2.0 / (signal + 1)
    sig = macd_line[0]
    hist = []
    for m in macd_line:
        sig = m * ks9 + sig * (1 - ks9)
        hist.append(m - sig)
    return hist


def _trend_word(hist):
    if len(hist) < 2:
        return ""
    rising = hist[-1] > hist[-2]
    turn = (hist[-1] >= 0) != (hist[-2] >= 0)
    base = "вверх" if hist[-1] >= 0 else "вниз"
    motion = "укрепляется" if rising else "слабеет"
    mark = " ⚡разворот" if turn else ""
    return f"{base}, {motion}{mark}"


def macd_block(tries_limit=60):
    """Строка-обзор MACD по 4 монетам на дневном и часовом ТФ. Строка или None."""
    lines = ["📈 MACD-контекст (второй голос):"]
    got = False
    for sym, name in SYMS:
        parts = []
        for interval, label in (("1d", "1D"), ("1h", "1H")):
            try:
                kl = binance.klines(sym, interval, tries_limit)
                hist = _macd_hist([k[4] for k in kl])
            except Exception as e:
                log.warning("MACD %s %s: %s", name, interval, e.__class__.__name__)
                continue
            if hist:
                v = hist[-1]
                parts.append(f"{label} {v:+.1f} → {_trend_word(hist)}")
        if parts:
            lines.append(f"  {name}: " + " | ".join(parts))
            got = True
    if not got:
        return None
    lines.append("  (MACD — импульс, фон. Не сигнал на вход: в боковике он шумит.)")
    return "\n".join(lines)


GOLD_TF = "1w"
GOLD_TF_LIMIT = 60
GOLD_FEAR_MAX = 20
GOLD_MAGNET_PCT = 3.0


def _fear_value(st):
    try:
        from . import signals
        fng = signals.fear_greed()
        if fng:
            value, _label, _prev = fng
            st["fng_last"] = value
            return value
    except Exception:
        pass
    return st.get("fng_last")


def gold_state(st, data):
    """Оценка «золотой зоны» по каждой монете.

    Возвращает список строк по монетам, где совпали условия (может быть пуст).
    Условия: недельная гистограмма MACD разворачивается вверх из ямы
    + цена в GOLD_MAGNET_PCT от магнита лонгов + Fear&Greed < GOLD_FEAR_MAX.
    """
    fear = _fear_value(st)
    fear_ok = fear is not None and fear < GOLD_FEAR_MAX
    hits = []
    for sym, name in SYMS:
        price = (data or {}).get(magnets.SYMBOL_PRICE_KEY.get(name, ""), 0)
        if not price:
            continue
        levels = magnets.MAGNETS.get(name, {}).get("long") or []
        nearest, dist_pct = None, None
        for lvl, _why in levels:
            d = (price / lvl - 1) * 100
            if nearest is None or abs(d) < abs(dist_pct):
                nearest, dist_pct = lvl, d
        near_ok = nearest is not None and abs(dist_pct) <= GOLD_MAGNET_PCT
        try:
            kl = binance.klines(sym, GOLD_TF, GOLD_TF_LIMIT)
            hist = _macd_hist([k[4] for k in kl])
        except Exception as e:
            log.warning("Gold %s: %s", name, e.__class__.__name__)
            continue
        if not hist or len(hist) < 3:
            continue
        # разворот из ямы: два последних шага вверх и гистограмма была ниже нуля
        macd_turn = hist[-1] > hist[-2] > hist[-3] and hist[-2] < 0
        if macd_turn:
            pos = "цена в зоне магнита лонгов" if near_ok else f"до магнита {abs(dist_pct):.1f}%"
            fear_note = "" if fear_ok else f", Fear {fear} > {GOLD_FEAR_MAX}"
            hits.append(f"  🟡 {name}: недельный MACD разворачивается из ямы ({pos}{fear_note})")
    if fear_ok and hits:
        pass  # полная зона; частичные совпадения показываем с пометкой выше
    return hits


def gold_line(st, data):
    """Блок для daily/final: отмечает золотую зону, если она активна сейчас."""
    today = None
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
    except Exception:
        pass
    if st.get("gold_active_day") == today:
        return None  # уже отмечали сегодня — не дублируем в постах
    hits = gold_state(st, data)
    if not hits:
        return None
    if all("Fear" in h for h in hits):
        return None  # только частичные совпадения (цена не у магнита) — фон, не зона
    st["gold_active_day"] = today
    return "🟡 ЗОЛОТАЯ ЗОНА:\n" + "\n".join(hits) + "\n  (исторически такие сочетания были редки и сильны. Не инвестрекомендация.)"


def gold_alert(st, data):
    """Отдельный алерт в alerts: полная золотая зона (все три условия)."""
    fear = _fear_value(st)
    fear_ok = fear is not None and fear < GOLD_FEAR_MAX
    if not fear_ok:
        return None
    today = None
    try:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
    except Exception:
        pass
    key = f"gold-{today}"
    if st.get("gold_alerted") == key:
        return None
    hits = [h for h in gold_state(st, data) if "Fear" not in h]
    if not hits:
        return None
    st["gold_alerted"] = key
    return "🟡 ЗОЛОТАЯ ЗОНА (все три условия совпали):\n" + "\n".join(hits) + "\n  Редкое сочетание: неделя разворачивается, цена у магнита, рынок в панике. Не инвестрекомендация."

# v16.1: MACD-карточка в стиле news_card_v3: тёмный PIL-рендер, панели по монетам,
# две гистограммы (1D/1H) с чипами значений под графиком. Текст не заходит в зону
# графика; при любом сбое карточка просто не рисуется — молча, текст остаётся.
import io
import os as _os

import matplotlib as _mpl

_FDIR = _os.path.join(_os.path.dirname(_mpl.__file__), "mpl-data", "fonts", "ttf")
_FC_REG = _os.path.join(_FDIR, "DejaVuSans.ttf")
_FC_BOLD = _os.path.join(_FDIR, "DejaVuSans-Bold.ttf")

_CB = "#0b0e13"; _CP = "#141821"; _CBR = "#2a2f36"; _CL = "#1c2128"
_CX = "#f5f5f7"; _CM = "#9ba1a6"; _CF = "#6e7681"
_CY = "#e3b341"; _CG = "#3fb950"; _CR = "#f85149"


def _hist30(sym, interval):
    try:
        kl = binance.klines(sym, interval, 60)
        hist = _macd_hist([k[4] for k in kl])
    except Exception as e:
        log.warning("macd card hist %s %s: %s", sym, interval, e.__class__.__name__)
        return None
    return hist[-30:] if hist else None


def build_macd_card(rows):
    """rows: [{'name':..,'1D':[hist],'1H':[hist]}...] -> PNG bytes или None."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        from datetime import datetime, timezone, timedelta
        if not rows:
            return None
        W, M, panel_h = 1080, 72, 250
        H = 120 + panel_h * len(rows) + 130
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d0 = ImageDraw.Draw(bg)
        d0.rounded_rectangle([0, 0, W, H], radius=36, fill=_CB)
        img.alpha_composite(bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=36, outline=_CBR, width=2)

        f_tag = ImageFont.truetype(_FC_BOLD, 27)
        f_time = ImageFont.truetype(_FC_REG, 25)
        f_coin = ImageFont.truetype(_FC_BOLD, 36)
        f_lbl = ImageFont.truetype(_FC_BOLD, 22)
        f_val = ImageFont.truetype(_FC_BOLD, 26)
        f_foot = ImageFont.truetype(_FC_REG, 24)

        d.ellipse([M, 48, M + 16, 64], fill=_CY)
        d.text((M + 32, 42), "MACD РАДАР", font=f_tag, fill=_CY)
        d.text((M + 32 + d.textlength("MACD РАДАР", font=f_tag) + 20, 44),
               "· импульс, не команда", font=f_time, fill=_CF)
        now_s = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m %H:%M МСК")
        d.text((W - M - d.textlength(now_s, font=f_time), 44), now_s, font=f_time, fill=_CF)
        d.line([M, 106, W - M, 106], fill=_CL, width=2)

        def _bars(dd, x0, x1, y0, y1, hist, pad=6):
            n = len(hist)
            zero = (y0 + y1) / 2
            span = max(max(abs(x) for x in hist) or 1, 1e-9)
            bw = (x1 - x0) / n
            for i, v in enumerate(hist):
                h = abs(v) / span * ((y1 - y0) / 2 - pad)
                h = max(h, 1)
                col = _CG if v >= 0 else _CR
                if v >= 0:
                    dd.rectangle([x0 + i * bw, zero - h, x0 + (i + 1) * bw - 1, zero], fill=col)
                else:
                    dd.rectangle([x0 + i * bw, zero, x0 + (i + 1) * bw - 1, zero + h], fill=col)
            dd.line([x0, zero, x1, zero], fill="#3a4149", width=1)

        def _chip(dd, x, yc, text, color, font):
            w = dd.textlength(text, font=font) + 32
            dd.rounded_rectangle([x, yc - 21, x + w, yc + 21], radius=14, outline=color, width=2)
            dd.text((x + 16, yc - 15), text, font=font, fill=color)

        y = 134
        for row in rows:
            d.rounded_rectangle([M, y, W - M, y + panel_h - 24], radius=20,
                                fill=_CP, outline=_CBR, width=1)
            d.text((M + 36, y + 16), row["name"], font=f_coin, fill=_CX)
            spans = ((M + 36, (W - M) // 2 - 14, "1D"), ((W - M) // 2 + 14, W - M - 36, "1H"))
            for a, b, label in spans:
                hist = row.get(label) or []
                cy = y + 210
                if not hist:
                    d.text((a, y + 120), f"{label} — нет данных", font=f_lbl, fill=_CF)
                    continue
                v, prev = hist[-1], hist[-2]
                d.text((a, y + 62), label, font=f_lbl, fill=_CF)
                _bars(d, a, b, y + 74, y + 184, hist)
                col = _CG if v >= 0 else _CR
                arrow = "↑" if v > prev else "↓"
                motion = "укрепляется" if v > prev else "слабеет"
                turn = " ⚡разворот" if (v >= 0) != (prev >= 0) else ""
                sig = f"{label} {v:+.0f}{turn} {arrow} {motion}"
                if d.textlength(sig, font=f_val) > (b - a):
                    sig = f"{label} {v:+.0f} {arrow}"
                _chip(d, a, cy, sig, col, f_val)
            y += panel_h

        fy = H - 96
        d.line([M, fy - 18, W - M, fy - 18], fill=_CL, width=2)
        d.text((M, fy), "КРИПТОАСИСТ · MACD(12,26,9): гистограмма выше нуля — импульс вверх", font=f_foot, fill=_CF)
        d.text((M, fy + 34), "в боковике шумит · не инвестрекомендация", font=f_foot, fill=_CF)
        foot2 = "НЕ КОПИРУЙ ВСЛЕПУЮ"
        d.text((W - M - d.textlength(foot2, font=f_foot), fy + 34), foot2, font=f_foot, fill=_CF)

        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log.error("build_macd_card: %s: %s", e.__class__.__name__, e)
        return None


def macd_card_png():
    """Собирает данные и рисует карточку. bytes или None (при сбое — молча)."""
    try:
        rows = []
        for sym, name in SYMS:
            rows.append({"name": name, "1D": _hist30(sym, "1d"), "1H": _hist30(sym, "1h")})
        if not any(r["1D"] or r["1H"] for r in rows):
            return None
        return build_macd_card(rows)
    except Exception as e:
        log.error("macd_card_png: %s: %s", e.__class__.__name__, e)
        return None
