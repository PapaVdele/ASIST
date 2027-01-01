
import logging
import re
import requests

from . import config

log = logging.getLogger(__name__)


def _apply_html(text):
    """Маркеры \x01url|метка\x02 → кликабельная ссылка; всё остальное экранируем."""
    import html
    pat = re.compile(r"\x01([^|\x02]+)\|([^\x02]*)\x02")
    if not pat.search(text):
        return text
    out, pos = [], 0
    for m in pat.finditer(text):
        out.append(html.escape(text[pos:m.start()]))
        out.append('<a href="' + html.escape(m.group(1), quote=True) + '">' + html.escape(m.group(2)) + "</a>")
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


def _strip_html(text):
    """Фолбэк: голый текст без тегов, если Telegram не принял разметку."""
    return re.sub(r"\x01[^|\x02]+\|([^\x02]*)\x02", r"\1", text)


def _fix_money(text):
    """Стиль: тысячи через пробел, не через запятую — $38 850 000, а не $38,850,000."""
    if not text:
        return text or ""
    try:
        return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", " ", text)
    except Exception:
        return text


def send_message(chat_id, text, disable_preview=True, parse_mode=None):
    text = _fix_money(text or "")
    full_text = text
    has_links = "\x01" in text
    if has_links:
        text = _apply_html(text)
        parse_mode = "HTML"
    if not config.BOT_TOKEN:
        log.error("BOT_TOKEN не задан — сообщение не отправлено")
        return False
    chunks = []
    rest = text
    while rest:
        chunks.append(rest[:4000])
        rest = rest[4000:]
    ok = True
    for chunk in chunks:
        sent = False
        for attempt in range(2):  # одна повторная попытка при сетевом сбое
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": chunk,
                        "disable_web_page_preview": disable_preview,
                        **({"parse_mode": parse_mode} if parse_mode else {}),
                    },
                    timeout=30,
                )
                if r.ok:
                    sent = True
                    break
                log.error("Ошибка Telegram %s: %s", r.status_code, r.text[:300])
                if r.status_code < 500:
                    break  # 4xx — повтор не поможет (неверный токен/чат)
            except Exception as e:
                log.error("Ошибка отправки в Telegram (попытка %d): %s", attempt + 1, e)
        if not sent:
            ok = False
    if not ok and has_links:
        # Фолбэк: Telegram не принял разметку — шлём голый текст, чтобы пост не потерялся
        plain = _strip_html(full_text)
        while plain:
            chunk, plain = plain[:4000], plain[4000:]
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendMessage",
                    json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": disable_preview},
                    timeout=30,
                )
                if r.ok:
                    ok = True
                    log.info("HTML-пост не прошёл — отправил голый текст")
            except Exception as e:
                log.error("Фолбэк-отправка: %s", e)
    return ok


def get_updates(offset):
    if not config.BOT_TOKEN:
        return []
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{config.BOT_TOKEN}/getUpdates",
            params={"offset": offset, "timeout": 0, "limit": 25},
            timeout=30,
        )
        data = r.json()
        if not data.get("ok"):
            # 409 — конфликт с polling на другой машине; просто пропускаем
            log.error("getUpdates ошибка: %s", str(data)[:300])
            return []
        return data.get("result", [])
    except Exception as e:
        log.error("Ошибка getUpdates: %s", e)
        return []


def send_photo(chat_id, photo_bytes, caption=None):
    """Отправка изображения с подписью. Возвращает True/False."""
    if not config.BOT_TOKEN or not photo_bytes:
        return False
    caption = _fix_money(caption or "")
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendPhoto",
            data={"chat_id": chat_id, "caption": caption[:1000]},
            files={"photo": ("chart.png", photo_bytes, "image/png")},
            timeout=60,
        )
        data = resp.json()
        if not data.get("ok"):
            log.error("Ошибка Telegram sendPhoto %s: %s", resp.status_code, data)
            return False
        return True
    except Exception as e:
        log.error("Ошибка Telegram sendPhoto: %s", e)
        return False
