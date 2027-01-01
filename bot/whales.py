"""Кит-радар Hyperliquid: слежение за известными китами + авто-поиск новых.

Все данные публичные (Hyperliquid on-chain):
- Позиция адреса: POST https://api.hyperliquid.xyz/info {"type":"clearinghouseState"}
- Лидерборд (все трейдеры): GET https://stats-data.hyperliquid.xyz/Mainnet/leaderboard

Известные киты — в config.WHALES (адреса подтверждены публично).
Новые киты — обнаруживаются автоматически раз в день по лидерборду.
"""
import logging
import requests

log = logging.getLogger("whales")
from datetime import date, timedelta

INFO_URL = "https://api.hyperliquid.xyz/info"
LB_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
USD = 1_000_000
BIG_CHANGE = 0.30  # изменение позиции >30% — заметка
FLOW_MIN = 1_000_000  # заметный чистый поток китов за день
FLOW_EDGE = 0.2  # доля чистого потока от оборота для вердикта


def _num(x):
    try:
        return float(x)
    except Exception:
        return 0.0


UA = {"User-Agent": "Mozilla/5.0 (crypto-assist bot)"}


def _money(x):
    """Однозначный формат денег: всегда $ и русские единицы ($23.4 млн, -$450 тыс)."""
    x = _num(x)
    sign = "-" if x < 0 else ""
    a = abs(x)
    if a >= USD:
        return f"{sign}${a/USD:,.1f} млн"
    if a >= 1_000:
        return f"{sign}${a/1_000:,.0f} тыс"
    return f"{sign}${a:,.0f}"


def _pnls(x):
    x = _num(x)
    return ("+" + _money(x)) if x >= 0 else _money(x)


def _dir_tag(sign, side):
    """Куда кит деньгами: наращивает лонг или гасит шорт — покупка; наоборот — продажа."""
    buy = (sign > 0) == (side == "long")
    return ("🟢", 1) if buy else ("🔴", -1)


def _flow_add(st, usd, tag, coin=None):
    """Копилка потока китов за день: покупки против продаж в USD (v19.12)."""
    today = date.today().isoformat()
    f = st.setdefault("whale_flow", {})
    if f.get("date") != today:
        # v19.14.16: прошлый день — в историю недели (кап 7), карта недели ест его по воскресеньям
        if f.get("date") and (f.get("buy") or f.get("sell")):
            hist = st.setdefault("whale_flow_history", [])
            hist.append({"date": f["date"], "buy": f.get("buy", 0.0), "sell": f.get("sell", 0.0)})
            st["whale_flow_history"] = hist[-7:]
        f.clear()
        f["date"] = today
    usd = abs(_num(usd))
    if usd <= 0:
        return
    if tag > 0:
        f["buy"] = round(f.get("buy", 0.0) + usd, 2)
    else:
        f["sell"] = round(f.get("sell", 0.0) + usd, 2)
    cs = f.setdefault("coins", {}).setdefault(coin or "?", {"buy": 0.0, "sell": 0.0})
    if tag > 0:
        cs["buy"] = round(cs.get("buy", 0.0) + usd, 2)
    else:
        cs["sell"] = round(cs.get("sell", 0.0) + usd, 2)


def _fetch_state(addr):
    """Позиции кита: POST с ретраями — облака (GitHub Actions) иногда дают сбой."""
    last = None
    for i in range(3):
        try:
            r = requests.post(INFO_URL, json={"type": "clearinghouseState", "user": addr},
                              timeout=30, headers=UA)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            import time
            time.sleep(2 * (i + 1))
    log.warning("Состояние кита недоступно: %s", last.__class__.__name__)
    return None


def _fmt_pos(p):
    pos = p.get("position", {})
    coin = pos.get("coin", "?")
    szi = _num(pos.get("szi"))
    if abs(szi) < 1e-12:
        return None
    side = "ЛОНГ" if szi > 0 else "ШОРТ"
    entry = _num(pos.get("entryPx"))
    liq_raw = pos.get("liquidationPx")
    liq = _num(liq_raw)
    pnl = _num(pos.get("unrealizedPnl"))
    lev = (pos.get("leverage") or {}).get("value", "?")
    val = _num(pos.get("positionValue"))
    margin = _num(pos.get("marginUsed"))
    mark = val / abs(szi) if abs(szi) else 0.0
    liq_s = f" → ликвидация {liq:,.2f} (до неё {abs(liq/mark - 1)*100:.0f}%)" if liq else ""
    if liq and mark:
        liq_s = f" → ликвидация {liq:,.2f} (до неё {abs(liq/mark - 1)*100:.0f}%)"
    elif liq:
        liq_s = f" → ликвидация {liq:,.2f}"
    roe = f" · ROE {pnl/margin*100:+.0f}%" if margin else ""
    return (f"  • {coin} {side} {lev}x · {_money(val)} · вход {entry:,.2f}{liq_s}"
            f" · PnL {_pnls(pnl)}{roe}")


def _positions(state):
    out = []
    for p in state.get("assetPositions") or []:
        if not isinstance(p, dict):
            continue
        pos = p.get("position") or {}
        szi = _num(pos.get("szi"))
        if abs(szi) < 1e-12:
            continue
        out.append({
            "coin": pos.get("coin", "?"),
            "side": "long" if szi > 0 else "short",
            "value": _num(pos.get("positionValue")),
            "entry": _num(pos.get("entryPx")),
            "liq": pos.get("liquidationPx"),
        })
    return out


def _snapshot_pos(st, addr):
    prev = (st.get("whale_snap") or {}).get(addr) or {}
    snaps = {}
    lines = []
    if not prev:
        # первый раз видим кита — создаём базу без ложных "открыл лонг"
        state = _fetch_state(addr)
        if state is None:
            return {}, [], False
        snaps["__eq"] = _num(state.get("marginSummary", {}).get("accountValue"))
        snaps["__ts"] = date.today().isoformat()
        for p in _positions(state):
            snaps[f"{p['coin']}-{p['side']}"] = p
        return snaps, lines, True
    state = _fetch_state(addr)
    if state is None:
        return prev, [], False  # молчим — покажем всё при следующем запуске
    equity = _num((state.get("marginSummary") or {}).get("accountValue"))
    snaps["__eq"] = equity
    snaps["__ts"] = date.today().isoformat()
    for p in _positions(state):
        snaps[f"{p['coin']}-{p['side']}"] = p
    old_eq = prev.get("__eq") or 0
    if prev and old_eq:
        delta = (equity / old_eq - 1) * 100
        if abs(delta) > 50:
            lines.append(f"    Капитал {'вырос' if delta > 0 else 'просел'} на {abs(delta):.0f}%: {_money(old_eq)} → {_money(equity)}")
    for key, p in snaps.items():
        if key.startswith("__"):
            continue
        old = prev.get(key)
        if not isinstance(old, dict):
            old = None
        old_val = _num((old or {}).get("value"))
        if not old or old_val <= 0:
            side_ru = "ЛОНГ" if p.get("side") == "long" else "ШОРТ"
            emoji, tag = _dir_tag(1, p.get("side"))
            lines.append(f"    {emoji} 🆕 ОТКРЫЛ {side_ru} {p.get('coin', '?')} на {_money(_num(p.get('value')))} (вход {_num(p.get('entry')):,.2f}, ликвидация {_num(p.get('liq')):,.2f})")
            _flow_add(st, _num(p.get("value")), tag, p.get("coin", "?"))
        else:
            dv = _num(p.get("value")) - old_val
            if abs(dv / old_val) > BIG_CHANGE:
                verb = "НАРАСТИЛ" if dv > 0 else "СОКРАТИЛ"
                emoji, tag = _dir_tag(dv, p.get("side"))
                lines.append(f"    {emoji} {verb} {p.get('coin', '?')} {p.get('side', '?')}: {_money(old_val)} → {_money(_num(p.get('value')))}")
                _flow_add(st, dv, tag, p.get("coin", "?"))
    for key, p in prev.items():
        if key.startswith("__"):
            continue
        if not isinstance(p, dict):
            continue
        if key not in snaps:
            side_ru = "лонг" if p.get("side") == "long" else "шорт"
            emoji, tag = _dir_tag(-1, p.get("side"))
            lines.append(f"    {emoji} ✅ ЗАКРЫЛ {side_ru} {p.get('coin', '?')} ({_money(_num(p.get('value')))})")
            _flow_add(st, _num(p.get("value")), tag, p.get("coin", "?"))
    return snaps, lines, True


def whale_changes(st, whales=None):
    """Сравнение позиций китов с прошлым снапшотом. Возвращает алерт-текст или None."""
    if whales is None:
        from . import config
        whales = list(config.WHALES)
        # v19.13: под слежением и автонайденные крупные киты
        labels = st.get("whale_labels") or {}
        whales += [(a, labels.get(a, "кит")) for a in (st.get("whales_track") or []) if isinstance(a, str)]
    snap_all = st.setdefault("whale_snap", {})
    blocks = []
    ok = 0
    for item in whales:
        addr, label = (item if isinstance(item, (list, tuple)) else (item, "кит"))
        snaps, lines, api_ok = _snapshot_pos(st, addr)
        if lines:
            blocks.append(f"  ▸ {label} ({addr[:6]}…{addr[-4:]}):\n" + "\n".join(lines))
        if api_ok:
            ok += 1
        snap_all[addr] = snaps
    if not blocks:
        return None  # спят или Hyperliquid не отвечает — молчим
    fl = _flow_line_inner(st)
    if fl:
        blocks.append("\n".join(fl))
    return "🐋 Киты проснулись:\n" + "\n\n".join(blocks)


def _flow_line_inner(st):
    """Поток покупок/продаж китов за день: список строк отчёта или []."""
    f = (st or {}).get("whale_flow") or {}
    buy, sell = _num(f.get("buy")), _num(f.get("sell"))
    if buy + sell < USD:
        return []
    net = buy - sell
    total = buy + sell
    if abs(net) >= max(FLOW_MIN, FLOW_EDGE * total):
        verdict = "чисто покупают" if net > 0 else "чисто продают"
    else:
        verdict = "покупают и продают вровень"
    d = f.get("date") or ""
    label = "сегодня" if d == date.today().isoformat() else "за вчера"
    lines = [f"🐋 Киты {label}: покупок {_money(buy)}, продаж {_money(sell)} → {verdict}."]
    rows = []
    for c, cs in (f.get("coins") or {}).items():
        if c == "?" or not isinstance(cs, dict):
            continue
        net_c = _num(cs.get("buy")) - _num(cs.get("sell"))
        if abs(net_c) >= FLOW_MIN:
            rows.append((net_c, c))
    if rows:
        rows.sort(key=lambda r: r[0], reverse=True)
        s = f"Сильнее всего покупают {rows[0][1]} ({_pnls(rows[0][0])})"
        if len(rows) > 1 and rows[-1][0] < 0:
            s += f"; продают {rows[-1][1]} ({_pnls(rows[-1][0])})"
        lines.append(s + ".")
    return lines


def flow_line(st):
    """Строка потока китов для daily/final. None — нечего показать."""
    fl = _flow_line_inner(st)
    return "\n".join(fl) if fl else None


def whales_report(st=None):
    """Полный отчёт /киты: известные киты с позициями + топ платформы из последнего скана."""
    try:
        return _whales_report_inner(st)
    except Exception as e:
        log.error("whales_report: %s: %s", e.__class__.__name__, e)
        return ("🛰 Кит-радар: внутренний сбой отчёта (%s). Команда жива — попробуй позже.\n"
                "Ничего не потеряно: это только просмотр." % e.__class__.__name__)


def _position_summary(state):
    """Лучшая (по размеру) активная позиция кита или None, если кит спит."""
    if not isinstance(state, dict):
        return None
    best = None
    for p in state.get("assetPositions") or []:
        if not isinstance(p, dict):
            continue
        pos = p.get("position") or {}
        szi = _num(pos.get("szi"))
        if abs(szi) < 1e-12:
            continue
        val = abs(_num(pos.get("positionValue")))
        rec = {"coin": pos.get("coin", "?"),
               "side": "long" if szi > 0 else "short",
               "value": val,
               "entry": _num(pos.get("entryPx"))}
        if best is None or val > best["value"]:
            best = rec
    return best


def _whales_report_inner(st=None, collect=None):
    st = st or {}
    from . import config
    lines = ["🛰 КИТ-РАДАР Hyperliquid", ""]
    fl = _flow_line_inner(st or {})
    if fl:
        lines.extend(fl)
        lines.append("")
    active = 0
    for item in config.WHALES:
        addr, label = (item if isinstance(item, (list, tuple)) else (item, "кит"))
        state = _fetch_state(addr)
        if state is None:
            continue  # не отвечающий адрес — не пишем, вернёмся при следующем запуске
        pos_list = []
        for pr in state.get("assetPositions") or []:
            if not isinstance(pr, dict):
                continue
            s = _fmt_pos(pr)
            if s:
                pos_list.append((pr, s))
        if not pos_list:
            continue  # кит спит — о нём вообще не пишем
        active += 1
        ms = state.get("marginSummary") or {}
        equity = _num(ms.get("accountValue"))
        margin_used = _num(ms.get("totalMarginUsed"))
        free = _num(state.get("withdrawable"))
        lines.append(f"▸ {label} ({addr[:6]}…{addr[-4:]})")
        lines.append(f"  💰 Капитал {_money(equity)} · маржа {_money(margin_used)} · свободно {_money(free)}")
        pos_list.sort(key=lambda ps: abs(_num((ps[0].get("position") or {}).get("positionValue"))), reverse=True)
        for pr, s in pos_list:
            lines.append(s)
            if collect is not None:
                pos = pr.get("position") or {}
                collect.append({
                    "label": label,
                    "coin": pos.get("coin", "?"),
                    "side": "ЛОНГ" if _num(pos.get("szi")) > 0 else "ШОРТ",
                    "pnl": _num(pos.get("unrealizedPnl")),
                })

    discovered = (st or {}).get("whale_discovered") or []
    disc_lines = []
    fetches = 0
    for d in discovered:
        if len(disc_lines) >= 5:
            break
        if not isinstance(d, dict):
            continue
        a = d.get("addr") or "?"
        pos = d.get("pos") if isinstance(d.get("pos"), dict) else None
        if pos is None and a != "?" and fetches < 6:
            fetches += 1
            sstate = _fetch_state(a)
            pos = _position_summary(sstate)
        if not pos or _num(pos.get("value")) < USD:
            continue  # спит — мимо
        lbl = (st or {}).get("whale_labels", {}).get(a)
        head = (lbl + " · " if lbl else "") + f"{a[:6]}…{a[-4:]}"
        disc_lines.append(
            f"  {head} · {pos.get('coin', '?')} "
            f"{'ЛОНГ' if pos.get('side') == 'long' else 'ШОРТ'} {_money(pos.get('value'))}"
            f" · капитал {_money(d.get('eq'))} · день {_pnls(d.get('day'))}"
        )
    if disc_lines:
        active += len(disc_lines)
        lines.append("")
        lines.append("🔍 Новые крупные киты (авто-поиск, только с позициями):")
        lines.extend(disc_lines)

    # v19.14.13: автокиты — сколько на радаре и кто самый жирный
    track = (st or {}).get("whales_track") or []
    if track:
        cut = (date.today() - timedelta(days=7)).isoformat()
        fresh = sum(1 for w in (st.get("whale_discovered") or [])
                    if isinstance(w, dict) and w.get("addr") in track
                    and (w.get("date") or "")[:10] >= cut)
        best = None
        for w in (st.get("whale_discovered") or []):
            if isinstance(w, dict) and w.get("addr") in track and _num(w.get("eq")) > 0:
                if best is None or _num(w.get("eq")) > _num(best.get("eq")):
                    best = w
        tail = ""
        if best:
            lbl = (st.get("whale_labels") or {}).get(best.get("addr", ""), "авто-кит")
            tail = " · самый жирный: %s (%s)" % (lbl, _money(best["eq"]))
        auto_line = "🛰 Авто-киты на радаре: %d%s · за неделю новых: %d" % (len(track), tail, fresh)
        lines.append(auto_line)

    if not active:
        base = ("😴 Все киты спят: активных позиций нет. "
                "Кто проснётся — покажу сразу в алертах и /киты.")
        if auto_line:
            base += "\n" + auto_line
        return base
    lines.append("")
    lines.append("Позиции публичны on-chain. Китовый шорт может быть хеджем — не копируй вслепую.")
    return "\n".join(lines)



def whales_full(st=None):
    """Отчёт /киты + график PnL позиций. Возвращает (текст, png|None)."""
    st = st or {}
    collected = []
    try:
        text = _whales_report_inner(st, collect=collected)
    except Exception as e:
        log.error("whales_report: %s: %s", e.__class__.__name__, e)
        return ("🛰 Кит-радар: внутренний сбой отчёта (%s). Команда жива — попробуй позже.\n"
                "Ничего не потеряно: это только просмотр." % e.__class__.__name__), None
    png = None
    try:
        from . import charts
        png = charts.build_whale_chart(collected)
    except Exception as e:
        log.error("График китов: %s: %s", e.__class__.__name__, e)
    return text, png


def whale_discovery(st):
    """Раз в день: лидерборд -> крупнейшие и лучшие по дневному PnL, которых нет в списке."""
    from . import config
    today = date.today().isoformat()
    if st.get("whale_scan_date") == today:
        return None
    rows = None
    last_err = None
    for i in range(2):
        try:
            r = requests.get(LB_URL, timeout=120, headers=UA)
            r.raise_for_status()
            rows = r.json()["leaderboardRows"]
            break
        except Exception as e:
            last_err = e
    if rows is None:
        e = last_err
        st["whale_scan_date"] = today
        return f"Кит-скан: лидерборд недоступен ({e.__class__.__name__}) — попробую завтра."
    st["whale_scan_date"] = today

    known = {w[0] if isinstance(w, (list, tuple)) else w for w in config.WHALES}
    known |= {d.get("addr") for d in st.get("whale_discovered", [])}
    def perf(r):
        out = {}
        for w in r.get("windowPerformances", []):
            if isinstance(w, (list, tuple)) and len(w) >= 2:
                out[w[0]] = w[1]
            elif isinstance(w, dict) and "window" in w:
                out[w["window"]] = w
        return out

    by_eq = sorted(rows, key=lambda r: _num(r.get("accountValue")), reverse=True)
    plat_eq = 1_000_000_000  # выше $1B — казна/платформа, не трейдер
    picks = []
    for r in by_eq:
        a = r.get("ethAddress")
        if not a:
            continue
        if len(picks) >= 20:
            break
        if a in known:
            continue
        eq = _num(r.get("accountValue"))
        if eq >= plat_eq:
            continue
        if eq < 5 * USD:
            break
        day = _num(perf(r).get("day", {}).get("pnl"))
        week = _num(perf(r).get("week", {}).get("pnl"))
        # деньги без движения — касса, не трейдер: нужен живой сигнал
        if abs(day) < USD and abs(week) < 3 * USD:
            continue
        picks.append({"addr": a, "eq": eq, "date": today, "day": day, "week": week})

    # v19.13: свежие с большим дневным или месячным PnL — и прибыльные, и крупные лузеры
    for r in rows:
        a = r.get("ethAddress")
        if not a:
            continue
        if a in known:
            continue
        eq = _num(r.get("accountValue"))
        day = _num(perf(r).get("day", {}).get("pnl"))
        month = _num(perf(r).get("month", {}).get("pnl"))
        if eq >= plat_eq:
            continue
        hit = (eq > USD and abs(day) > 2 * USD) or (eq > USD and abs(month) > 3 * USD)
        if hit:
            if not any(p["addr"] == a for p in picks):
                picks.append({"addr": a, "eq": eq, "date": today, "day": day,
                              "week": _num(perf(r).get("week", {}).get("pnl")),
                              "month": month})
        if len(picks) >= 40:
            break

    old_list = st.get("whale_discovered") or []
    known_addr = {d["addr"] for d in old_list if isinstance(d, dict)}
    new = []
    # Проверка в Hyperliquid: кандидат обязан иметь активную позицию от $1 млн.
    # Деньги без позиций (казна, кэш) не кит-трейдер — мимо.
    for p in picks:
        if len(new) >= 15:
            break
        if p["addr"] in known_addr:
            continue
        state = _fetch_state(p["addr"])
        pos = _position_summary(state)
        if not pos or _num(pos.get("value")) < USD:
            continue
        p["pos"] = pos
        new.append(p)
    st["whale_discovered"] = (new + old_list)[:60]

    # v19.13: крупные автонайденные киты — под слежение (радар + китовый поток)
    track = st.setdefault("whales_track", [])
    labels = st.setdefault("whale_labels", {})
    for p in new:
        if _num(p.get("eq")) >= config.WHALE_TRACK_MIN and p["addr"] not in track:
            track.append(p["addr"])
            n = st.setdefault("whale_label_next", 1)
            labels.setdefault(p["addr"], f"авто-кит #{n}")
            st["whale_label_next"] = n + 1
    if len(track) > 12:
        dropped, track[:] = track[:-12], track[-12:]
        snap_all = st.get("whale_snap") or {}
        for a in dropped:
            snap_all.pop(a, None)
            labels.pop(a, None)

    if not new:
        return "🔍 Скан китов: новых активных китов не нашлось. Спокойный день."
    lines = ["🔍 Скан китов Hyperliquid — кто реально в игре:"]
    for p in new[:10]:
        pos = p.get("pos") or {}
        side_ru = "ЛОНГ" if pos.get("side") == "long" else "ШОРТ"
        lbl = labels.get(p["addr"])
        head = (lbl + " · " if lbl else "") + f"{p['addr'][:6]}…{p['addr'][-4:]}"
        lines.append(f"    {head} · {pos.get('coin', '?')} {side_ru} "
                     f"{_money(pos.get('value'))} · капитал {_money(p['eq'])} · день {_pnls(p['day'])}")
    lines.append("")
    lines.append("Позиции проверены в Hyperliquid. /киты — детали по известным китам.")
    return "\n".join(lines)


def whale_coin_command(st, arg_text):
    """v19.14.16: /кит SOL — поток китов по монете за сегодня. Без аргумента — по всем."""
    parts = (arg_text or "").split()
    f = st.get("whale_flow") or {}
    today = date.today().isoformat()
    if f.get("date") != today or not (f.get("buy") or f.get("sell")):
        return ("🐋 Киты за сегодня молчат — потока ещё нет. Заметим первым в /алерт и /киты.")
    coins = f.get("coins") or {}
    if len(parts) < 2:
        ranked = sorted(coins.items(), key=lambda kv: -((kv[1].get("buy", 0) or 0) + (kv[1].get("sell", 0) or 0)))[:3]
        if not ranked:
            return "🐋 Киты двигались, но по монетам — не разобрать. Погляди /киты."
        lines = ["🐋 Киты за сегодня — по монетам:"]
        for sym, c in ranked:
            net = (c.get("buy", 0) or 0) - (c.get("sell", 0) or 0)
            word = "набирают" if net > 0 else "сбрасывают"
            lines.append("  %s: купили %s, продали %s → %s" % (sym, _money(c.get("buy", 0) or 0), _money(c.get("sell", 0) or 0), word))
        return "\n".join(lines)
    sym = parts[1].upper()
    c = coins.get(sym)
    if not c:
        return "🐋 По %s за сегодня китов не видно — тишина по этой монете." % sym
    net = (c.get("buy", 0) or 0) - (c.get("sell", 0) or 0)
    word = "набирают" if net > 0 else ("сбрасывают" if net < 0 else "стоят ровно")
    return "🐋 %s за сегодня: купили %s, продали %s → перевес: %s." % (
        sym, _money(c.get("buy", 0) or 0), _money(c.get("sell", 0) or 0), word)
