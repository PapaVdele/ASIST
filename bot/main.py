
import base64
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

from . import config, market, news, alerts, transfers, signals, charts, binance, unlocks, magnets, whales, momentum, ratio, forecast, tg, watch, stablewatch, quiz
from .state import load_state, save_state, _REPO, backup_state

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))

# Расписание по московскому времени (cron в bot.yml задан в UTC: 4-14 UTC = 7-17 МСК).
# ВАЖНО: задачи выбираются по МСК-часу, а не по UTC — в v4 был сдвиг на 3 часа,
# из-за которого daily уходил в 10:00 МСК, а final вообще никогда не запускался.
TASK_BY_HOUR = {
    7: "daily",
    8: "news",
    9: "alerts",
    10: "transfers",
    11: "news",
    12: "signals",
    13: "analysis",
    14: "news",
    15: "alerts",
    16: "transfers",
    17: "final",
}

AVAILABLE = ["daily", "news", "alerts", "transfers", "analysis", "final", "signals", "funding", "unlocks", "night", "ratio", "forecast"]


# --- v16.5: Журнал отчётов (Dream Team архив) -------------------------------
# Каждый успешный пост оставляет одну строку в st["report_log"] (state.py
# сливает параллельные версии — строки не теряются). Вечером в 17:00 бот
# дописывает накопленное за день в bot/reports/<месяц>.md в репо: отчёты
# больше не исчезают из ленты группы.
ARCHIVE_LOG_TAGS = ("daily", "news", "alerts", "transfers", "analysis", "final", "signals")


def _clean_line(s):
    import re as _re
    s = _re.sub(r"<[^>]+>", " ", s or "")
    s = _re.sub(r"\s+", " ", s).strip()
    return s[:160]


def _log_report_line(st, task, text):
    if not text:
        return
    now_msk = datetime.now(MSK)
    first = next((l for l in (_clean_line(x) for x in text.splitlines()) if l), None)
    if not first:
        return
    summary = f"{now_msk.strftime('%H:%M')} {task}: {first}"
    st.setdefault("report_log", []).append({
        "ts": now_msk.strftime("%Y-%m-%d %H:%M"), "task": task, "line": summary})
    st["report_log"] = st["report_log"][-200:]


def _flush_report_log(st):
    """Дописывает report_log в bot/reports/YYYY-MM.md. Сбои сети не фатальны:
    строки остаются в state и уйдут завтра."""
    pending = st.get("report_log") or []
    if not pending:
        return
    import requests as _rq
    now_msk = datetime.now(MSK)
    month_file = "bot/reports/" + now_msk.strftime("%Y-%m") + ".md"
    api = "https://api.github.com/repos/%s/contents/%s" % (_REPO, month_file)
    headers = {"Authorization": "Bearer " + os.environ.get("GITHUB_TOKEN", ""),
               "Accept": "application/vnd.github+json"}
    try:
        r = _rq.get(api, headers=headers, params={"ref": "main"}, timeout=30)
        if r.status_code == 200:
            cur = base64.b64decode(r.json()["content"]).decode("utf-8", "ignore")
            sha = r.json()["sha"]
        elif r.status_code == 404:
            cur = "# Журнал отчётов КриптоАСИСТ\n\n"
            sha = None
        else:
            log.error("Журнал отчётов: чтение %s -> %s", month_file, r.status_code)
            return
    except Exception as e:
        log.error("Журнал отчётов: чтение не удалось: %s", e)
        return
    chunk = "\n## " + now_msk.strftime("%d.%m.%Y") + "\n" + "\n".join(
        "- " + p.get("line", "") for p in pending) + "\n"
    content = cur + chunk
    try:
        body = {"message": "журнал отчётов за " + now_msk.strftime("%Y-%m"),
                "branch": "main",
                "content": base64.b64encode(content.encode()).decode()}
        if sha:
            body["sha"] = sha
        rr = _rq.put(api, headers=headers, data=json.dumps(body), timeout=30)
        if rr.status_code in (200, 201):
            st["report_log"] = []
            log.info("Журнал отчётов: %s обновлён (%d строк)", month_file, len(pending))
        else:
            log.error("Журнал отчётов: запись %s -> %s", month_file, rr.status_code)
    except Exception as e:
        log.error("Журнал отчётов: запись не удалась: %s", e)


def run_task(task, st):
    if task == "daily":
        today = datetime.now(MSK).date().isoformat()
        if st.get("daily_sent") == today:
            log.info("Утренний отчёт уже был (%s) — пропуск", today)
            return None
        catchup = st.pop("_daily_catchup", False)
        data = market.get_crypto_data()
        text = market.daily_report(data)
        if catchup:
            text = "☀️ Догнали утренний отчёт после пропуска крона:\n\n" + text
        try:
            wfl = whales.flow_line(st)
        except Exception as e:
            wfl = None
            log.error("whale flow: %s: %s", e.__class__.__name__, e)
        if wfl:
            text += "\n\n" + wfl
        fg = signals.fear_greed_line(st)
        if fg:
            text += fg
        fu = binance.funding_extremes()
        if fu:
            text += "\n\n" + fu
        ul = unlocks.upcoming_line(10)
        if ul:
            text += "\n\n" + ul
        mo = momentum.macd_block()
        if mo:
            text += "\n\n" + mo
        # v16.1: MACD-карточка — фото без подписи, при сбое молча без фото
        try:
            card_png = momentum.macd_card_png()
        except Exception as e:
            card_png = None
            log.error("macd card: %s: %s", e.__class__.__name__, e)
        if card_png:
            tg.send_photo(config.GROUP_CHAT_ID, card_png)
        gl = momentum.gold_line(st, data)
        if gl:
            text += "\n\n" + gl
        mg = magnets.check_magnets(st, data)
        if mg:
            text += "\n\n" + mg
        # v17: автомагниты из реальных ликвидаций OKX за 24ч (обновление раз в сутки)
        try:
            am = magnets.auto_magnets(st)
        except Exception as e:
            am = None
            log.error("auto magnets: %s: %s", e.__class__.__name__, e)
        if am:
            text += "\n\n" + am
        # v16: прогноз дня — голосование сигналов, утром публикуем, вечером аудит
        try:
            fc_block = forecast.morning(st, data)
        except Exception as e:
            fc_block = None
            log.error("forecast daily: %s: %s", e.__class__.__name__, e)
        # v16.1: карточка прогноза — фото без подписи, при сбое молча без фото
        try:
            fc_png = forecast.forecast_card_png(st)
        except Exception as e:
            fc_png = None
            log.error("forecast card: %s: %s", e.__class__.__name__, e)
        if fc_png:
            tg.send_photo(config.GROUP_CHAT_ID, fc_png)
        if fc_block:
            text += "\n\n" + fc_block
        extra = signals.track_signals(st, data)
        sstat = signals.stats_block(st)
        if sstat:
            extra = sstat + ("\n\n" + extra if extra else "")
        return (text + "\n\n" + extra) if extra else text

    if task == "news":
        text, png = news.build_news(st, mark_sent=True)
        if png:
            try:
                tg.send_photo(config.GROUP_CHAT_ID, png)  # шапка уже в тексте поста — без дубля
            except Exception as e:
                log.error("Ошибка отправки карточки новости: %s", e)
        return text

    if task == "alerts":
        data = market.get_crypto_data()
        parts = []
        scan_msg, chart_targets = signals.scan_candidates(st, data)
        gold = momentum.gold_alert(st, data)
        for block in (alerts.anomaly_alerts(st, data), magnets.check_magnets(st, data),
                      whales.whale_changes(st), signals.track_signals(st, data), scan_msg):
            if block:
                parts.append(block)
        disc = whales.whale_discovery(st)
        if disc:
            parts.append(disc)
        # v19.14: спот-радар — все крупные BTC-переводы в цепочке, не только известные кошельки
        try:
            spot = transfers.spot_whale_scan(st, data.get("btc_price", 0), data.get("eth_price", 0))
            if spot:
                parts.append(spot)
        except Exception as e:
            log.error("spot whale scan: %s: %s", e.__class__.__name__, e)
        send_results(parts, chart_targets)
        if gold:
            gpng = None
            try:
                gpng = charts.build_gold_chart(st=st)
            except Exception as e:
                log.error("gold chart: %s: %s", e.__class__.__name__, e)
            if gpng:
                tg.send_photo(config.GROUP_CHAT_ID, gpng, caption=gold)
            else:
                parts.append(gold)
        return "\n\n".join(parts) if parts else None

    if task == "transfers":
        data = market.get_crypto_data()
        txs = transfers.get_large_transfers(st, data.get("eth_price", 0), data.get("btc_price", 0))
        # v19.14: спот-радар китов — дополнение к известным кошелькам
        spot = None
        try:
            spot = transfers.spot_whale_scan(st, data.get("btc_price", 0), data.get("eth_price", 0))
        except Exception as e:
            log.error("spot whale scan: %s: %s", e.__class__.__name__, e)
        if txs:
            body = "🐋 Крупные транзакции:\n\n" + "\n\n".join(txs[:10])
        else:
            body = transfers.wallet_balances_report(st, data.get("eth_price", 0), data.get("btc_price", 0))
        if spot:
            body = (body + "\n\n" + spot) if body else spot
        # v19.14.14: печатный станок — эмиссия USDT/USDC, только при заметной печати/сжигании
        try:
            mint = stablewatch.mint_line()
        except Exception as e:
            mint = None
            log.error("stable mint: %s: %s", e.__class__.__name__, e)
        if mint:
            body = (body + "\n\n" + mint) if body else mint
        return body

    if task == "analysis":
        data = market.get_crypto_data()
        parts = []
        for block in (alerts.past_analysis(st, data), signals.track_signals(st, data)):
            if block:
                parts.append(block)
        # v15: куда толпа — лонг/шорт по срезам бирж, график без подписи, факты в тексте
        try:
            rtext, rpng = ratio.ratio_task()
            if rpng:
                tg.send_photo(config.GROUP_CHAT_ID, rpng)
            if rtext:
                parts.append(rtext)
        except Exception as e:
            log.error("ratio block: %s: %s", e.__class__.__name__, e)
        return "\n\n".join(parts) if parts else None

    if task == "signals":
        msg, chart_targets = signals.signals_task(st, market.get_crypto_data())
        parts = [msg] if msg else []
        send_results(parts, chart_targets)
        return "\n\n".join(parts) if parts else None

    if task == "funding":
        return binance.funding_extremes()

    if task == "unlocks":
        return unlocks.report()

    if task == "forecast":
        try:
            data_f = market.get_crypto_data()
            made = forecast.morning(st, data_f)
            reply = forecast.forecast_command(st, data_f)
            try:
                fpng = forecast.forecast_card_png(st)
            except Exception as e:
                fpng = None
                log.error("forecast card: %s: %s", e.__class__.__name__, e)
            if fpng:
                tg.send_photo(config.GROUP_CHAT_ID, fpng)
            if made and reply:
                return made + "\n\n" + reply
            return made or reply
        except Exception as e:
            log.error("forecast task: %s: %s", e.__class__.__name__, e)
            return None

    if task == "ratio":
        try:
            reply, png = ratio.ratio_task()
            if png:
                tg.send_photo(config.GROUP_CHAT_ID, png)
            return reply
        except Exception as e:
            log.error("ratio task: %s: %s", e.__class__.__name__, e)
            return None

    if task == "night":
        # Ночное дежурство: постов нет, но handle_commands в main() сработает и ответит на команды.
        # v19.7: если финал за день так и не ушёл (сбои отправки) — досылаем его первым ночным запуском.
        # v19.9: досыл ТОЛЬКО с 18:00 МСК. Днём финал за «сегодня» ещё не должен был выйти,
        # и без этой проверки ночной досыл публиковал финал прямо утром.
        try:
            now_msk = datetime.now(MSK)
            if now_msk.hour >= 18 and st.get("final_sent") != now_msk.date().isoformat():
                st["_retry_final"] = True
                return run_task("final", st)
        except Exception as e:
            log.error("night final retry: %s: %s", e.__class__.__name__, e)
        # v19.2: суббота 21:00 МСК — тихий снимок state.json в ветку state-backup.
        try:
            backup_state(st)
        except Exception:
            pass
        return None

    if task == "final":
        today = datetime.now(MSK).date().isoformat()
        if st.get("final_sent") == today:
            log.info("Финальный отчёт уже был (%s) — пропуск", today)
            return None
        data = market.get_crypto_data()
        text = market.final_report(data)
        # v19.9: новогодний куплет — только 31 декабря
        if today.endswith("-12-31"):
            text = "🎆 Год закрыли красиво — статистика справедливо.\nС наступающим, бомжи! 🎇\n\n" + text
        try:
            wfl = whales.flow_line(st)
        except Exception as e:
            wfl = None
            log.error("whale flow: %s: %s", e.__class__.__name__, e)
        if wfl:
            text += "\n\n" + wfl
        fg = signals.fear_greed_line(st)
        if fg:
            text += fg
        fu = binance.funding_extremes()
        if fu:
            text += "\n\n" + fu
        ul = unlocks.upcoming_line(10)
        if ul:
            text += "\n\n" + ul
        mo = momentum.macd_block()
        if mo:
            text += "\n\n" + mo
        gl = momentum.gold_line(st, data)
        if gl:
            text += "\n\n" + gl
        mg = magnets.check_magnets(st, data)
        if mg:
            text += "\n\n" + mg
        fi_ = forecast.intraday(st, data)
        if fi_:
            text += "\n\n" + fi_
        try:
            sk_ = forecast.streak_line(st)
        except Exception as e:
            sk_ = None
            log.error("streak line: %s: %s", e.__class__.__name__, e)
        if sk_:
            text += "\n\n" + sk_
        if datetime.now(MSK).weekday() == 4:
            # v19.14.16: пятница — зовём на викторину
            text += "\n\n🎲 Пятничная викторина: /викторина — вопрос из фактов дня, счёт копится."
        try:
            wd_ = forecast.weekly_digest(st)
        except Exception as e:
            wd_ = None
            log.error("weekly digest: %s: %s", e.__class__.__name__, e)
        if wd_:
            text += "\n\n" + wd_
        try:
            md_ = forecast.monthly_digest(st)
        except Exception as e:
            md_ = None
            log.error("monthly digest: %s: %s", e.__class__.__name__, e)
        if md_ and st.get("digest_month_posted") != today:
            text += "\n\n" + md_
            st["_digest_month_now"] = True
        try:
            yd_ = forecast.yearly_digest(st)
        except Exception as e:
            yd_ = None
            log.error("yearly digest: %s: %s", e.__class__.__name__, e)
        if yd_ and st.get("digest_year_posted") != today:
            text += "\n\n" + yd_
            st["_digest_year_now"] = True
        extra = signals.track_signals(st, data)
        if datetime.now(MSK).weekday() == 6:
            # v19.14.16: карта недели — китовый поток по дням, фото без подписи
            try:
                wmap = charts.build_flow_week_chart(st.get("whale_flow_history") or [])
            except Exception as e:
                wmap = None
                log.error("flow week chart: %s: %s", e.__class__.__name__, e)
            if wmap:
                tg.send_photo(config.GROUP_CHAT_ID, wmap)
        # v16.2: карточка сигнальной сводки — фото без подписи, при сбое молча
        try:
            sp = signals.signals_card_png(st)
        except Exception as e:
            sp = None
            log.error("signals card: %s: %s", e.__class__.__name__, e)
        if sp:
            tg.send_photo(config.GROUP_CHAT_ID, sp)
        return (text + "\n\n" + extra) if extra else text

    return None


def transfers_report_for_command(st):
    data = market.get_crypto_data()
    eth, btc = data.get("eth_price", 0), data.get("btc_price", 0)
    periods = [
        ("за последние 24 часа", timedelta(hours=24)),
        ("за последнюю неделю", timedelta(days=7)),
        ("за последний месяц", timedelta(days=30)),
        ("за последние полгода", timedelta(days=182)),
        ("за последний год", timedelta(days=365)),
    ]
    now_utc = datetime.now(timezone.utc)
    for period_name, delta in periods:
        txs = transfers.get_large_transfers(st, eth, btc, start_time=now_utc - delta)
        if txs:
            return f"🐋 Крупные транзакции {period_name}:\n\n" + "\n\n".join(txs[:10])
    return transfers.wallet_balances_report(st, eth, btc)


def links_report(st):
    published = st.get("last_published_news") or []
    if not published:
        return "Последних новостей пока нет — попробуй /новости."
    msg = "Ссылки на последние новости:\n\n"
    for i, item in enumerate(published, 1):
        msg += f"{i}. {item[0]}\n{item[1]}\n\n"
    return msg


def alive_report(st):
    last_run = st.get("last_run")
    tail = ""
    if last_run:
        try:
            from datetime import datetime, timedelta, timezone
            dt = datetime.fromisoformat(str(last_run))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone(timedelta(hours=3)))
            tail = f" Последний запуск: {dt.strftime('%d.%m %H:%M')} МСК."
        except ValueError:
            tail = f" Последний запуск: {last_run} МСК."
    return "✅ КриптоАСИСТ на связи." + tail + " Расписание держу, команды отвечаю."


def handle_commands(st):
    data = market.get_crypto_data
    table = {
        "/курс": lambda: market.daily_report(data()),
        "/топ": lambda: market.top_cap(data(), 10),
        "/рост": lambda: market.top_growth(data(), 10),
        "/падение": lambda: market.top_drop(data(), 10),
        "/алерт": lambda: alerts.anomaly_alerts(st, data()) or "😴 Сейчас нет значимых аномалий — рынок спокойный.",
        "/новости": lambda: news.get_news(st, mark_sent=False) or "⚠️ Нет новых новостей — попробуй позже",
        "/ссылка": lambda: links_report(st),
        "/трансфер": lambda: transfers_report_for_command(st),
        "/tx": lambda: transfers_report_for_command(st),
        "/сигналы": lambda: signals.signals_report(st, data()),
        "/фьючерсы": lambda: binance.funding_extremes() or "Фьючерсы сейчас недоступны — попробуй позже.",
        "/разблок": lambda: unlocks.report(),
        "/unlocks": lambda: unlocks.report(),
        "/киты": lambda: whales.whales_report(st),
        "/whales": lambda: whales.whales_report(st),
        "/магниты": lambda: magnets.magnets_report(st, ),
        "/свипы": lambda: binance.sweep_report(),
        "/sweeps": lambda: binance.sweep_report(),
        "/радар": lambda: transfers.spot_radar_command(st, data()),
        "/станок": lambda: stablewatch.stable_command(st),
        "/живой": lambda: alive_report(st),
        "/помощь": lambda: config.HELP_MAIN,
        "/help": lambda: config.HELP_MAIN,
        "/команды": lambda: config.HELP_TEXT_FULL,
        "/commands": lambda: config.HELP_TEXT_FULL,
    }
    offset = st.get("tg_offset") or 0
    updates = tg.get_updates(offset)
    if not updates:
        return
    for upd in updates:
        st["tg_offset"] = max(offset, upd.get("update_id", 0) + 1)
        offset = st["tg_offset"]
        msg = upd.get("message")
        if not msg or not msg.get("text"):
            continue
        full_text = (msg["text"] or "").strip()
        text = full_text.split()[0]
        if "@" in text:
            text = text.split("@")[0]
        if text.lower() in ("/закрыть", "/close"):
            handler = (lambda t=full_text: signals.close_signal_command(st, t))
        elif text.lower() == "/новости":
            # Новости v7: карточка + HTML-цитаты, как в плановом посте.
            chat_id = msg["chat"]["id"]
            try:
                reply, png = news.build_news(st, mark_sent=False)
                if png:
                    tg.send_photo(chat_id, png)  # шапка уже в тексте поста — без дубля
                if reply:
                    tg.send_message(chat_id, reply, parse_mode="HTML")
                else:
                    tg.send_message(chat_id, "⚠️ Нет новых новостей — попробуй позже")
            except Exception as e:
                log.error("Ошибка обработки команды %s: %s", text, e)
                tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")
            continue
        elif text.lower() == "/следить":
            # v19.14.14: цели группы — команда с аргументами
            handler = (lambda t=full_text: watch.watch_command(st, t))
        elif text.lower() in ("/кит", "/whale"):
            # v19.14.16: поток китов по монете — команда с аргументом
            handler = (lambda t=full_text: whales.whale_coin_command(st, t))
        elif text.lower() == "/викторина":
            # v19.14.16: пятничная викторина — вопрос из живых фактов дня
            handler = (lambda: quiz.quiz_command(st, data()))
        elif text.lower() in ("/ответ", "/answer"):
            # v19.14.16: ответ на викторину — /ответ 1|2|3
            uname = ((msg.get("from") or {}).get("first_name") or "").strip()
            handler = (lambda t=full_text, n=uname: quiz.quiz_answer_command(st, t, n))
        elif text.lower() in ("/киты", "/whales"):
            # Кит-радар: отчёт с балансами + график PnL позиций
            chat_id = msg["chat"]["id"]
            try:
                reply, png = whales.whales_full(st)
                if png:
                    tg.send_photo(chat_id, png)  # график без подписи — все факты в тексте
                if reply:
                    tg.send_message(chat_id, reply)
            except Exception as e:
                log.error("Ошибка обработки команды %s: %s", text, e)
                tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")
            continue
        elif text.lower() in ("/forecast", "/прогноз"):
            # v16: прогноз дня + статистика точности бота
            chat_id = msg["chat"]["id"]
            try:
                reply = forecast.forecast_command(st, market.get_crypto_data())
                if reply:
                    tg.send_message(chat_id, reply)
                else:
                    tg.send_message(chat_id, "😴 Прогноз пока молчит — попробуй позже")
                try:
                    fpng = forecast.forecast_card_png(st)
                except Exception as e:
                    fpng = None
                    log.error("forecast card: %s: %s", e.__class__.__name__, e)
                if fpng:
                    tg.send_photo(chat_id, fpng)
            except Exception as e:
                log.error("Ошибка обработки команды %s: %s", text, e)
                tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")
            continue
        elif text.lower() in ("/статистика", "/stats"):
            chat_id = msg["chat"]["id"]
            try:
                reply = forecast.stats_report(st)
                if reply:
                    tg.send_message(chat_id, reply)
            except Exception as e:
                log.error("Ошибка обработки команды %s: %s", text, e)
                tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")
            continue
        elif text.lower() in ("/ratio", "/лонги"):
            # v15: куда толпа — усреднённый лонг/шорт по срезам бирж
            chat_id = msg["chat"]["id"]
            try:
                reply, png = ratio.ratio_task()
                if png:
                    tg.send_photo(chat_id, png)
                if reply:
                    tg.send_message(chat_id, reply)
                else:
                    tg.send_message(chat_id, "😴 Срезы бирж молчат — попробуй позже")
            except Exception as e:
                log.error("Ошибка обработки команды %s: %s", text, e)
                tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")
            continue
        else:
            handler = table.get(text.lower())
        if not handler:
            continue
        chat_id = msg["chat"]["id"]
        try:
            reply = handler()
            if reply:
                tg.send_message(chat_id, reply)
        except Exception as e:
            log.error("Ошибка обработки команды %s: %s", text, e)
            tg.send_message(chat_id, f"⚠️ Ошибка при выполнении {text} ({e.__class__.__name__}) — попробуй позже.")


def send_results(parts, chart_targets):
    """Отправляет график нового сигнала с подписью; при успехе текст уходит с фото, а не отдельным постом."""
    if not chart_targets:
        return
    tgt = chart_targets[0]
    try:
        png = charts.build_signal_chart(tgt["id"], tgt["name"], tgt["entry_price"])
    except Exception as e:
        log.error("Ошибка построения графика: %s", e)
        return
    if not png:
        return
    ok = tg.send_photo(config.GROUP_CHAT_ID, png, caption=(parts[-1] if parts else None))
    if ok and parts:
        parts.pop()
        log.info("Сигнал %s отправлен графиком", tgt.get("name"))


def _pick_task(st, now_msk):
    """Выбор задачи для auto: план часа + догоняющий daily (auto_done проверяется до вызова)."""
    hour = now_msk.hour
    # Вне плана (18:00–06:59) — ночное дежурство: чтение чата и команды,
    # без постов. Падение в fallback "news" вызывало новостной спам ночью.
    task = TASK_BY_HOUR.get(hour, "night")
    # Догоняющий daily: если утренний отчёт не ушёл к 8:00 МСК (крон пропустил),
    # первый запуск окна 8:00–14:00 шлёт daily вместо планового часа.
    if task != "daily" and 8 <= hour <= 14 and st.get("daily_sent") != now_msk.date().isoformat():
        st["_daily_catchup"] = True
        task = "daily"
    return task

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("Использование: python -m bot.main <auto|night|daily|news|alerts|transfers|analysis|final|signals|funding|unlocks|ratio|forecast>")
        sys.exit(2)
    task = args[0].strip().lower()
    if not config.BOT_TOKEN:
        log.error("BOT_TOKEN не задан. Укажите его в GitHub Secrets или в переменных окружения.")
        sys.exit(1)

    st = load_state()
    st.pop("chat_log", None)  # журнал группы в публичный репо не пишем

    if task == "auto":
        now_msk = datetime.now(MSK)
        hour = now_msk.hour
        key = f"{now_msk.date().isoformat()}-{hour}"
        if st.get("auto_done") == key:
            log.info("Час %s уже отработан — режим дежурства: только команды, без постов", key)
            task = "night"
        else:
            # Ключ НЕ ставим заранее: если задача упадёт с ошибкой, следующий
            # получасовой запуск того же часа повторит её, а не потеряет отчёт.
            task = _pick_task(st, now_msk)

    if task not in AVAILABLE:
        print(f"Неизвестная задача: {task}. Доступно: {', '.join(AVAILABLE)}")
        sys.exit(2)

    log.info("КриптоАСИСТ: запуск задачи %s", task)
    was_retry = False
    try:
        text = run_task(task, st)
        was_retry = bool(st.pop("_retry_final", None))
        if text:
            ok = tg.send_message(config.GROUP_CHAT_ID, text,
                                 parse_mode="HTML" if task == "news" else None)
            if ok:
                log.info("Задача %s: сообщение отправлено", task)
                done = True
                # v19.7: отметки «уже отправлено» — только после успешной отправки,
                # иначе сбой Telegram съедал финал/утренник до следующего дня.
                # v19.9: досланный ночью финал тоже помечается — иначе ночная задача
                # повторяла его каждые полчаса.
                dm_ = st.pop("_digest_month_now", None)
                dy_ = st.pop("_digest_year_now", None)
                if task == "daily":
                    st["daily_sent"] = datetime.now(MSK).date().isoformat()
                elif task == "final" or was_retry:
                    st["final_sent"] = datetime.now(MSK).date().isoformat()
                    if dm_:
                        st["digest_month_posted"] = datetime.now(MSK).date().isoformat()
                    if dy_:
                        st["digest_year_posted"] = datetime.now(MSK).date().isoformat()
            else:
                done = False
                log.error("Задача %s: отправка в Telegram не удалась — повторю в следующий запуск", task)
        else:
            log.info("Задача %s: нечего отправлять", task)
            done = True
        if done and (task in ("daily", "news", "alerts", "transfers", "analysis", "final") or was_retry):
            # Час отмечаем отработанным только после УСПЕШНОЙ отправки
            # (или честного «нечего отправлять»). Упавшая задача будет повторена
            # следующим полчасовым запуском того же часа — отчёт не теряется.
            now_msk = datetime.now(MSK)
            st["auto_done"] = f"{now_msk.date().isoformat()}-{now_msk.hour}"
            _log_report_line(st, "final" if was_retry else task, text)
            if task == "final" or was_retry:
                _flush_report_log(st)
    except SystemExit:
        raise
    except Exception as e:
        log.exception("Ошибка выполнения задачи %s: %s", task, e)
        st.pop("_retry_final", None)
        st.pop("_digest_month_now", None)
        st.pop("_digest_year_now", None)
        # Пользователь должен видеть, что бот жив и что сломалось, а не тишину.
        try:
            now_msk = datetime.now(MSK)
            ekey = f"{now_msk.date().isoformat()}-{now_msk.hour}"
            if st.get("last_error_key") != ekey:
                st["last_error_key"] = ekey
                tg.send_message(
                    config.GROUP_CHAT_ID,
                    f"⚠️ Прогон {task} не удался ({e.__class__.__name__}). "
                    "Повторю в следующий запуск — отчёт не потерян.",
                )
        except Exception:
            pass

    try:
        handle_commands(st)
    except Exception as e:
        log.error("Ошибка обработки команд: %s", e)

    try:
        # v19.14.14: цели группы — проверка на каждом прогоне, крик при пробое
        watch.check_watches(st)
    except Exception as e:
        log.error("watch check: %s: %s", e.__class__.__name__, e)

    st["last_run"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    save_state(st)
    log.info("Готово")


if __name__ == "__main__":
    main()
