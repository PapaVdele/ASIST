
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

# Шапка-бренд фиксирована: посты новостей всегда начинаются с «Шумно в космосе».
# Разнообразие — в самих строках (эмодзи, рифмы, панчи), а не в шапке.
_HEADERS = [
    "⚡ Шумно в космосе",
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


# Домены англоязычных источников. ВАЖНО: раньше решала подстрока "EN" в имени —
# из-за этого Decrypt, U.Today, Bitcoinist и AmbCrypto считались «русскими»,
# и их английские заголовки попадали в пост без перевода. Теперь по URL.
_EN_DOMAINS = (
    "coindesk", "cryptopotato", "decrypt.co", "u.today",
    "ambcrypto", "bitcoinist", "cointelegraph.com",
)


def is_en_source(name, url):
    u = (url or "").lower()
    if "/ru" in u:  # русская версия зеркала (например, cointelegraph.com/ru/rss)
        return False
    return any(d in u for d in _EN_DOMAINS) or "EN" in (name or "")


_FILLER_RE = [
    re.compile(r"(?i)\bhere('s| is|'re| are)?\s*(what|why|how)[^.!?]*$"),
    re.compile(r"(?i)\bwhat we know so far\b[,.!]?\s*"),
    re.compile(r"(?i)\bhere is what we know\b[,.!]?\s*"),
    re.compile(r"(?i)\bis suddenly\b"),
    re.compile(r"(?i)\bsuddenly\s+"),
    re.compile(r"(?i)^(breaking|report|just in|update)[:\s]+"),
]

_CRYPTO_RE = re.compile(r"(?i)\b(btc|bitcoin|биткоин|биткойн|crypto|крипто|криптовалют|крипт|eth\b|ethereum|эфир(иум)?|solana|sol\b|xrp|ripple|altcoin|альткоин|токен|token|блокчейн|blockchain|defi|nft|стейблкоин|stablecoin|листинг|делистинг|майнинг|мининг|бирж|exchang|кошел|wallet|etf|халвинг|halving|web3|tether|usdt|usdc|аирдроп|airdrop|банкрот|liquidat|ликвид|фьючерс|опцион|протокол|смарт-контракт|uniswap|aave|chainlink|dogecoin|doge|shiba|toncoin|tron|binance|coinbase|bybit|okx|kraken|hyperliquid|lido|ondo|monero)")
_SMALL_BTC_RE = re.compile(r"(?i)(\d+(?:[.,]\d+)?(?: ?\d{3})*)\s*(btc|биткоин|биткойн)")


def _small_wallet_btc(title):
    """True — заголовок про перемещение менее 100 BTC: шум, не рынок."""
    m = _SMALL_BTC_RE.search(title)
    if not m:
        return False
    s = m.group(1).strip()
    try:
        if re.match(r"^\d+,\d+$", s):
            v = float(s.replace(",", "."))
        else:
            v = float(s.replace(" ", "").replace(",", ""))
    except ValueError:
        return False
    return v < 100



# v16.4: корпоративные названия («SOL Strategies», «MicroStrategy Inc»)
# — компании, а не монеты: не скармливаем их рыночным шаблонам.
_COMPANY_RE = re.compile(r"(?i)\b(strategies|strategy|holdings|group|corp\.|inc\.|ltd\.|capital|labs|ventures)\b")

_PUNCH_MAX = 80

# ---- известные имена (ищем в заголовке как есть) ----
_KNOWN_SUBJ = [
    "MicroStrategy", "Strategy", "MSTR", "BlackRock", "Bitcoin", "Биткоин",
    "Ethereum", "ETH", "Эфириум", "Solana", "SOL", "XRP", "Ripple", "Dogecoin",
    "DOGE", "Shiba Inu", "Shiba", "SHIB", "Ondo", "Lido", "LDO", "Hyperliquid",
    "HYPE", "Toncoin", "TON", "Tron", "TRX", "Cardano", "ADA", "Avalanche",
    "AVAX", "Binance", "Coinbase", "Bybit", "Kraken", "OKX", "Bitfinex",
    "KuCoin", "Gate", "Robinhood", "Revolut", "Google", "Apple", "Tesla",
    "Grayscale", "Fidelity", "SEC", "Microsoft", "Наделла", "Сатья",
    "Amazon", "Stripe", "OpenAI", "Saylor", "Майкл Сейлор", "Invesco",
    "WisdomTree", "Bitwise", "Riot", "Marathon", "Galaxy Digital",
    "Bitget", "HTX", "MEXC", "BingX", "Deribit", "WazirX", "BitMEX",
    "CME", "CBOE", "Vanguard", "Nvidia", "Anthropic", "Visa", "ФРС", "JPMorgan", "Goldman", "Visa",
    "Mastercard", "PayPal", "Trump", "Трамп", "Shibarium", "Litecoin",
    "Лайткоин", "LTC", "BNB", "FTX", "Polygon", "MATIC", "Polkadot",
    "Chainlink", "LINK", "Aptos", "Sui", "IOTA", "Tether", "USDT", "USDC",
    "Circle", "Pompliano", "Buterin", "Маск", "Musk", "Kusama", "Shytoshi",
    "Curve", "Uniswap", "Arbitrum", "Base", "Ronin", "Polymarket", "Kalshi",
    "Genesis", "DCG", "Monero", "XMR", "Zcash", "Pepe", "PEPE", "WIF",
    "Bonk", "FLOKI", "Notcoin", "Jupiter", "JUP", "Pyth", "Starknet",
    "zkSync", "Monad", "Berachain", "Cathie Wood", "Северная Корея",
    "Северокорей", "Chainalysis", "МВФ", "G7",
]

# ---- бомж-шаблоны: строка собирается из фактов заголовка ----
_TPL = {
    "hack": [
        "{сумма} ушло в закат — вряд ли кто вернёт назад.",
        "Пароли в пепел — кидалы при деле.",
        "Дыра глубока — скам издалека.",
        "{сумма} сбежало в туман — снова в чате серый обман.",
        "Про {суб} говорят: взлом.",
    ],
    "regulator": [
        "{суб} в центре внимания регулятора.",
        "Бумаги пыхтят — хомяки не спят.",
        "Регулятор в игре — рынок в миноре.",
    ],
    "regulator_court": [
        "Суд навестил {суб}. Следим за исходом.",
        "{суб} и суд: счёт ещё не закрыт.",
    ],
    "etf": [
        "Кран открыли — институционалы налили.",
        "{суб} одобрили ETF. Ларёк открыт.",
        "ETF в деле — {суб} в канале.",
        "Зелёный свет: {суб} в списке.",
    ],
    "market_up": [
        "{суб} +{процент}. Лифт наверх.",
        "{суб} +{процент}. Поезд ушёл.",
        "Курс рвёт вверх — толпа отстала от всех.",
    ],
    "market_down": [
        "{суб} −{процент}. Кровь по полу.",
        "{суб} −{процент}. Дно найдено. Копаем глубже.",
        "Кровь на стенах — пусто на счетах.",
        "Стакан красный — рынок в панике напрасной.",
    ],
    "market": [
        "{суб} качает {процент}. Держись за ремни.",
        "Качает в бок — держись, голубок.",
    ],
    "ai": [
        "ИИ строит планы — рынок в тумане.",
        "{суб} и ИИ: будущее уже тут.",
    ],
    "misc": [
        "{суб} на радаре.",
        "{суб} шуршит. Кто услышал — тот в теме.",
        "Фон гудит — толпа молчит.",
        "Шум в космосе — рынок в минусе.",
    ],
}

_SLITLESS_TPL = {
    "hack": ["Взлом. Классика жанра.", "Опять взлом. Сюрприз нулевой.", "Хакеры не дремлют."],
    "regulator": ["Регулятор проснулся.", "Бюрократия в строю."],
    "regulator_court": ["Суд в деле.", "Юристы не пропьют."],
    "etf": ["Кран открыли. Конвейер гудит."],
    "market": ["Рынок кипит.", "Волны. Приливы."],
    "market_down": ["Кровь по полу.", "Стакан красный."],
    "market_up": ["Зелёный градиент."],
    "ai": ["ИИ не спит."],
    "misc": ["Фон гудит."],
}

_PUNCH_TAILS = {
    "hack": ["Деньги не вернёшь.", "Классика жанра.", "Касса уехала.", "Активы в закат.", "Дырка нашлась — касса унеслась."],
    "regulator": ["Правила меняются.", "Прецедент.", "Гайки крутятся.", "Бумажки решают."],
    "etf": ["Смарт-деньги зашли.", "Ларёк открыт.", "Мясо на входе.", "Поток открыт.", "Ларёк открыт — поток летит."],
    "ai": ["Роботы не спят.", "Будущее уже тут.", "Технологии не ждут."],
    "market": ["Толпа не права.", "Терпение решает.", "Жадность — не стратегия.", "Терпение — тоже позиция.", "Стеклотару сдал — в дело попал.", "Кто в стекле — тот в деле.",],
    "misc": ["Фиксируем.", "На радар.", "Не пыль.", "Чилим.", "Замечено.", "Всё по чести."],
}

_AMT_RE = re.compile(
    r"(\$?\s?\d[\d.,]*\s?(?:млн|млрд|миллион\w*|миллиард\w*|тыс\.|трлн|billion|million|bn|b\b|m\b))"
)
_PCT_RE = re.compile(r"\d+(?:[.,]\d+)?\s?%")
_DOWN_KEYS = ["пад", "минус", "сниж", "обвал", "крах", "минимум", "рухн", "дешев",
              "утрат", "slump", "plunge", "crash", "fall", "drop", "low", "dip", "dump", "sink"]
_UP_KEYS = ["раст", "подск", "рале", "максим", "восстан", "взлет", "рост", "прыг",
            "surge", "rally", "jump", "rise", "gain", "record", "soar", "pump", "hit a high"]


_STOP_WORDS = {
    "за", "на", "в", "по", "с", "и", "о", "от", "до", "к", "у", "при", "об", "что", "как",
    "the", "of", "to", "a", "an", "for", "in", "on", "with", "is", "are", "and", "all",
}


def _trim_hanging(s):
    words = s.split()
    while len(words) > 1 and words[-1].lower().strip(".,;:…") in _STOP_WORDS:
        words.pop()
    return " ".join(words)


def _clean_headline(title):
    t = (title or "").strip()
    if ":" in t:
        tail_part = t.split(":", 1)[1].strip()
        if len(tail_part) >= 20:
            t = tail_part
    for rx in _FILLER_RE:
        t = rx.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .,;-–—\u2012\u2013\u2014")
    return t


def _find_subj(t):
    best_idx, best = None, None
    low = t.lower()
    for name in _KNOWN_SUBJ:
        idx = low.find(name.lower())
        if idx == -1:
            continue
        if best_idx is None or idx < best_idx or (idx == best_idx and len(name) > len(best)):
            best_idx, best = idx, name
    if best:
        return best
    return None


_RU_UNITS = {"billion": "млрд", "bn": "млрд", "b": "млрд",
             "million": "млн", "m": "млн"}


def _find_amount(t):
    """Сумма из заголовка в однозначном формате: всегда с $ и русскими единицами.
    «900 млн» читается как прогноз цены — «$900 млн» читается как деньги."""
    m = _AMT_RE.search(t.lower())  # маленькие буквы, чтобы ловить B/M/bn/m
    if not m:
        return None
    amt = re.sub(r"\s+", " ", m.group(1).strip())
    if not re.search(r"(?i)млн|млрд|тыс|трлн|billion|million|bn|\bb\b|\bm\b", amt):
        return None  # голая цифра без единицы — из заголовка непонятно, что это

    def _ru(mo):
        unit = mo.group(0).lower()
        return _RU_UNITS.get(unit, unit)
    amt = re.sub(r"(?i)(млн|млрд|миллион\w*|миллиард\w*|тыс\.|трлн|billion|million|bn|b\b|m\b)",
                 _ru, amt)
    if not amt.startswith("$"):
        amt = "$" + amt
    amt = re.sub(r"(\d)(?=млн|млрд|тыс\.|трлн)", r"\1 ", amt)  # «23.40M» -> «23.40 млн»
    return amt


def _mkt_key(t):
    low = t.lower()
    down = any(k in low for k in _DOWN_KEYS)
    up = any(k in low for k in _UP_KEYS)
    if down and not up:
        return "market_down"
    if up and not down:
        return "market_up"
    return "market"


_MISS = "\u27C2"


def _fill(tpl, sub, amt, pct):
    return (tpl.replace("{суб}", sub or _MISS).replace("{сумма}", amt or _MISS)
               .replace("{процент}", pct or _MISS))


# Эмодзи-пулы по категориям: одна и та же категория не должна машинально
# лепить один и тот же значок (взломы — не только черепа).
_EMOJI_POOL = {
    "hack": ["💀", "🩸", "🕳️", "💣", "🚨", "🪦"],
    "regulator": ["⚖️", "📜", "🕵️", "🏛️", "🚩"],
    "regulator_court": ["⚖️", "🧑‍⚖️", "📜", "🔔"],
    "etf": ["💸", "🏦", "🐋", "🧱"],
    "market": ["📊", "🌊", "🎯"],
    "market_down": ["🩸", "📉", "🧊", "🪤"],
    "market_up": ["🚀", "📈", "🔥", "✅"],
    "ai": ["🤖", "🧠", "🤯"],
    "misc": ["📰", "🌐", "📡", "🔔", "🛰️"],
}


def _pick_emo(cat):
    pool = _EMOJI_POOL.get(cat)
    return random.choice(pool) if pool else "📰"


def _punch(title, cat, tail_budget=None):
    """Перефразирование в одну строку-выстрел: факты из заголовка +
    случайная бомж-формула (панч, рифма, метафора). Не копия заголовка."""
    t = _clean_headline(title)
    if not t:
        t = (title or "").strip()
    if not t:
        return f"{_pick_emo(cat)} —"
    used = tail_budget.get("lines", set()) if tail_budget else set()

    sub = _find_subj(t)
    amt = _find_amount(t)
    pct_m = _PCT_RE.search(t)
    pct = pct_m.group(0).replace(" ", "") if pct_m else None

    key = cat
    if cat == "market":
        key = _mkt_key(t)
        if pct:
            try:
                if float(pct.rstrip("%").replace(",", ".")) > 30:
                    key = "market"  # огромный процент — дисбаланс, не ход цены
            except Exception:
                pass
    elif cat == "misc":
        low = t.lower()
        if (pct or any(k in low for k in _UP_KEYS) or any(k in low for k in _DOWN_KEYS)) \
                and not _COMPANY_RE.search(t):
            key = _mkt_key(t)  # «SOL Strategies» — компания, а не монета SOL
    if cat == "regulator" and "суд" in t.lower():
        key = "regulator_court"

    emo = _pick_emo(key)

    pool = list(_TPL.get(key, _TPL["misc"])) if sub else []

    def _tpl_score(tpl):
        s = 0
        if "{процент}" in tpl and pct:
            s += 2
        if "{сумма}" in tpl and amt:
            s += 2
        if "{суб}" in tpl and sub:
            s += 1  # шаблон с субъектом ценнее безликой заготовки
        if sub and "{суб}" not in tpl:
            s -= 10  # v16.4: субъект известен — безликая строка непонятна
        return s
    random.shuffle(pool)
    pool.sort(key=_tpl_score, reverse=True)

    for tpl in pool:
        line = _fill(tpl, sub, amt, pct)
        if _MISS in line:
            continue  # слот не заполнен фактом — шаблон не подошёл
        line = line.replace("  ", " ").strip()
        if line and line[-1] in ",;:-–—":
            line = line[:-1].rstrip()
        if not line:
            continue
        if not line.endswith((".", "!", "?")):
            line += "."
        full = f"{emo} {line}"
        if full in used or line in used:
            continue
        if tail_budget is not None:
            tail_budget.setdefault("lines", set()).add(full)
            tail_budget["lines"].add(line)
        return full

    # фоллбек: ядро заголовка + хвост-мнение — несёт хоть какой-то факт
    # запятая внутри числа (96,3%) — не разделитель предложений
    parts = t.split(",")
    core = parts[0].strip(" .,;-–—")
    if len(parts) > 1 and re.match(r"\s*\d", parts[1]):  # «96,3%» — запятая внутри числа
        core = (parts[0].strip() + "," + parts[1]).strip(" .,;-–—")
    if len(core) > 90:
        cut = core[:88]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        ws = cut.split()
        while len(ws) > 1 and ws[-1].lower().strip(".,;:") in _STOP_WORDS:
            ws.pop()
        cut = " ".join(ws)
        core = cut.rstrip(" ,.;:-–—") + "…"
    core = _trim_hanging(core) if "…" not in core else core
    if not core:
        core = t[:90]
    if len(core.strip(" .,…")) >= 12:
        tail = None
        if tail_budget is not None:
            for cand in _PUNCH_TAILS.get(key, _PUNCH_TAILS["misc"]):
                if cand not in tail_budget.get("used", set()):
                    tail = cand
                    break
            if tail:
                tail_budget["used"].add(tail)
        if core and not core.endswith((".", "!", "?", "…")):
            core += "."
        full = f"{emo} {core}"
        if tail and len(full) + len(tail) + 2 <= _PUNCH_MAX:
            full += " " + tail
        if full not in used and core not in used:
            if tail_budget is not None:
                tail_budget.setdefault("lines", set()).add(full)
                tail_budget["lines"].add(core)
            return full

    # совсем короткое ядро — безличная заготовка
    for line in _SLITLESS_TPL.get(key, []):
        full = f"{emo} {line}"
        if full in used or line in used:
            continue
        if tail_budget is not None:
            tail_budget.setdefault("lines", set()).add(full)
            tail_budget["lines"].add(line)
        return full
    return f"{emo} —"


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


def _clean_summary(raw, limit=200):
    """Суть из RSS. Обрезаем по границе предложения, а не по слову."""
    s = _TAG_RE.sub(" ", raw or "")
    import html as h2
    s = h2.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    m = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if m > 40:
        return cut[: m + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "…"


def _mymemory_translate(text):
    """Запасной канал перевода: MyMemory API, без ключей. None — не вышло."""
    try:
        import requests
        import urllib3
        urllib3.disable_warnings()
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text[:450], "langpair": "en|ru"},
            timeout=10, verify=False,
        )
        if r.status_code == 200:
            out = ((r.json() or {}).get("responseData") or {}).get("translatedText") or ""
            out = (out or "").strip()
            if out and not out.upper().startswith(("MYMEMORY WARNING", "QUERY LENGTH", "INVALID")):
                return out
    except Exception as e:
        log.warning("MyMemory: %s", e.__class__.__name__)
    return None


def _gtx_translate(text):
    """Канал 2: публичный gtx-эндпоинт Google (не deep_translator). None — не вышло."""
    try:
        import requests
        import urllib3
        urllib3.disable_warnings()
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": (text or "")[:450]},
            timeout=12, verify=False,
        )
        if r.status_code == 200:
            data = r.json()
            out = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
            if out.strip():
                return out.strip()
    except Exception as e:
        log.warning("gtx: %s", e.__class__.__name__)
    return None


_LINGVA_HOSTS = ["lingva.ml", "lingva.garudalinux.org"]


def _lingva_translate(text):
    """Канал 4: Lingva (открытый фронтенд Google-перевода), несколько хостов."""
    import requests
    import urllib3
    urllib3.disable_warnings()
    frag = (text or "")[:400].replace(" ", "%20")
    for host in _LINGVA_HOSTS:
        try:
            r = requests.get("https://" + host + "/api/v1/en/ru/" + frag, timeout=10, verify=False)
            if r.status_code == 200:
                out = ((r.json() or {}).get("translation") or "").strip()
                if out:
                    return out
        except Exception as e:
            log.warning("Lingva %s: %s", host, e.__class__.__name__)
    return None


def _translate_cached(text, st, budget):
    """Перевод с кешем в state и ретраями. Бюджет на прогон — чтобы не упереться в лимиты."""
    if not text or not text.strip():
        return text, False
    cache = st.setdefault("news_trans", {})
    if text in cache:
        return cache[text], False
    if budget["left"] <= 0:
        return text, True
    budget["left"] -= 1
    for attempt in range(2):
        try:
            if translator is not None:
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
        # канал 2: gtx-эндпоинт Google — терпимее к облачным IP
        out_g = _gtx_translate(text)
        if out_g:
            cache[text] = out_g
            if len(cache) > 400:
                for k in list(cache)[: len(cache) - 400]:
                    cache.pop(k)
            return out_g, False
        # канал 3: MyMemory (без ключей, спасает, когда Google режет IP Actions)
        out2 = _mymemory_translate(text)
        if out2:
            cache[text] = out2
            if len(cache) > 400:
                for k in list(cache)[: len(cache) - 400]:
                    cache.pop(k)
            return out2, False
    out3 = _lingva_translate(text)
    if out3:
        cache[text] = out3
        if len(cache) > 400:
            for k in list(cache)[: len(cache) - 400]:
                cache.pop(k)
        return out3, False
    return text, True


# EN-новость без крипто-ключа в заголовке — макро/AI-шум (Tesla, Cohere, Microsoft):
# в пост не выходит, перевод не тратим. Крипто-сюжеты со словом «China» проходят.
_CRYPTO_EN = ["btc", "bitcoin", "ethereum", "crypto", "token", "coin", "blockchain",
              "solana", "xrp", "etf", "stablecoin", "defi", "nft", "exchange",
              "mining", "miner", "altcoin", "usdt", "usdc", "binance", "coinbase",
              "tether", "whale", "wallet", "satoshi", "airdrop", "listing", "rug",
              "memecoin", "hyperliquid", "stable"]


def build_news(st, mark_sent=True):
    """Собирает новости. Возвращает (html-текст, png-карточка или None).
    Правила: русский — первичен; EN-заголовки всегда через перевод, сырой
    английский в пост НЕ выходит никогда; главный панч живёт на карточке
    (в тексте — только если карточку собрать не удалось), дублей нет."""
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
                title = re.sub(r"\?", " ", title)
                title = re.sub(r"\s+", " ", title).strip()
            if link in sent_urls:
                continue
            if any(SequenceMatcher(None, title.lower(), t).ratio() > 0.8 for t in sent_titles):
                continue
            summary = _clean_summary(getattr(entry, "summary", "") or getattr(entry, "description", ""))
            en = is_en_source(source_name, url)
            raw_items.append([title, summary, link, source_name, en])

    # Русский — первичен. EN переводим всегда; непереведённые заголовки НЕ публикуем —
    # тишина до следующего цикла лучше, чем «дно» на английском.
    ru_items = [it for it in raw_items if not it[4]]
    en_items = [it for it in raw_items if it[4]]
    items = []  # (score, title, summary_raw, link, source, cat, is_en)
    for title_raw, summary_raw, link, source_name, _en in ru_items:
        items.append([_score(title_raw), title_raw, summary_raw, link, source_name, _category(title_raw), False])
    for title_raw, summary_raw, link, source_name, _en in en_items:
        if not any(k in title_raw.lower() for k in _CRYPTO_EN):
            continue  # без крипто-ключа — макро/AI-шум, не наш язык
        title, fb = _translate_cached(title_raw, st, budget)
        if fb:
            continue  # сырой английский не выходит в пост никогда
        # один и тот же сюжет в русской и английской подаче не дублируем
        if any(SequenceMatcher(None, title.lower(), it[1].lower()).ratio() > 0.7 for it in items):
            continue
        items.append([_score(title), title, summary_raw, link, source_name, _category(title), True])

    if not items:
        return None, None

    # внутри-цикловый дедуп: одна новость у трёх источников — не три блока,
    # оставляем самую сильную подачу
    seen_run = []
    unique_items = []
    for it in sorted(items, key=lambda x: -x[0]):
        if any(SequenceMatcher(None, it[1].lower(), t).ratio() > 0.75 for t in seen_run):
            continue
        seen_run.append(it[1].lower())
        unique_items.append(it)
    items = unique_items

    # v16.3: фильтр качества. Без крипто-контекста не публикуем вовсе
    # (макро/ИИ/корпоративный шум — не для группы). Кошельки меньше 100 BTC —
    # не рынок. Слабые без конкретики (сумма/процент) тоже выбрасываем:
    # тишина лучше дна, «спит = молчит».
    items = [it for it in items
             if (_CRYPTO_RE.search(it[1]) or _ticker_for(it[1])[0])
             and not _small_wallet_btc(it[1])]
    items = [it for it in items
             if it[0] >= getattr(config, "NEWS_MIN_SCORE", 2)
             or (it[2] and (_find_amount(it[1]) or _find_pct(it[1])))]
    if not items:
        return None, None
    random.shuffle(items)
    items.sort(key=lambda it: it[0], reverse=True)

    # Газета: до 3 новостей «заголовок + описание». Без описания — не берём:
    # пустых блоков и пустых квадратов в стиле нет.
    paper = []
    for it in items[:3]:
        summ = None
        if it[2]:
            if it[6]:  # EN-источник: на картинку только перевод
                s, fb = _translate_cached(it[2], st, budget)
                if not fb:
                    summ = s
            else:
                summ = it[2]
        if not summ:
            continue
        paper.append({"title": it[1], "summary": summ, "source": it[4],
                      "cat": it[5], "link": it[3]})

    if not paper:
        return None, None

    # текст не голодает: если в газете меньше трёх новостей (у части нет
    # описаний), добираем комментарии за счёт остальных новостей выпуска
    paper_links = {x["link"] for x in paper}
    text_items = list(paper)
    for it in items:
        if len(text_items) >= 3:
            break
        if it[3] in paper_links:
            continue
        text_items.append({"title": it[1], "source": it[4],
                           "cat": it[5], "link": it[3]})

    png = None
    try:
        from . import newscard
        png = newscard.build_newspaper(paper)
    except Exception as e:
        log.error("Ошибка газеты новостей: %s", e)

    if png:
        # газета несёт факты (заголовки + описания),
        # текст — комментарии: перепев запрещён, судья выбирает лучший вариант
        tb = {"used": set()}
        used = st.get("_used_comments") or []
        lines = [_post_header(st)]
        chosen = []
        for k, it in enumerate(text_items, 1):
            sub = _find_subj(it["title"]) or _guess_subj(it["title"])
            c, _sc = _best_comment(it["title"], it["cat"], sub,
                                   _find_amount(it["title"]), _find_pct(it["title"]),
                                   used, tb)
            if sub and c and len(c) <= 70 and sub.lower() not in c.lower():
                c = sub + ": " + c
            chosen.append(c)
            lines.append(f"{k}. {c}")
        if mark_sent:
            for c in chosen:
                if c:
                    used.append(c.strip().lower())
            st["_used_comments"] = used[-60:]
        msg = "\n".join(lines) + "\n\n🤝 Ю андестенд ми."
    else:
        # газеты нет — полный текст: заголовок + панч под ним (старый формат)
        header = random.choice(_HEADERS)
        msg = header + "\n\n"
        tb = {"used": set()}
        for it in paper:
            msg += f"<b>{_html.escape(it['title'])}</b>\n{_punch(it['title'], it['cat'], tb)}\n\n"

    msg += "\nИсточники: " + ", ".join(sorted(set(x["source"] for x in text_items)))
    msg += f'\n<a href="{_html.escape(text_items[0]["link"])}">ссылка →</a>'

    if mark_sent:
        published = [(x["title"], x["link"]) for x in text_items]
        for t, l in published:
            sent_urls.add(l)
            sent_titles.add(t.lower())
        st["sent_news_urls"] = list(sent_urls)[-400:]
        st["sent_news_titles"] = list(sent_titles)[-400:]
        st["last_published_news"] = [list(x) for x in published]

    return msg, png

def get_news(st, mark_sent=True):
    """Совместимая обёртка: для /новости возвращает простой текст без HTML."""
    msg, _png = build_news(st, mark_sent=mark_sent)
    if not msg:
        return None
    plain = _TAG_RE.sub(" ", msg)
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return plain

# ---------- Комментарий-движок: перепев запрещён ----------
# Глагольно-смысловая карта: у крипто-заголовков ~40 повторяющихся действий.
# Переписываем действие в живой русский, иначе комментарий считается эхом.
_VERB_MAP = {
    "снизить стоимость": "уронить цену",
    "получила лицензию": "получила пропуск",
    "получил лицензию": "получил пропуск",
    "подал в суд": "таскает по судам",
    "подаёт в суд": "таскает по судам",
    "подают в суд": "таскают по судам",
    "призвала": "давит", "призвал": "просит", "призвали": "давят",
    "одобрила": "пропустила", "одобрил": "пропустил", "одобрили": "пропустили",
    "взломал": "вскрыл", "взломала": "вскрыла", "взломали": "вскрыли",
    "украл": "утащил", "украла": "утащила", "украли": "утащили",
    "запустила": "выкатила", "запустил": "выкатил", "запустили": "выкатили",
    "приобрёл": "затарился", "приобрел": "затарился", "приобрела": "затарилась",
    "купил": "затарился", "купила": "затарилась", "купили": "затарились",
    "продал": "сливает", "продала": "сливает",
    "предложил": "выкатил идею", "предложила": "выкатила идею", "предлагает": "выкатил идею",
    "подписал": "подмахнул", "подписала": "подмахнула",
    "планирует": "собирается", "планируют": "собираются",
    "раскрыл": "вскрыл", "раскрыла": "вскрыла", "обнаружили": "вскрыли",
    "предупредил": "предупреждает", "предупредила": "предупреждает",
    "прогнозирует": "ставит на", "ожидает": "ставит на",
    "продлил": "тянет срок", "расширил": "тянет срок",
    "поднял": "подкрутил", "повысил": "подкрутил",
    "упал": "присел", "упала": "присела", "снизился": "присел",
    "вырос": "подрос", "выросла": "подросла", "подорожал": "подрос",
    "арестовал": "прихватил", "арестовали": "прихватили",
    "обвинил": "грозит", "обвинила": "грозит",
    "заявил": "заявляет", "заявила": "заявляет",
    "объявила": "заявляет", "объявил": "заявляет",
    "судится": "таскает по судам", "подав в суд": "таскает по судам",
    "инвестирует": "вливает", "привлекла": "затащила", "привлек": "затащил",
    "выпустил": "выкатил", "выпустила": "выкатила",
}


def _verb_swap(text):
    """Переписывает глаголы из карты в живой русский (все найденные ключи)."""
    t = text
    changed = False
    for k in sorted(_VERB_MAP, key=len, reverse=True):
        if k in t.lower():
            t = re.sub(re.escape(k), _VERB_MAP[k], t, flags=re.IGNORECASE)
            changed = True
    # фишка: эмитенты стейблов «выпускают» = «печатать», как на самом деле
    if changed and "usdt" in t.lower() or "stablecoin" in t.lower():
        t = re.sub(r"\bвыкатил(а)?\b", "напечатал", t, flags=re.IGNORECASE)
    return t, changed


def _tidy(s):
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return s
    if s[0].islower():
        s = s[0].upper() + s[1:]
    if not s.endswith((".", "!", "?", "…")):
        s += "."
    return s


def _judge(cand, title, sub, amt, pct, used, rewrite=False):
    """Судья-оценщик: перечитывает кандидатов как редактор.
    Факты решают, эхо и пустышки штрафуются."""
    score = 0.0
    low = cand.lower()
    if sub and sub.lower() in low:
        score += 3
    if (amt and amt.lower() in low) or (pct and pct.lower() in low):
        score += 3
    # фактическое содержание: сколько слов заголовка (не субъект) дошло до кандидата
    toks = [w for w in re.findall(r"\w+", (title or "").lower())
            if len(w) >= 4 and w not in _STOP_WORDS
            and (not sub or w not in sub.lower())]
    overlap = sum(1 for w in set(toks) if w[:4] in low)
    score += 1.5 * min(overlap, 3)
    words = len(cand.split())
    if 6 <= words <= 16:
        score += 2
    elif words <= 20:
        score += 1
    else:
        score -= 2
    # v16.4: фактическая полнота — строка должна сама объяснять, о чём речь
    facts = 0
    if sub and sub.lower() in low:
        facts += 1
    if amt and amt.lower() in low:
        facts += 1
    if pct and pct.lower() in low:
        facts += 1
    if facts >= 2:
        score += 4  # субъект + цифра: понятно без оглядки на карточку
    elif facts == 1:
        score += 1
    run = _copy_run(cand, title)
    if run >= 7:
        score -= 2 if facts >= 1 else 6  # перепёв — брак, но факт важнее формы
    elif run == 6:
        score -= 1 if facts >= 1 else 3
    else:
        score += 1  # факты на месте, форма своя
    if rewrite and run <= 6:
        score += 2  # честное переписывание ценнее заготовки
    if any(u.strip().lower() == low for u in used):
        score -= 8  # повтор самого себя — брак
    return score


def _best_comment(title, cat, sub, amt, pct, used, tb):
    """Генерирует варианты комментария и судит каждый.
    Побеждает тот, что не эхо, несёт факты и звучит в голос."""
    core = _clean_headline(title)
    # v16.4b: если в заголовке компания, субъект — название целиком,
    # а не голый тикер («SOL Strategies», не «SOL»)
    if core and _COMPANY_RE.search(core):
        m2 = re.search(r"(?i)\b([A-Za-z][\w&.-]{1,15})\s+"
                       r"(?:strategies|strategy|holdings|group|corp\.|inc\.|ltd\.|capital|labs|ventures)\b",
                       core)
        if m2:
            sub = m2.group(0).rstrip(".,")
    cands = []

    swapped, changed = _verb_swap(core)
    # v16.4: фактическое ядро — всегда в конкурсе, даже без замен глаголов.
    # Понятность решает: строка обязана нести факт, рифма — приправа.
    if swapped and swapped.strip():
        cands.append((_tidy(swapped), True))
        no_inv = _COMPANY_RE.search(swapped)  # компания — не «наводчик»
        if sub and not no_inv and sub.lower() in swapped.lower():
            idx = swapped.lower().find(sub.lower())
            if idx != -1 and idx <= max(12, len(swapped) * 0.4):
                detail = swapped[idx + len(sub):].lstrip(" ,—-")
                detail = re.sub(r"^(?:и|а|но|что|который|которая|которое)\s+", "",
                                detail, flags=re.IGNORECASE)
                detail = detail.replace(" — ", ", ")
                # v16.4: у строки с цифрой наводки не придумываем — факт не врёт
                if len(detail) > 12 and not (_find_pct(detail) or _find_amount(detail)):
                    tail = random.choice([
                        f" — теперь с подачи {sub}",
                        f" (по наводке {sub})",
                        f" — тут {sub} рулит",
                    ])
                    cands.append((_tidy(f"{detail}{tail}"), True))
    # страховка: старая панч-машина
    cands.append((_punch(title, cat, tb), False))

    best, best_score, best_rw = None, -1e9, False
    for c, rw in cands:
        if not c:
            continue
        s = _judge(c, title, sub, amt, pct, used, rewrite=rw)
        if s > best_score:
            best, best_score, best_rw = c, s, rw
    if best and best_rw:
        best = _maybe_tail(best, cat)
    return best, best_score

def _find_pct(t):
    """Процент из заголовка в чистом виде."""
    m = _PCT_RE.search(t or "")
    return m.group(0).replace(" ", "") if m else None

_UNIT_WORDS = {"тыс", "млн", "млрд", "usd", "usdt", "btc", "eth", "sol",
               "xrp", "doge", "trx", "ton", "hype", "ada", "uni", "sui"}


def _copy_run(cand, title):
    """Сколько слов подряд кандидат скопировал из заголовка.
    Цифры и единицы (факты) не считаем — их можно повторять.
    5 и меньше слов — форма своя (хорошо), 6-7+ — перепёв (брак)."""
    def words(s):
        w = re.findall(r"\w+", s.lower())
        return [x for x in w
                if not any(ch.isdigit() for ch in x) and x not in _UNIT_WORDS]
    cw, tw = words(cand), words(title)
    if not cw or not tw:
        return 0
    sm = SequenceMatcher(None, tw, cw, autojunk=False)
    return sm.find_longest_match(0, len(tw), 0, len(cw)).size


def _guess_subj(title):
    """Подсказка субъекта, когда имени нет в словаре: первое латинское слово."""
    for m in re.finditer(r"\b[A-Z][A-Za-z0-9]{2,}\b", title or ""):
        w = m.group(0)
        if w.lower() in {"the", "btc", "etf", "mi", "x"}:
            continue
        return w
    return None

# Шапки «разбора» — конструктор: ядро рубрики × хвост-панч. Каждый выпуск — свежая комбинация
_HEADER_CORES = [
    ("🚽", "Бомжатское чтиво"),
    ("🧻", "Новости для сортира"),
    ("☕", "Каша с рынка"),
    ("💬", "Разбор бомжа"),
    ("🗞", "Слово бомжа"),
    ("🚬", "Дым под забором"),
    ("📰", "Газета у подъезда"),
    ("🗑", "Свалка слухов"),
]
_HEADER_TAILS = [
    "— по краю, но красиво:",
    "— у кого есть квартира:",
    "— свежачок с рынка:",
    "— с пылу с жару:",
    "— подписано печатью бомжа:",
    "— без глянца и пыли:",
    "— всё как в жизни:",
    "— проверено на вшивость:",
]


def _post_header(st):
    """Уникальная стильная шапка: ядро × хвост; не как в прошлый раз и не из последних 20."""
    last = st.get("_last_post_header")
    seen = list(st.get("_post_headers_seen") or [])
    h = last or ""
    for _ in range(60):
        emoji, core = random.choice(_HEADER_CORES)
        tail = random.choice(_HEADER_TAILS)
        h = f"{emoji} {core} {tail}" if tail else f"{emoji} {core}:"
        if h != last and h not in seen:
            break
    st["_last_post_header"] = h
    seen.append(h)
    st["_post_headers_seen"] = seen[-20:]
    return h


def _maybe_tail(c, cat):
    """Кандидату без короткого хвоста иногда доклеиваем сленговый панч."""
    sents = re.split(r"(?<=[.!?…])\s+", c)
    last = sents[-1] if sents else ""
    if len(last.split()) <= 3:  # хвост уже есть
        return c
    if random.random() < 0.5:
        tails = _PUNCH_TAILS.get(cat) or _PUNCH_TAILS["misc"]
        return c + " " + random.choice(tails)
    return c
