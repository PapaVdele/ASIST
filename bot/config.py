
import os

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
GROUP_CHAT_ID = int(os.environ.get("GROUP_CHAT_ID") or "-1001922647461")
ETHERSCAN_API_KEY = os.environ.get("ETHERSCAN_API_KEY", "")

STATE_PATH = os.environ.get("STATE_PATH") or os.path.join(os.path.dirname(__file__), "state.json")

# RSS-источники новостей: (название, url). Источники с EN переводятся на русский.
sources = [
    ("ForkLog", "https://forklog.com/feed"),
    ("Bits.media", "https://bits.media/rss/"),
    ("RBC Crypto", "https://www.rbc.ru/crypto/rss"),
    ("Cointelegraph RU", "https://cointelegraph.com/ru/rss"),
    ("BeInCrypto RU", "https://beincrypto.com/ru/rss"),
    ("Crypto.ru", "https://crypto.ru/rss"),
    ("Cointelegraph EN", "https://cointelegraph.com/rss"),
    ("Coindesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("CryptoPotato", "https://cryptopotato.com/feed/"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("U.Today", "https://u.today/rss"),
    ("AmbCrypto", "https://ambcrypto.com/feed/"),
    ("Bitcoinist", "https://bitcoinist.com/feed/"),
]

# Ключевые слова стейблов и обёрток, исключаемые из топов роста/падения
STABLE_KEYWORDS = [
    "USDT", "USDC", "DAI", "BUSD", "TUSD", "USDP", "GUSD", "FDUSD", "PYUSD",
    "FRAX", "USDE", "USD", "BSC-USD", "BRIDGED", "WRAPPED", "STETH", "WBTC",
    "CBBTC", "WETH", "WSTETH", "CBETH",
]

# В старой версии адрес bc1ql49ydapnjafl5t2cp9zqpjwe6pdgmxy98859v2 числился
# и как Robinhood Cold Wallet, и как US Government Seized Wallet (дубль затирал
# первую запись). Здесь один адрес с меткой Robinhood.
KNOWN_ADDRESSES = {
    "34xp4vRoCGJym3xR7yCVPFHoCNxv4Twseo": {"name": "Binance Cold Wallet 1", "asset": "BTC"},
    "bc1qnpzv8j5q0m05s8axksa8z56mgr8h4crgpqz5mc": {"name": "Binance Cold Wallet 2", "asset": "BTC"},
    "bc1qthemhrvrfjprg8jgnph2pxvxl2phkznf3t77ph": {"name": "Binance Cold Wallet 3", "asset": "BTC"},
    "bc1qjvwl8s36vpd22m7sxjfg7pencmfatspst4tpe5": {"name": "Binance Cold Wallet 4", "asset": "BTC"},
    "bc1qhauqjz4wae4tr4f52pjze5fwsfvq44lm4ajr8y": {"name": "Binance Cold Wallet 5", "asset": "BTC"},
    "bc1qgdjqv0av3q56jvd82tkdjpy7gdp9ut8tlqmgrpmv24sq90ecnvqqjwvw97": {"name": "Bitfinex Cold Wallet", "asset": "BTC"},
    "bc1qd4ysezhmypwty5dnw7c8nqy5h5nxg0xqsvaefd0qn5kq32vwnwqqgv4rzr": {"name": "Bitfinex Cold 2", "asset": "BTC"},
    "bc1ql49ydapnjafl5t2cp9zqpjwe6pdgmxy98859v2": {"name": "Robinhood Cold Wallet", "asset": "BTC"},
    "bc1qjasf9z3h7w3jspkhtgatgpyvvzgpa2wwd2lr0eh5tx44reyn2k7sfc27a4": {"name": "Tether Cold Wallet", "asset": "BTC"},
    "bc1qazcm763858nkj2dj986etajv6wquslv8uxwczt": {"name": "FBI Cold Wallet (Bitfinex)", "asset": "BTC"},
    "1FeexV6bAHb8ybZjqQMjJrcCrHGW9sb6uF": {"name": "Mt Gox Hacker (спит)", "asset": "BTC"},
    "1AC4fMwgY8j9onSbXEWeH6Zan8QGMSdmtA": {"name": "Anonymous Whale 3", "asset": "BTC"},
    "bc1qghl4u8vggk33k2ms78cwqnkgy3d75293v8jkuw": {"name": "Upbit Cold Wallet", "asset": "BTC"},
    "0x220866b1a2219f40e72f5c628b65d54268ca3a9d": {"name": "Vitalik Buterin Wallet", "asset": "ETH"},
}

daily_report_titles = [
    "Ежедневный отчёт по рынку.",
    "Обзор текущих цен на основные монеты.",
    "Сводка изменений за 24 часа.",
    "Топ роста и падения на сегодня.",
    "Анализ рынка на утро.",
]

final_report_phrases = [
    "Итоги дня по рынку.",
    "Лидеры роста и падения за день.",
    "Закрытие торгов: основные показатели.",
    "Обзор дневных изменений.",
    "Финальная сводка рынка.",
]

alert_phrases = [
    "Обнаружен аномальный объём.",
    "Возможная аккумуляция в монете.",
    "Изменение объёма в проекте.",
    "Сигнал по капитализации и цене.",
    "Анализ текущего состояния монеты.",
]

humor_headers = [
    "Свежие новости рынка.",
    "Обзор крипто-событий.",
    "Актуальные обновления.",
    "Новости из источников.",
    "Дайджест крипто-новостей.",
]

tx_phrases = [
    "Перемещение средств на биржу.",
    "Вывод активов с кошелька.",
    "Движение капитала кита.",
    "Транзакция институционала.",
    "Крупный перевод.",
]

analysis_comments = [
    "Изменение цены от прошлого сигнала.",
    "Анализ истории монеты.",
    "Среднее изменение за период.",
    "Общий рост от первого сигнала.",
    "Сводка по сигналам.",
]

# ---------- Параметры системы сигналов ----------
# Монета считается "на дне", если она упала от ATH не меньше чем на |SIGNAL_BOTTOM_PCT|%
SIGNAL_BOTTOM_PCT = float(os.environ.get("SIGNAL_BOTTOM_PCT", "-85"))
# Минимальный объём торгов в процентах от капитализации, чтобы считать объём "аномальным"
SIGNAL_MIN_VOL_RATIO = float(os.environ.get("SIGNAL_MIN_VOL_RATIO", "0.03"))
# Минимальная капитализация кандидата (долл.)
SIGNAL_MIN_CAP = float(os.environ.get("SIGNAL_MIN_CAP", "5000000"))
# Сколько дней объёмы должны копиться, прежде чем выдать сигнал
SIGNAL_MIN_DAYS = int(os.environ.get("SIGNAL_MIN_DAYS", "2"))
# Объём "не затухает", если остался >= SIGNAL_VOL_KEEP от первого наблюдения
SIGNAL_VOL_KEEP = float(os.environ.get("SIGNAL_VOL_KEEP", "0.8"))
# Уровни профита (в % от цены сигнала) — на каждом новом уровне бот пишет обновление
SIGNAL_PROFIT_LEVELS = [10, 25, 50, 100]
# Уровни риска (в % от цены сигнала)
SIGNAL_RISK_LEVELS = [-10, -20]
# Разумное закрытие: не тащим живые идеи до бесконечности
SIGNAL_STOPLOSS_PCT = float(os.environ.get("SIGNAL_STOPLOSS_PCT", "-18"))
SIGNAL_TP_PEAK = float(os.environ.get("SIGNAL_TP_PEAK", "14"))
SIGNAL_TP_GIVEBACK = float(os.environ.get("SIGNAL_TP_GIVEBACK", "12"))
SIGNAL_MAX_OPEN = int(os.environ.get("SIGNAL_MAX_OPEN", "15"))
SIGNAL_COOLDOWN_DAYS = int(os.environ.get("SIGNAL_COOLDOWN_DAYS", "14"))
# Качество отбора: скоринг кандидатов и самонастройка порога
SIGNAL_MIN_SCORE = float(os.environ.get("SIGNAL_MIN_SCORE", "0.50"))
SIGNAL_SCORE_FLOOR = float(os.environ.get("SIGNAL_SCORE_FLOOR", "0.35"))
SIGNAL_SCORE_CEIL = float(os.environ.get("SIGNAL_SCORE_CEIL", "0.80"))
SIGNAL_MAX_NEW_PER_RUN = int(os.environ.get("SIGNAL_MAX_NEW_PER_RUN", "2"))
SIGNAL_OBSERVE_MAX = int(os.environ.get("SIGNAL_OBSERVE_MAX", "10"))
SIGNAL_REJ_RESOLVE_DAYS = int(os.environ.get("SIGNAL_REJ_RESOLVE_DAYS", "7"))
# Память по монете: мультипликатор качества на истории закрытий
SIGNAL_COIN_BOOST = float(os.environ.get("SIGNAL_COIN_BOOST", "1.15"))
SIGNAL_COIN_PENALTY = float(os.environ.get("SIGNAL_COIN_PENALTY", "0.5"))
SIGNAL_COIN_MIN_N = int(os.environ.get("SIGNAL_COIN_MIN_N", "2"))
SIGNAL_W_DEPTH = 0.25
SIGNAL_W_VOL = 0.25
SIGNAL_W_DAYS = 0.08
SIGNAL_W_DRIFT = 0.08
SIGNAL_W_VOLD = 0.08
SIGNAL_W_FNG = 0.08
SIGNAL_W_MAG = 0.10
SIGNAL_W_FUND = 0.08
# Таймстоп: если за N дней сигнал не дал первого подтверждения (+10%),
# закрываем автоматически (0 — выключено).
SIGNAL_TIMESTOP_DAYS = int(os.environ.get("SIGNAL_TIMESTOP_DAYS", "14"))
# Через сколько дней открытый сигнал автоматически уходит в архив
SIGNAL_MAX_AGE_DAYS = int(os.environ.get("SIGNAL_MAX_AGE_DAYS", "60"))

# v19.14.14: /следить — общие цели группы; /станок — эмиссия USDT/USDC
WATCH_MAX = int(os.environ.get("WATCH_MAX", "5"))
WATCH_TTL_DAYS = int(os.environ.get("WATCH_TTL_DAYS", "30"))
STABLE_MINT_ALERT = int(os.environ.get("STABLE_MINT_ALERT", "200000000"))

NEWS_EMOJIS = ["\U0001F4E2", "\U0001F525", "\U0001F680", "\U0001F4A5", "\U0001F4F0", "\u26A1", "\U0001F336", "\U0001F3AF"]

HELP_TEXT_FULL = (
    "\U0001F916 КриптоАСИСТ — крипто-помощник в «Криптобомжах»\n\n"
    "Команды (ответ приходит при ближайшем запуске бота, обычно до получаса):\n"
    "/курс — отчёт по рынку\n"
    "/топ — топ капитализации\n"
    "/рост — топ роста за 24ч\n"
    "/падение — топ падения за 24ч\n"
    "/алерт — аномалии с анализом\n"
    "/новости — свежие новости крипты\n"
    "/ссылка — ссылки на последние новости\n"
    "/трансфер (или /tx) — крупные перемещения кошельков\n"
    "/фьючерсы — funding rates и перекосы толпы на Binance\n"
    "/разблок — календарь разблокировок токенов\n"
    "/киты — позиции крупных трейдеров Hyperliquid\n"
    "/кит МОНЕТА — поток китов по монете за сегодня (без аргумента — по всем)\n"
    "/магниты — уровни ликвидаций и дистанция до них\n"
    "/свипы — снятия ликвидности по BTC/ETH/SOL/HYPE\n"
    "/радар — спот-радар китов прямо сейчас\n"
    "/следить МОНЕТА ЦЕНА — цель для всей группы: пробьёт — бот крикнет\n"
    "/станок — эмиссия USDT и USDC: печать и сжигание\n"
    "/forecast — прогноз дня и точность\n"
    "/ratio (или /лонги) — соотношение лонгов и шортов\n"
    "/статистика — счёт сигналов-предсказателей\n"
    "/сигналы — открытые сигналы и статистика закрытых\n"
    "/закрыть ТИКЕР — закрыть сигнал вручную\n"
    "/викторина — вопрос из фактов дня, счёт копится\n"
    "/ответ 1|2|3 — ответ на викторину\n"
    "/живой — проверить, что бот работает\n"
    "/помощь — основная справка\n"
    "/команды — полный список команд\n\n"
    "Посты по расписанию (по Москве): отчёт 7:00, новости 8/11/14, алерты 9/15, транзакции 10/16, анализ 13, финал 17:00. Ночью — дежурство: команды отвечают, постов нет. Сигналы отслеживаются на каждом запуске."
)

HELP_MAIN = (
    "\U0001F916 КриптоАСИСТ\n\n"
    "/курс — отчёт по рынку\n"
    "/алерт — аномалии с анализом\n"
    "/новости — свежие новости крипты\n"
    "/киты — позиции крупных трейдеров\n"
    "/магниты — уровни ликвидаций\n"
    "/forecast — прогноз дня и точность\n"
    "/сигналы — открытые сигналы\n"
    "/живой — проверить, что бот работает\n\n"
    "Полный список команд — /команды. Ответ приходит при ближайшем запуске бота, обычно до получаса."
)


# Кит-радар Hyperliquid: известные киты (адреса публично подтверждены).
# Формат: [("0x...", "подпись"), ...]
# Новые крупные киты находятся автоматически (whale_discovery по лидерборду Hyperliquid).
WHALES = [
    ("0x5078C2fBeA2b2aD61bc840Bc023E35Fce56BeDb6",
     "James Wynn — легенда: $4K в $87 млн, вернулся"),
    ("0x7ab8c59db7b959bb8c3481d5b9836dfbc939af21",
     "@qwatio «MELANIA» — 40x BTC-шортист, битва с толпой"),
    ("0x0ddf9bae2af4b874b96d287a5ad42eb47138a902",
     "pension-usdt.eth — «пенсионный кит», 94% winrate"),
]

# v19.13: автонайденные киты с капиталом выше порога берутся под слежение
# (радар + китовый поток). Остальные найденные — только в /киты.
WHALE_TRACK_MIN = int(os.environ.get("WHALE_TRACK_MIN", "10000000"))

# v19.14: спот-радар китов (цепочка BTC) — сканируем свежие блоки и ловим
# транзакции крупнее порога, даже если кошелёк нам неизвестен.
SPOT_TX_MIN_BTC = int(os.environ.get("SPOT_TX_MIN_BTC", "100"))
# v19.14.16: «спящий кит ожил» — известный адрес шевельнулся после N дней тишины
SPOT_SLEEP_WAKE_DAYS = int(os.environ.get("SPOT_SLEEP_WAKE_DAYS", "45"))
# v19.14.3: сколько биржевых движений показывать строками (остальное — агрегатом)
SPOT_TOP_ROWS = int(os.environ.get("SPOT_TOP_ROWS", "4"))
# v19.14.4: биржевой контур — автометки соседей известных адресов
SPOT_TAG_MIN_N = int(os.environ.get("SPOT_TAG_MIN_N", "2"))
SPOT_ADDR_TAGS_MAX = int(os.environ.get("SPOT_ADDR_TAGS_MAX", "2500"))
SPOT_SCAN_BLOCKS = int(os.environ.get("SPOT_SCAN_BLOCKS", "4"))
# v19.14.1: спот-радар ETH — blockscout без ключа, порог и глубина в страницах
SPOT_TX_MIN_ETH = int(os.environ.get("SPOT_TX_MIN_ETH", "100"))
SPOT_SCAN_ETH_PAGES = int(os.environ.get("SPOT_SCAN_ETH_PAGES", "8"))

# v16: крутилка весов прогноза дня. Имя сигнала -> вес (0 = выключить сигнал).
# Имена сигналов — как в посте прогноза ("MACD 1D/1H", "Fear&Greed", ...).
# Правь прямо здесь — при следующем запуске бот возьмёт новые веса.
# Голос каждого сигнала от -1 до +1 (минус = ждём вниз, плюс = ждём вверх),
# итоговая сумма голосов умножается на вес. Автобонус за winrate>55% = x1.2,
# за winrate<45% = x0.8 (после 20 накопленных голосов сигнала).
# Рекомендация: сначала не трогай, собери месяц статистики, потом крути.
FORECAST_WEIGHTS = {
    "MACD 1D BTC": 1.0, "MACD 1H BTC": 0.5,
    "MACD 1D ETH": 1.0, "MACD 1H ETH": 0.5,
    "MACD 1D SOL": 1.0, "MACD 1H SOL": 0.5,
    "MACD 1D HYPE": 1.0, "MACD 1H HYPE": 0.5,
    "Fear&Greed": 1.0,       # паника (<25) = топливо отскока
    "Толпа лонг/шорт": 1.0,  # толпа в лонгах при падении = топливо слива
    "Funding BTC/ETH/SOL": 0.75,  # перегрев лонгов = топливо вниз
    "Магнит BTC": 1.0,       # цена у магнита ликвидаций тянется к нему
    "Тренд 7д BTC": 1.0,     # недельный уклон
    "Taker-агрессия BTC": 0.5,   # агрессия покупателей/продавцов
    "Топы позиций BTC": 0.5,     # позиции топ-трейдеров Binance
    "Киты Hyperliquid": 0.5,     # суммарные позиции найденных китов
}

# Порог выраженности прогноза: если |сумма голосов| меньше — прогноз ФЛЭТ (наблюдаем).
# Больше порога — уверенность растёт с суммой. Правь на свой вкус.
FORECAST_THRESHOLD = 2.0

# Полоса флэта: если рынок ушёл меньше чем на ±0.5%, прогноз ФЛЭТ считается угаданным.
FORECAST_FLAT_BAND = 0.5

NEWS_MIN_SCORE = 2  # минимальный балл новости для публикации
