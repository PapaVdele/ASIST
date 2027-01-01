
"""Карточка главной новости v7: тёмный фон, аккуратная типографика,
живой мини-график цены за 30 дней (если в новости есть тикер) — данные
реальные, через binance.klines (с фоллбеками). При любом сбое — None,
пост уходит текстом."""
import io
import logging
import os
import re
from datetime import datetime, timezone, timedelta

import matplotlib

matplotlib.use("Agg")
from PIL import Image, ImageDraw, ImageFont

from . import binance

log = logging.getLogger(__name__)

_FONT_DIR = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf")
_F_REG = os.path.join(_FONT_DIR, "DejaVuSans.ttf")
_F_BOLD = os.path.join(_FONT_DIR, "DejaVuSans-Bold.ttf")

_BG = "#0b0e13"
_BORDER = "#2a2f36"
_TEXT = "#f5f5f7"
_MUTED = "#9ba1a6"
_FAINT = "#6e7681"
_ACCENT = "#e3b341"
_LINK = "#4493f8"
_RED = "#f85149"

_TICKERS = [
    ("BTCUSDT", "BITCOIN", ["btc", "bitcoin", "битк", "битко"]),
    ("ETHUSDT", "ETHEREUM", ["eth", "ethereum", "эфир", "виталик", "buterin"]),
    ("SOLUSDT", "SOLANA", ["solana", "sol ", "sol,", "sol."]),
    ("HYPEUSDT", "HYPERLIQUID", ["hype", "hyperliquid"]),
]


def _resolve(title):
    t = title.lower()
    for sym, tag, kws in _TICKERS:
        if any(k in t for k in kws):
            return sym, tag
    return None, None


def _series(sym):
    """30 дневных свечей через binance.klines (с фоллбеками). Возвращает цены закрытия."""
    kl = binance.klines(sym, "1d", 30)
    return [float(k[4]) for k in kl]


def build_news_card(title, summary=None, source=None, symbol=None, tag=None, when=None):
    """PNG-карточка. symbol/tag — тикер из новости; если есть, рисуем график 30д."""
    try:
        if not symbol:
            symbol, tag = _resolve(title or "")
        closes = None
        if symbol:
            try:
                closes = _series(symbol)
            except Exception as e:
                log.warning("График для карточки %s недоступен: %s", symbol, e)

        W, H, R = 1080, 620, 36
        if closes:
            H = 640
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(bg)
        d.rounded_rectangle([0, 0, W, H], radius=R, fill=_BG)
        img.alpha_composite(bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=R, outline=_BORDER, width=2)

        M = 72
        f_tag = ImageFont.truetype(_F_BOLD, 27)
        f_title = ImageFont.truetype(_F_BOLD, 46)
        f_body = ImageFont.truetype(_F_REG, 31)
        f_foot = ImageFont.truetype(_F_REG, 25)
        f_plabel = ImageFont.truetype(_F_BOLD, 26)

        def wrap(text, font, max_w):
            words, lines, cur = (text or "").split(), [], ""
            for w_ in words:
                t = (cur + " " + w_).strip()
                if d.textlength(t, font=font) <= max_w:
                    cur = t
                else:
                    lines.append(cur)
                    cur = w_
            if cur:
                lines.append(cur)
            return lines

        when = when or datetime.now(timezone.utc).strftime("%d.%m %H:%M")
        d.ellipse([M, 48, M + 16, 64], fill=_ACCENT)
        d.text((M + 32, 42), tag or "КРИПТА", font=f_tag, fill=_ACCENT)
        tw = d.textlength(tag or "КРИПТА", font=f_tag)
        d.text((M + 32 + tw + 20, 44), f"· {when}", font=f_foot, fill=_FAINT)

        d.line([M, 106, W - M, 106], fill="#1c2128", width=2)

        y = 150
        for ln in wrap(title, f_title, W - 2 * M):
            d.text((M, y), ln, font=f_title, fill=_TEXT)
            y += 62

        if summary:
            y += 16
            for ln in wrap(summary, f_body, W - 2 * M):
                d.text((M, y), ln, font=f_body, fill=_MUTED)
                y += 44

        if closes:
            gy0 = max(y + 26, 300)
            gy1 = gy0 + 150
            gx0, gx1 = M, W - M
            lo, hi = min(closes), max(closes)
            if hi <= lo:
                hi = lo + 1
            pts = []
            for i, v in enumerate(closes):
                x = gx0 + (gx1 - gx0) * i / max(1, len(closes) - 1)
                yy = gy1 - (gy1 - gy0) * (v - lo) / (hi - lo)
                pts.append((x, yy))
            mask = Image.new("L", (W, H), 0)
            md = ImageDraw.Draw(mask)
            md.polygon([(gx0, gy1)] + pts + [(gx1, gy1)], fill=110)
            grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            gd = ImageDraw.Draw(grad)
            for yy in range(gy0, gy1):
                alpha = int(60 * (1 - (yy - gy0) / max(1, gy1 - gy0)))
                gd.line([(0, yy), (W, yy)], fill=(227, 179, 65, alpha))
            img.paste(grad, (0, 0), mask)
            d.line(pts, fill=_ACCENT, width=4)
            d.ellipse([pts[-1][0] - 7, pts[-1][1] - 7, pts[-1][0] + 7, pts[-1][1] + 7],
                      fill=_ACCENT, outline=_BG, width=3)
            chg = (closes[-1] / closes[0] - 1) * 100
            col = _RED if chg < 0 else "#3fb950"
            d.text((gx0, gy0 - 36), "30 дней", font=f_foot, fill=_FAINT)
            d.text((gx1 - d.textlength(f"{chg:+.1f}%", font=f_plabel), gy0 - 36),
                   f"{chg:+.1f}%", font=f_plabel, fill=col)
            y = gy1

        d.text((M, H - 78), source or "", font=f_foot, fill=_LINK)
        d.text((W - M - d.textlength("КриптоАСИСТ", font=f_foot), H - 78),
               "КриптоАСИСТ", font=f_foot, fill=_FAINT)

        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        buf.seek(0)
        return buf.getvalue()
    except Exception as e:
        log.error("Карточка новости не удалась: %s", e)
        return None

_SERIF = os.path.join(_FONT_DIR, "DejaVuSerif.ttf")
_SERIF_B = os.path.join(_FONT_DIR, "DejaVuSerif-Bold.ttf")

# Газетная палитра: светлая бумага, чёрные чернила, красная плашка выпуска
_PAPER = "#f6f2e7"
_INK = "#14120f"
_MUTED_P = "#4c4a45"
_RULE_SOFT = "#c9c2b2"
_ACCENT_P = "#8b1e1e"


def build_newspaper(items, when=None):
    """Картинка-газета: шапка + до 3 блоков «заголовок + короткое описание».
    Пустых блоков нет: без заголовка новость не попадает в газету.
    Возвращает bytes или None (тогда пост уходит полным текстом)."""
    try:
        items = [it for it in (items or [])
                 if isinstance(it, dict) and (it.get("title") or "").strip()]
        items = items[:3]
        if not items:
            return None
        when = when or datetime.now(timezone(timedelta(hours=3)))

        f_mast = ImageFont.truetype(_SERIF_B, 54)
        f_kick = ImageFont.truetype(_SERIF, 26)
        f_head = ImageFont.truetype(_SERIF_B, 40)
        f_body = ImageFont.truetype(_SERIF, 27)
        f_foot = ImageFont.truetype(_SERIF, 22)

        probe = Image.new("RGB", (10, 10))
        d0 = ImageDraw.Draw(probe)

        def wrap(text, font, max_w):
            words, lines, cur = (text or "").split(), [], ""
            for w_ in words:
                t = (cur + " " + w_).strip()
                if d0.textlength(t, font=font) <= max_w:
                    cur = t
                else:
                    lines.append(cur)
                    cur = w_
            if cur:
                lines.append(cur)
            return lines

        W, M = 1080, 64
        max_w = W - 2 * M

        H = 190  # шапка
        for it in items:
            hl = wrap(it["title"], f_head, max_w)[:3]
            sm = wrap(it.get("summary") or "", f_body, max_w)[:3]
            H += 40 + len(hl) * 52 + ((10 + len(sm) * 38) if sm else 0) + 52
        H += 84  # подвал

        img = Image.new("RGB", (W, H), _PAPER)
        d = ImageDraw.Draw(img)

        mast = "КРИПТОАСИСТ · БРИФИНГ"
        d.text(((W - d.textlength(mast, font=f_mast)) / 2, 40), mast,
               font=f_mast, fill=_INK)
        issue = (f"{when.strftime('%d.%m.%Y')} · "
                 f"{'УТРЕННИЙ' if when.hour < 14 else 'ВЕЧЕРНИЙ'} ВЫПУСК")
        d.text(((W - d.textlength(issue, font=f_kick)) / 2, 112), issue,
               font=f_kick, fill=_MUTED_P)
        d.line([M, 150, W - M, 150], fill=_INK, width=2)
        d.line([M, 154, W - M, 154], fill=_INK, width=1)

        y = 186
        for idx, it in enumerate(items, 1):
            d.text((M, y), f"0{idx}", font=f_kick, fill=_ACCENT_P)
            y += 40
            for ln in wrap(it["title"], f_head, max_w)[:3]:
                d.text((M, y), ln, font=f_head, fill=_INK)
                y += 52
            sm = wrap(it.get("summary") or "", f_body, max_w)[:3]
            if sm:
                y += 10
                for ln in sm:
                    d.text((M, y), ln, font=f_body, fill=_MUTED_P)
                    y += 38
            y += 30
            d.line([M, y, W - M, y], fill=_RULE_SOFT, width=1)
            y += 22

        d.line([M, H - 66, W - M, H - 66], fill=_INK, width=2)
        foot = "КРИПТОАСИСТ · ФАКТЫ БЕЗ ГАЗА"
        d.text((M, H - 56), foot, font=f_foot, fill=_MUTED_P)
        right = f"{when.strftime('%H:%M')} МСК"
        d.text((W - M - d.textlength(right, font=f_foot), H - 56), right,
               font=f_foot, fill=_MUTED_P)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf.getvalue()
    except Exception as e:
        log.error("Газета новостей не удалась: %s", e)
        return None
