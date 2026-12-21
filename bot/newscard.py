
"""Карточка главной новости v7: тёмный фон, аккуратная типографика,
живой мини-график цены за 30 дней (если в новости есть тикер) — данные
реальные, через binance.klines (с фоллбеками). При любом сбое — None,
пост уходит текстом."""
import io
import logging
import os
import re
from datetime import datetime, timezone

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
