
import logging
import random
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


def is_en_source(name, url):
    return "EN" in name or "coindesk" in url or "cryptopotato" in url


def get_news(st, mark_sent=True):
    sent_urls = set(st.get("sent_news_urls") or [])
    sent_titles = set(st.get("sent_news_titles") or [])
    fresh = []
    used_sources = set()
    for source_name, url in config.sources:
        try:
            feed = feedparser.parse(url)
        except Exception as e:
            log.error("Ошибка RSS %s: %s", source_name, e)
            continue
        for entry in feed.entries:
            link = getattr(entry, "link", None)
            title = (getattr(entry, "title", "") or "").strip()
            if not link or not title:
                continue
            if "?" in title:
                title = title.split("?")[0].strip()
            if is_en_source(source_name, url):
                if translator is None:
                    continue
                try:
                    title = translator.translate(title) or title
                except Exception as e:
                    log.error("Ошибка перевода: %s", e)
                    continue
            if link in sent_urls:
                continue
            if any(SequenceMatcher(None, title.lower(), t).ratio() > 0.8 for t in sent_titles):
                continue
            fresh.append((title, link, source_name))
            used_sources.add(source_name)
    if not fresh:
        return None
    random.shuffle(fresh)
    top3 = fresh[:3]
    msg = random.choice(config.humor_headers) + "\n\n"
    published = []
    for title, link, _src in top3:
        msg += f"{random.choice(config.NEWS_EMOJIS)} {title}\n\n"
        published.append((title, link))
    if used_sources:
        msg += "Источники: " + ", ".join(sorted(used_sources))
    if mark_sent:
        for title, link in published:
            sent_urls.add(link)
            sent_titles.add(title.lower())
        st["sent_news_urls"] = list(sent_urls)
        st["sent_news_titles"] = list(sent_titles)
        st["last_published_news"] = [list(p) for p in published]
    return msg
