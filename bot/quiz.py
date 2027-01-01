# -*- coding: utf-8 -*-
"""v19.14.16: пятничная викторина — вопрос из живых фактов дня.

/викторина — выдаёт вопрос (3 варианта), /ответ N — проверяет.
Вопросы генерим из того, что бот и так знает: ход BTC/SOL за 24 часа,
перевес китового потока, страх-жадность. Один заход на вопрос — честно.
"""
import random
from datetime import datetime, timezone


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _fmt_zone(v):
    """Ход за 24 часа -> зона: вырос / упал / бок."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v >= 0.3:
        return "вырос"
    if v <= -0.3:
        return "упал"
    return "в боку"


def _make_question(st, data):
    """Один случайный вопрос из живых фактов. None — фактов не хватает."""
    variants = []

    btc = _fmt_zone(data.get("btc_change"))
    if btc:
        variants.append((
            "Куда BTC шёл за последние 24 часа?",
            ["вырос", "упал", "в боку"],
            ["вырос", "упал", "в боку"].index(btc) + 1,
        ))
    sol = _fmt_zone(data.get("sol_change"))
    if sol:
        variants.append((
            "SOL за последние 24 часа — что делал?",
            ["вырос", "упал", "в боку"],
            ["вырос", "упал", "в боку"].index(sol) + 1,
        ))

    f = st.get("whale_flow") or {}
    if f.get("date") == _today() and (f.get("buy") or f.get("sell")):
        net = (f.get("buy", 0) or 0) - (f.get("sell", 0) or 0)
        if abs(net) >= 100000:
            variants.append((
                "Киты за сегодня: куда перевес?",
                ["покупают", "продают", "стоят ровно"],
                1 if net > 0 else (2 if net < 0 else 3),
            ))

    fng = st.get("fng_last") or {}
    try:
        val = int(fng.get("value"))
    except (TypeError, ValueError):
        val = None
    if val is not None:
        zone = "страх" if val < 40 else ("нейтрально" if val <= 60 else "жадность")
        variants.append((
            "Индекс страха и жадности сейчас — что показывает?",
            ["страх", "нейтрально", "жадность"],
            ["страх", "нейтрально", "жадность"].index(zone) + 1,
        ))

    if not variants:
        return None
    q, options, ans = random.choice(variants)
    order = list(range(len(options)))
    random.shuffle(order)
    options = [options[i] for i in order]
    ans = order.index(ans - 1) + 1
    return {"q": q, "options": options, "answer": ans, "date": _today()}


def quiz_command(st, data):
    """/викторина: новый вопрос или повтор с подсказкой, если вопрос уже на столе."""
    if not isinstance(data, dict) or not data.get("btc_price"):
        return "🎲 Викторина подскользнулась — рынок не отвечает. Попробуй позже."
    q = st.get("quiz_pending")
    if isinstance(q, dict) and q.get("date") == _today():
        return ("🎲 Вопрос уже на столе: «%s»\n"
                "  1) %s\n  2) %s\n  3) %s\n\n"
                "Ответ — /ответ 1, 2 или 3. Один заход — так честно." % (
                    q["q"], q["options"][0], q["options"][1], q["options"][2]))
    q = _make_question(st, data)
    if not q:
        return ("🎲 Сегодня без викторины — фактов для вопроса не хватает."
                " Рынок отзывается — вопрос прилетит.")
    st["quiz_pending"] = q
    return ("🎲 Вопрос дня: «%s»\n"
            "  1) %s\n  2) %s\n  3) %s\n\n"
            "Ответ — /ответ 1, 2 или 3. Один заход — так честно." % (
                q["q"], q["options"][0], q["options"][1], q["options"][2]))


def quiz_answer_command(st, arg_text, user_name):
    """/ответ N: сверяем со спрятанным ответом, счёт копим в quiz_stats."""
    q = st.get("quiz_pending")
    who = (user_name or "бомж").strip()[:24]
    if not isinstance(q, dict) or q.get("date") != _today():
        return ("🎲 Викторина сейчас не идёт. Вопрос днём прилетит сам,"
                " а можешь позвать его командой /викторина.")
    parts = (arg_text or "").split()
    if len(parts) < 2 or parts[1].strip() not in ("1", "2", "3"):
        return "🎲 Ответ таков: /ответ 1, /ответ 2 или /ответ 3."
    n = int(parts[1].strip())
    stats = st.setdefault("quiz_stats", {})
    s = stats.setdefault(who, {"right": 0, "total": 0})
    if q.get("answered_by", {}).get(who):
        return ("🎲 %s, ты уже ответил — один заход на вопрос, так честно."
                " Правильный ответ откроется в финале." % who)
    q.setdefault("answered_by", {})[who] = True
    s["total"] += 1
    right = (n == q["answer"])
    if right:
        s["right"] += 1
        verdict = random.choice(["В точку, бомж!", "Глаз-алмаз.", "Читаешь рынок как открытую книгу."])
    else:
        verdict = random.choice(["Мимо кассы.", "Рынок перехитрил.", "Бывает и такое — караул не настал."])
    head = "✅" if right else "❌"
    return ("%s %s\nПравильный ответ: %d) %s\nТвой счёт: %d из %d." % (
        head, verdict, q["answer"], q["options"][q["answer"] - 1], s["right"], s["total"]))
