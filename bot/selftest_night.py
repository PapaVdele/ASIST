# -*- coding: utf-8 -*-
"""Регрессионный тест ночного досыла финала (инцидент 31.12.2026).

Инцидент: досыл финала в ветке night срабатывал днём (пингер дёргает бота
каждые 30 минут круглосуточно) и мог повторяться каждые полчаса, потому что
отметка final_sent ставилась только для задачи "final".

Запуск:  python -m bot.selftest_night   (из корня репозитория; сети не нужно)
Проверки:
  1. Днём (10:30 МСК, час отработан) ночная ветка НЕ отправляет финал.
  2. В 17:30 МСК (финал уже отработал час) досыл НЕ срабатывает — час ещё до 18:00.
  3. Вечером (19:30 МСК) досыл срабатывает: финал отправляется, final_sent
     ставится, отчёт логируется как final, временные флаги чистятся.
  4. Обычный финал 17:00 отправляется, final_sent ставится.
  5. Дайджесты (месяц/год) выходят один раз в день: при digest_*_posted == сегодня
     они не попадают в текст; без флага — попадают и помечаются после отправки.
"""
import copy
import os
import sys
import types
from datetime import datetime as _real_dt, timezone as _tz, timedelta as _td

os.environ.setdefault("BOT_TOKEN", "000:faketest")


class _Resp:
    status_code = 200
    text = ""
    content = b""

    def __init__(self, payload=None):
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


class _FakeRequests(types.ModuleType):
    def get(self, *a, **k):
        return _Resp()

    def post(self, *a, **k):
        return _Resp()

    def put(self, *a, **k):
        return _Resp()

    class Session:
        def __init__(self, *a, **k):
            pass

        def get(self, *a, **k):
            return _Resp()

        def post(self, *a, **k):
            return _Resp()

        def close(self):
            pass


sys.modules["requests"] = _FakeRequests("requests")

import bot.main as bm

bm.config.BOT_TOKEN = "000:faketest"

_TEST_NOW = {"hour": 19}


class FakeDT(_real_dt):
    @classmethod
    def now(cls, tz=None):
        base = _real_dt(2026, 12, 31, _TEST_NOW.get("hour", 19), 30, 0)
        base = base.replace(tzinfo=_tz(_td(hours=3)))
        return base if tz is None else base.astimezone(tz)


bm.datetime = FakeDT

sent_log = []
saved = []


def fake_send(chat_id, text, parse_mode=None):
    sent_log.append(text)
    return True


bm.tg.send_message = fake_send
bm.tg.send_photo = lambda *a, **k: None
bm.handle_commands = lambda st: None
bm.backup_state = lambda st: None
bm._flush_report_log = lambda st: None

_MD = {"text": None}
_YD = {"text": None}
_ST = {}


def fake_load():
    return copy.deepcopy(_ST)


def fake_save(st):
    saved.append(copy.deepcopy(st))


bm.load_state = fake_load
bm.save_state = fake_save


def patch_market():
    bm.market.get_crypto_data = lambda: {}
    bm.market.final_report = lambda data: "📊 Финальный отчёт за день — лидеры роста и дна: (тест)"
    bm.market.daily_report = lambda data: "daily test"


def patch_digests(month=None, year=None):
    _MD["text"] = month
    _YD["text"] = year
    bm.forecast.monthly_digest = lambda st: _MD["text"]
    bm.forecast.yearly_digest = lambda st: _YD["text"]


def patch_rest():
    bm.signals.fear_greed_line = lambda st: None
    bm.binance.funding_extremes = lambda: None
    bm.unlocks.upcoming_line = lambda n: None
    bm.momentum.macd_block = lambda: None
    bm.momentum.gold_line = lambda st, data: None
    bm.magnets.check_magnets = lambda st, data: None
    bm.forecast.intraday = lambda st, data: None
    bm.forecast.weekly_digest = lambda st: None
    bm.signals.track_signals = lambda st, data: ""
    bm.signals.signals_card_png = lambda st: None


def run(hour, st):
    _TEST_NOW["hour"] = hour
    global _ST
    _ST = st
    sent_log.clear()
    saved.clear()
    sys.argv = ["prog", "auto"]
    bm.main()
    return saved[-1] if saved else None


failures = []


def check(cond, label):
    print(("OK   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


patch_market()
patch_rest()

# 1. День, 10:30 МСК, час отработан — ночной досыл обязан молчать
patch_digests()
st = run(10, {"final_sent": "2026-12-30", "auto_done": "2026-12-31-10", "daily_sent": "2026-12-31"})
check(not sent_log, "1. днём 10:30 ничего не отправлено")
check(st["final_sent"] == "2026-12-30", "1. final_sent не тронут днём")
check("_retry_final" not in st, "1. флаг _retry_final не остался в state")

# 2. 17:30 МСК, час 17 отработан — досыл ещё нельзя (граница 18:00)
st = run(17, {"final_sent": "2026-12-30", "auto_done": "2026-12-31-17", "daily_sent": "2026-12-31"})
check(not sent_log, "2. в 17:30 досыл ещё не срабатывает")

# 3. Вечер, 19:30 МСК — досыл срабатывает и честно помечается
st = run(19, {"final_sent": "2026-12-30", "auto_done": "2026-12-31-18", "daily_sent": "2026-12-31"})
check(len(sent_log) == 1, "3. вечерний досыл отправил финал")
check("Финальный отчёт" in sent_log[0], "3. отправлено именно финальное содержимое")
check(st["final_sent"] == "2026-12-31", "3. final_sent помечен после отправки")
check("_retry_final" not in st, "3. флаг _retry_final вычищен")
check(any(l.get("task") == "final" for l in st.get("report_log") or []), "3. досланный финал залогирован как final")

# 4. Обычный финал 17:00 — отправка и отметка
st = run(17, {"final_sent": "2026-12-30", "daily_sent": "2026-12-31"})
check(len(sent_log) == 1, "4. финал 17:00 отправлен")
check(st["final_sent"] == "2026-12-31", "4. final_sent помечен")
check("Год закрыли красиво" in sent_log[0], "4. новогодний куплет в финале 31.12")

# 5а. Дайджесты без флага — входят в текст и помечаются после отправки
MD = "📅 ИТОГИ МЕСЯЦА (тест)"
YD = "🎆 ИТОГИ ГОДА (тест)"
patch_digests(MD, YD)
st = run(17, {"final_sent": "2026-12-30", "daily_sent": "2026-12-31"})
check(MD in sent_log[0] and YD in sent_log[0], "5а. дайджесты вошли в финал")
check(st.get("digest_month_posted") == "2026-12-31", "5а. digest_month_posted установлен")
check(st.get("digest_year_posted") == "2026-12-31", "5а. digest_year_posted установлен")

# 5б. Дайджесты с флагом «уже сегодня» — НЕ входят в текст
st = run(17, {"final_sent": "2026-12-30", "daily_sent": "2026-12-31",
              "digest_month_posted": "2026-12-31", "digest_year_posted": "2026-12-31"})
check(MD not in sent_log[0] and YD not in sent_log[0], "5б. дайджесты не дублируются в тот же день")

# 6. Сбой отправки — отметки НЕ ставятся, флаги не копятся
fails = []
def flaky_send(chat_id, text, parse_mode=None):
    fails.append(text)
    return False
bm.tg.send_message = flaky_send
patch_digests(MD, YD)
st = run(17, {"final_sent": "2026-12-30", "daily_sent": "2026-12-31"})
check(fails, "6. отправка выполнена (и не удалась)")
check(st["final_sent"] == "2026-12-30", "6. при сбое final_sent не ставится — финал будет повторен")
check(st.get("digest_month_posted") is None, "6. при сбое дайджесты не помечены")
check("_digest_month_now" in st, "6. флаг дайджеста дожил до следующего ретрая")
bm.tg.send_message = fake_send

print()
if failures:
    print("ПРОВАЛЕНО: %d проверок: %s" % (len(failures), "; ".join(failures)))
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ")
