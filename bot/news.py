
"""Крипто-новости v7: фильтр важности, перевод с кешем и фоллбеком,
подача «бомжи-стайл» (HTML: заголовок по содержимому, цитатные блоки,
ссылки) + карточка главной новости от newscard.py.

Философия: новость — не заголовок ради заголовка. Главная новость получает
карточку и суть, остальные — по строке-тезису. Мусор отсеивается весом.
"""
import html as _html
import logging
import random
import re
import time
from difflib import SequenceMatcher

import feedparser

from . import config

log = logging.getLogger(__name__)

try:
    from deep_translator import GoogleTranslator
    translator = GoogleTranslator(source="en", target="ru")
except Exception:
    translator = None
    log.warning("deep_translator недоступен — английские новости будут пропускаться")

_HEADERS = [
    "⚡ Шумно в космосе",
    "👾 Бомжи-дайджест",
    "🧨 Плотность дня",
    "📰 Что стряслось",
    "🔥 Горячее из ленты",
]

# Вес заголовка: чем выше суммарный вес, тем выше место. Ключевые слова в нижнем регистре.
_WEIGHTS = [
    (3, ["hack", "hacked", "exploit", "drain", "breach", "взлом", "взлома", "взлома",
         "украден", "украли", "украт", "bankrupt", "jail", "prison", "charged", "арест",
         "тюрьм", "санкци", "sanction", "etf", "регулятор", "regulator", "суд", "lawsuit",
         "иск ", "запрет", "ban ", "default", "liquidat", "ликвид"]),
    (2, ["listing", "листинг", "delist", "делистинг", "partner", "партнёр", "partnership",
         "fed ", "rate", "ставк", "инфляц", "inflation", "acquire", "покупает", "invest",
         "инвест", "burn", "upgrade", "обновл", "launch", "запуск"]),
]

# Категории: определяют эмодзи и заголовок поста.
_CATEGORY = [
    ("hack", ["hack", "hacked", "exploit", "drain", "breach", "взлом", "украден", "украли"]),
    ("regulator", ["sec ", "regulator", "регулятор", "суд", "lawsuit", "иск ", "запрет", "ban ", "sanction", "санкци"]),
    ("etf", ["etf", "blackrock", "grayscale", "institutional", "институц"]),
    ("ai", ["ai ", "artificial", "anthropic", "openai", " gpt"]),
    ("market", ["fed ", "rate", "ставк", "inflation", "инфляц", "liquidat", "ликвид"]),
]
_CATEGORY_HEADERS = {
    "hack": "💀 Взломы и охота",
    "regulator": "⚖️ Регуляторы взялись",
    "etf": "💸 Институционалы",
    "ai": "🤖 ИИ и технологии",
    "market": "📈 Рынок в цифрах",
}

_EMOJI = {"hack": "💀", "regulator": "⚖️", "etf": "💸", "ai": "🤖", "market": "📈", "misc": "📰"}

# Тикеры для карточки: если в заголовке есть ключевое слово — рисуем живой график цены.
_TICKERS = [
    ("BTCUSDT", "BITCOIN", ["btc", "bitcoin", "битк", "битко"]),
    ("ETHUSDT", "ETHEREUM", ["eth", "ethereum", "эфир", "виталик", "buterin", "волятин"]),
    ("SOLUSDT", "SOLANA", ["solana", "sol ", "sol,", "sol."]),
    ("HYPEUSDT", "HYPERLIQUID", ["hype", "hyperliquid"]),
]


def is_en_source(name, url):
    return "EN" in name or "coindesk" in url or "cryptopotato" in url


def _score(title):
    t = title.lower()
    w = 0
    for points, kws in _WEIGHTS:
        if any(k in t for k in kws):
            w += points
    return w


def _category(title):
    t = title.lower()
    for cat, kws in _CATEGORY:
        if any(k in t for k in kws):
            return cat
    return "misc"


def _ticker_for(title):
    t = title.lower()
    for sym, tag, kws in _TICKERS:
        if any(k in t for k in kws):
            return sym, tag
    return None, None


_TAG_RE = re.compile(r"<[^>]+>")


def _clean_summary(raw, limit=170):
    s = _TAG_RE.sub(" ", raw or "")
    import html as h2
    s = h2.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "…"


def _translate_cached(text, st, budget):
    """Перевод с кешем в state и ретраями. Бюджет на прогон — чтобы не упереться в лимиты."""
    if not text or not text.strip():
        return text, False
    cache = st.setdefault("news_trans", {})
    if text in cache:
        return cache[text], False
    if translator is None or budget["left"] <= 0:
        return text, True
    budget["left"] -= 1
    for attempt in range(2):
        try:
            time.sleep(1.2)
            out = translator.translate(text)
            if out:
                cache[text] = out
                if len(cache) > 400:
                    for k in list(cache)[: len(cache) - 400]:
                        cache.pop(k)
                return out, False
        except Exception as e:
            log.warning("Перевод (попытка %d/2): %s", attempt + 1, e.__class__.__name__)
    return text, True


def build_news(st, mark_sent=True):
    """Собирает новости. Возвращает (html-текст, png-карточка или None)."""
    sent_urls = set(st.get("sent_news_urls") or [])
    sent_titles = set(st.get("sent_news_titles") or [])
    budget = {"left": 8}

    raw_items = []  # (title_raw, summary_raw, link, source, is_en)
    used_sources = set()
    for source_name, url in config.sources:
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            log.error("Ошибка RSS %s: %s", source_name, e)
            continue
        for entry in (feed.entries or []):
            link = getattr(entry, "link", None)
            title = (getattr(entry, "title", "") or "").strip()
            if not link or not title:
                continue
            if "?" in title:
                title = title.split("?")[0].strip()
            if link in sent_urls:
                continue
            if any(SequenceMatcher(None, title.lower(), t).ratio() > 0.8 for t in sent_titles):
                continue
            summary = _clean_summary(getattr(entry, "summary", "") or getattr(entry, "description", ""))
            en = is_en_source(source_name, url)
            raw_items.append([title, summary, link, source_name, en])

    # Русский — первичен. EN: переводим; если переводчик мёртв, а русские есть —
    # EN пропускаем целиком; если русских новостей вообще нет — пускаем EN в оригинале с пометкой.
    ru_items = [it for it in raw_items if not it[4]]
    en_items = [it for it in raw_items if it[4]]
    items = []  # (score, title, summary, link, source, cat, fallback)
    fallback_used = False
    for title_raw, summary_raw, link, source_name, _en in ru_items:
        items.append([_score(title_raw), title_raw, summary_raw, link, source_name, _category(title_raw), False])
    if en_items:
        if not ru_items:
            for title_raw, summary_raw, link, source_name, _en in en_items:
                items.append([_score(title_raw), title_raw, summary_raw, link, source_name, _category(title_raw), True])
                fallback_used = True
        else:
            for title_raw, summary_raw, link, source_name, _en in en_items:
                title, fb = _translate_cached(title_raw, st, budget)
                if not fb:
                    items.append([_score(title), title, summary_raw, link, source_name, _category(title), False])
                else:
                    fallback_used = True

    if not items:
        return None, None

    random.shuffle(items)
    items.sort(key=lambda it: it[0], reverse=True)
    main = items[0]
    rest = items[1:4]

    cat = main[5]
    header = _CATEGORY_HEADERS.get(cat, random.choice(_HEADERS))
    msg = header + "\n\n"

    title, summary, link, source_name = main[1], main[2], main[3], main[4]
    if main[6] is False and summary:
        summary, fb2 = _translate_cached(summary, st, budget) if is_en_source(source_name, "") else (summary, False)
        fallback_used = fallback_used or fb2
    block = f"<b>{_EMOJI.get(cat, '📰')} {_html.escape(title)}</b>"
    if summary:
        block += f"\n{_html.escape(summary)}"
    block += f'\n<a href="{_html.escape(link)}">{_html.escape(source_name)}</a>'
    msg += block + "\n\n"

    for _score_, title, _sum, link, source_name, cat, _fb in rest:
        msg += f'<blockquote>{_EMOJI.get(cat, "📰")} <a href="{link}">{_html.escape(title)}</a> — {_html.escape(source_name)}</blockquote>\n'

    msg += "\nИсточники: " + ", ".join(sorted(set(it[4] for it in items[:4])))
    if fallback_used:
        msg += "\n⚠️ Часть заголовков не переведена — переводчик молчит."

    png = None
    try:
        from . import newscard
        sym, tag = _ticker_for(title)
        if sym:
            png = newscard.build_news_card(title, summary, source_name, sym, tag)
        else:
            png = newscard.build_news_card(title, summary, source_name, None, None)
    except Exception as e:
        log.error("Ошибка карточки новости: %s", e)

    if mark_sent:
        published = [(main[1], main[3])] + [(it[1], it[3]) for it in rest]
        for t, l in published:
            sent_urls.add(l)
            sent_titles.add(t.lower())
        st["sent_news_urls"] = list(sent_urls)[-400:]
        st["sent_news_titles"] = list(sent_titles)[-400:]
        st["last_published_news"] = [list(p) for p in published]

    return msg, png


def get_news(st, mark_sent=True):
    """Совместимая обёртка: для /новости возвращает простой текст без HTML."""
    msg, _png = build_news(st, mark_sent=mark_sent)
    if not msg:
        return None
    plain = _TAG_RE.sub(" ", msg)
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return plain
