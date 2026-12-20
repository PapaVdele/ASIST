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
from datetime import date

INFO_URL = "https://api.hyperliquid.xyz/info"
LB_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
USD = 1_000_000
BIG_CHANGE = 0.30  # изменение позиции >30% — заметка


def _num(x):
    try:
        return float(x)
    except Exception:
        return 0.0


UA = {"User-Agent": "Mozilla/5.0 (crypto-assist bot)"}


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
    liq = pos.get("liquidationPx")
    liq_s = f"{_num(liq):,.2f}" if liq else "—"
    pnl = _num(pos.get("unrealizedPnl"))
    lev = (pos.get("leverage") or {}).get("value", "?")
    val = _num(pos.get("positionValue"))
    pnl_s = f"+{pnl/USD:.2f}M$" if pnl >= 0 else f"{pnl/USD:.2f}M$"
    return (f"    {coin} {side} {lev}x | ${val/USD:,.1f}M | вход {entry:,.2f} | "
            f"ликвидация {liq_s} | PnL {pnl_s}")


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
            return prev, []
        snaps["__eq"] = _num(state.get("marginSummary", {}).get("accountValue"))
        snaps["__ts"] = date.today().isoformat()
        for p in _positions(state):
            snaps[f"{p['coin']}-{p['side']}"] = p
        return snaps, lines
    state = _fetch_state(addr)
    if state is None:
        return prev, [f"    {addr[:6]}…: Hyperliquid не отвечает"]
    equity = _num((state.get("marginSummary") or {}).get("accountValue"))
    snaps["__eq"] = equity
    snaps["__ts"] = date.today().isoformat()
    for p in _positions(state):
        snaps[f"{p['coin']}-{p['side']}"] = p
    old_eq = prev.get("__eq") or 0
    if prev and old_eq:
        delta = (equity / old_eq - 1) * 100
        if abs(delta) > 50:
            lines.append(f"    equity {'взлетел' if delta > 0 else 'просел'} на {abs(delta):.0f}%: ${old_eq/USD:,.0f}M -> ${equity/USD:,.0f}M")
    for key, p in snaps.items():
        if key.startswith("__"):
            continue
        old = prev.get(key)
        if not isinstance(old, dict):
            old = None
        old_val = _num((old or {}).get("value"))
        if not old or old_val <= 0:
            side_ru = "ЛОНГ" if p.get("side") == "long" else "ШОРТ"
            lines.append(f"    🆕 ОТКРЫЛ {side_ru} {p.get('coin', '?')} на ${_num(p.get('value'))/USD:,.1f}M (вход {_num(p.get('entry')):,.2f}, ликвидация {_num(p.get('liq')):,.2f})")
        else:
            dv = _num(p.get("value")) - old_val
            if abs(dv / old_val) > BIG_CHANGE:
                verb = "НАРАСТИЛ" if dv > 0 else "СОКРАТИЛ"
                lines.append(f"    {verb} {p.get('coin', '?')} {p.get('side', '?')}: ${old_val/USD:,.1f}M -> ${_num(p.get('value'))/USD:,.1f}M")
    for key, p in prev.items():
        if key.startswith("__"):
            continue
        if not isinstance(p, dict):
            continue
        if key not in snaps:
            side_ru = "лонг" if p.get("side") == "long" else "шорт"
            lines.append(f"    ✅ ЗАКРЫЛ {side_ru} {p.get('coin', '?')} (${_num(p.get('value'))/USD:,.1f}M)")
    return snaps, lines


def whale_changes(st, whales=None):
    """Сравнение позиций китов с прошлым снапшотом. Возвращает алерт-текст или None."""
    if whales is None:
        from . import config
        whales = config.WHALES
    snap_all = st.setdefault("whale_snap", {})
    blocks = []
    for item in whales:
        addr, label = (item if isinstance(item, (list, tuple)) else (item, "кит"))
        snaps, lines = _snapshot_pos(st, addr)
        if lines:
            blocks.append(f"  ▸ {label} ({addr[:6]}…{addr[-4:]}):\n" + "\n".join(lines))
        snap_all[addr] = snaps
    if not blocks:
        return None
    return "🐋 Движения известных китов:\n" + "\n\n".join(blocks)


def whales_report(st=None):
    """Полный отчёт /киты: известные киты с позициями + топ платформы из последнего скана."""
    try:
        return _whales_report_inner(st)
    except Exception as e:
        log.error("whales_report: %s: %s", e.__class__.__name__, e)
        return ("🛰 Кит-радар: внутренний сбой отчёта (%s). Команда жива — попробуй позже.\n"
                "Ничего не потеряно: это только просмотр." % e.__class__.__name__)


def _whales_report_inner(st=None):
    st = st or {}
    from . import config
    lines = ["🛰 Кит-радар Hyperliquid:", ""]
    for item in config.WHALES:
        addr, label = (item if isinstance(item, (list, tuple)) else (item, "кит"))
        state = _fetch_state(addr)
        if state is None:
            lines.append(f"  ▸ {label}: Hyperliquid не отвечает — позиции покажу при следующем запуске")
            continue
        equity = _num((state.get("marginSummary") or {}).get("accountValue"))
        lines.append(f"  ▸ {label} ({addr[:6]}…{addr[-4:]}) — equity ${equity/USD:,.2f}M")
        got = False
        for p in state.get("assetPositions") or []:
            if not isinstance(p, dict):
                continue
            s = _fmt_pos(p)
            if s:
                lines.append(s)
                got = True
        if not got:
            lines.append("    (активных позиций нет)")
    discovered = (st or {}).get("whale_discovered") or []
    if discovered:
        lines.append("")
        lines.append("🔍 Новые крупные киты (авто-поиск по лидерборду):")
        for d in discovered[:10]:
            if not isinstance(d, dict):
                continue
            a = d.get("addr") or "?"
            eq = _num(d.get("eq"))
            day = _num(d.get("day"))
            lines.append(f"    {a[:6]}…{a[-4:]} — equity ${eq/USD:,.1f}M, день ${day/USD:+,.2f}M ({d.get('date', '—')})")
    lines.append("")
    lines.append("Позиции публичны on-chain; китовый шорт может быть хеджем — не копируй вслепую.")
    return "\n".join(lines)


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
        if len(picks) >= 15:
            break
        if a in known:
            continue
        eq = _num(r.get("accountValue"))
        if eq >= plat_eq:
            continue
        if eq < 10 * USD:
            break
        picks.append({"addr": a, "eq": eq, "date": today, "day": _num(perf(r).get("day", {}).get("pnl")),
                      "week": _num(perf(r).get("week", {}).get("pnl"))})

    # свежие с большой дневной прибылью (equity > $1M, день > $2M)
    for r in rows:
        a = r.get("ethAddress")
        if not a:
            continue
        if a in known:
            continue
        eq = _num(r.get("accountValue"))
        day = _num(perf(r).get("day", {}).get("pnl"))
        if eq >= plat_eq:
            continue
        if eq > USD and day > 2 * USD:
            if not any(p["addr"] == a for p in picks):
                picks.append({"addr": a, "eq": eq, "date": today, "day": day, "week": _num(perf(r).get("week", {}).get("pnl"))})
        if len(picks) >= 25:
            break

    old_list = st.get("whale_discovered") or []
    known_addr = {d["addr"] for d in old_list}
    new = [p for p in picks if p["addr"] not in known_addr]
    st["whale_discovered"] = (new + old_list)[:25]

    lines = ["🔍 Ежедневный скан китов Hyperliquid:"]
    known_now = {p["addr"] for p in new}
    for p in picks[:10]:
        tag = " (НОВЫЙ!)" if p["addr"] in known_now else ""
        lines.append(f"    {p['addr'][:6]}…{p['addr'][-4:]} — equity ${p['eq']/USD:,.1f}M, день ${p['day']/USD:+,.2f}M{tag}")
    lines.append("\nСмотри позиции: /киты. Добавить в постоянное наблюдение — пришли адрес мне.")
    return "\n".join(lines)
