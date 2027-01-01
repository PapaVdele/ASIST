import logging
from datetime import datetime, timedelta, timezone

import requests

from . import config, market, binance

log = logging.getLogger(__name__)

DISCLAIMER = "\n\n⚠️ Информационная аналитика, не является инвестрекомендацией."

FNG_URL = "https://api.alternative.me/fng/"

LABEL_RU = {
    "extreme fear": "крайний страх",
    "fear": "страх",
    "neutral": "нейтрально",
    "greed": "жадность",
    "extreme greed": "крайняя жадность",
}


def _now():
    return datetime.now(timezone.utc)


def _parse(s):
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def fear_greed():
    """(value, label, prev_value) индекса страха и жадности либо None."""
    try:
        r = requests.get(FNG_URL, params={"limit": 2, "format": "json"}, timeout=20)
        data = r.json().get("data") or []
        if data:
            cur = int(data[0]["value"])
            label = data[0].get("value_classification", "")
            prev = int(data[1]["value"]) if len(data) > 1 else cur
            return cur, label, prev
    except Exception as e:
        log.error("Ошибка Fear&Greed: %s", e)
    return None


def fear_greed_line(st):
    """Строка настроения рынка для утреннего/вечернего отчёта."""
    fng = fear_greed()
    if not fng:
        return ""
    value, label, prev = fng
    st["fng_last"] = value
    line = f"\n\n🧭 Настроение рынка: {LABEL_RU.get(label, label)} ({value}/100)"
    change = value - prev
    if change:
        line += f" — вчера {prev} ({change:+d})"
    if abs(change) >= 10:
        if change > 0:
            line += "\n⚠️ Настроение резко улучшилось — на перегреве важно не гнаться за последним вагоном."
        else:
            line += "\n⚠️ Настроение резко ухудшилось — паника в рынке, осторожнее с рисками."
    return line


def _clamp01(x):
    return max(0.0, min(1.0, x))


def _near_level(book, sides, price, below):
    """Ближайший магнит указанных сторон относительно цены (в %). None — если пусто."""
    best = None
    for side in sides:
        for b in (book or {}).get(side) or []:
            try:
                lv = float(b)
            except (TypeError, ValueError):
                continue
            if lv <= 0 or price <= 0:
                continue
            d = (lv / price - 1) * 100
            if (below and d < 0) or (not below and d > 0):
                if best is None or abs(d) < abs(best):
                    best = d
    return best


def _voldrift_score(coin, entry):
    """Тренд объёма: сколько остаётся от пикового объёма наблюдения.
    Диапазон ограничен guard'ом затухания (ниже 80% пика наблюдение
    перезапускается в scan_candidates) — тут различаем удержание и свежий пик."""
    vol = coin.get("total_volume") or 0
    cap = coin.get("market_cap") or 0
    vr_max = entry.get("vol_ratio_max") or 0
    if vol <= 0 or cap <= 0 or vr_max <= 0:
        return 0.5, None
    keep = vol / (vr_max * cap)
    if keep >= 0.95:
        return 1.0, ("объём обновил пик" if keep > 1.05 else None)
    if keep >= 0.8:
        return 0.7, f"объём осел ({keep * 100:.0f}% пика)"
    if keep >= 0.55:
        return 0.4, f"объём подувает ({keep * 100:.0f}% пика)"
    return 0.15, f"объём подувает ({keep * 100:.0f}% пика)"


def _percoin_factor(st, cid):
    """Память по монете: множитель качества на истории её закрытий.
    Плохая история (winrate < 40% при n ≥ 2) режет скор, хорошая (≥ 60%) бустит."""
    hist = (st.get("signals_percoin") or {}).get(cid) or {}
    n = (hist.get("w") or 0) + (hist.get("l") or 0)
    if n < config.SIGNAL_COIN_MIN_N:
        return 1.0, None
    wr = hist["w"] / n
    if wr >= 0.6:
        return config.SIGNAL_COIN_BOOST, f"история монеты: {hist['w']} из {n} в плюс"
    if wr < 0.4:
        return config.SIGNAL_COIN_PENALTY, f"история монеты: {hist['w']} из {n} в плюс — слабая"
    return 1.0, None


def _magnet_score(st, sym, price, btc_price):
    """Магниты ликвидаций: «шорт» над ценой — цель вверх (топливо для лонга),
    «лонг» под ценой — магнит вниз (риск). Свои уровни монеты, иначе контекст BTC."""
    levels = ((st.get("magnets_auto") or {}).get("levels")) or {}
    sym = (sym or "").upper()
    own = levels.get(sym) or levels.get(sym.lower())
    if own:
        up = _near_level(own, ("шорт",), price, False)
        down = _near_level(own, ("лонг",), price, True)
        cand = [d for d in (up, down) if d is not None]
        if cand:
            best = min(cand, key=abs)
            if abs(best) <= 15:
                if best >= 0:
                    return 1.0, f"магнит сверху +{best:.1f}%"
                return 0.3, f"магнит снизу −{abs(best):.1f}%"
        return 0.5, None
    btc = levels.get("BTC")
    if btc and btc_price and btc_price > 0:
        bup = _near_level(btc, ("шорт",), btc_price, False)
        bdown = _near_level(btc, ("лонг",), btc_price, True)
        cand = [d for d in (bup, bdown) if d is not None]
        if cand:
            best = min(cand, key=abs)
            if abs(best) <= 3:
                if best >= 0:
                    return 0.7, f"BTC-магнит сверху +{best:.1f}%"
                return 0.35, f"BTC-магнит снизу −{abs(best):.1f}%"
    return 0.5, None


def _funding_score(sym, frows):
    """Фандинг: толпа в шортах (отрицательный) — топливо для роста, в лонгах — риск."""
    if not frows:
        return 0.5, None
    rate = frows.get((sym or "").upper())
    if rate is None:
        return 0.5, None
    s = _clamp01(0.5 - rate / 0.1)
    note = None
    if rate <= -0.05:
        note = f"фандинг {rate:+.3f}% — толпа в шортах"
    elif rate >= 0.05:
        note = f"фандинг {rate:+.3f}% — толпа в лонгах"
    return s, note


def _qscore(coin, entry, fng, mag_s=0.5, fund_s=0.5, vold_s=0.5):
    """Качество кандидата 0..1: глубина дна, объём, срок наблюдения, дрейф цены, фон рынка."""
    ath_change = coin.get("ath_change_percentage") or 0
    vol_ratio = entry.get("vol_ratio_max") or 0
    fp = entry.get("first_price") or 0
    lp = entry.get("last_price") or 0
    first_dt = _parse(entry.get("first_seen"))
    days = (datetime.now(timezone.utc) - first_dt).days if first_dt else 0
    s_depth = _clamp01((abs(ath_change) - abs(config.SIGNAL_BOTTOM_PCT)) / 15.0)
    s_vol = _clamp01((vol_ratio - config.SIGNAL_MIN_VOL_RATIO) / 0.07)
    s_days = _clamp01((days - config.SIGNAL_MIN_DAYS) / 5.0)
    drift = 0.5
    if fp > 0 and lp > 0:
        drift = _clamp01(0.5 + ((lp / fp) - 1) * 10)
    s_fng = 0.5
    if fng:
        s_fng = 1.0 if fng[0] <= 25 else (0.6 if fng[0] <= 45 else 0.2)
    return round(config.SIGNAL_W_DEPTH * s_depth + config.SIGNAL_W_VOL * s_vol
                 + config.SIGNAL_W_DAYS * s_days + config.SIGNAL_W_DRIFT * drift
                 + config.SIGNAL_W_FNG * s_fng
                 + config.SIGNAL_W_MAG * _clamp01(mag_s)
                 + config.SIGNAL_W_FUND * _clamp01(fund_s)
                 + config.SIGNAL_W_VOLD * _clamp01(vold_s), 3)


def _learn_min_score(st):
    learn = st.get("signals_learn") or {}
    ms = learn.get("min_score") or config.SIGNAL_MIN_SCORE
    return max(config.SIGNAL_SCORE_FLOOR, min(config.SIGNAL_SCORE_CEIL, ms))


def _learn_update(st, closed_records):
    """Самонастройка порога: если высокооценённые исторически отыгрывают
    лучше слабооценённых — порог растёт, иначе мягко снижается."""
    learn = st.setdefault("signals_learn", {})
    for r in closed_records:
        q = r.get("qscore")
        if q is None:
            continue
        hi = q >= 0.55
        nk = "n_hi" if hi else "n_lo"
        wk = "wins_hi" if hi else "wins_lo"
        learn[nk] = learn.get(nk, 0) + 1
        if (r.get("final_change") or 0) > 0:
            learn[wk] = learn.get(wk, 0) + 1
    nh, nl = learn.get("n_hi", 0), learn.get("n_lo", 0)
    if nh >= 5 and nl >= 5 and (nh + nl) % 5 == 0:
        wr_hi = learn.get("wins_hi", 0) / nh
        wr_lo = learn.get("wins_lo", 0) / nl
        if wr_hi - wr_lo >= 0.15:
            learn["min_score"] = min(config.SIGNAL_SCORE_CEIL, learn.get("min_score", config.SIGNAL_MIN_SCORE) + 0.05)
            learn["last_tune"] = _now().isoformat(timespec="seconds")
        elif wr_hi - wr_lo < 0.05:
            learn["min_score"] = max(config.SIGNAL_SCORE_FLOOR, learn.get("min_score", config.SIGNAL_MIN_SCORE) - 0.05)
            learn["last_tune"] = _now().isoformat(timespec="seconds")


def quality_line(st):
    """🧪 Качество отбора: текущий порог и сравнение итогов принятых и отсеянных."""
    acc = [r for r in (st.get("signals_log") or []) if r.get("qscore") is not None and r.get("final_change") is not None]
    rejres = [r for r in (st.get("signals_rej") or []) if r.get("final_change") is not None]
    if len(acc) < 3 and len(rejres) < 3:
        return None
    parts = []
    if len(acc) >= 3:
        m = sum(r["final_change"] for r in acc) / len(acc)
        parts.append(f"принятые: ср. итог {m:+.1f}% (n={len(acc)})")
    if len(rejres) >= 3:
        m = sum(r["final_change"] for r in rejres) / len(rejres)
        parts.append(f"отсеянные: ср. итог {m:+.1f}% (n={len(rejres)})")
    return "🧪 Отбор: порог %.2f. %s." % (_learn_min_score(st), "; ".join(parts))


def scan_candidates(st, data):
    """Накапливает кандидатов и выдаёт сигнал, когда условия собраны.

    Логика: монета на дне (ath_change <= SIGNAL_BOTTOM_PCT), объём >= SIGNAL_MIN_VOL_RATIO
    капитализации, объёмы копятся >= SIGNAL_MIN_DAYS дней без затухания, цена не рухнула
    дальше чем на 10% от первой зафиксированной. После сигнала монета уходит в open_signals.
    """
    if not data or not data.get("all_coins"):
        return None, None
    now = _now()
    cands = st.setdefault("signals_candidates", {})
    opens = st.setdefault("open_signals", {})
    cooldown = st.setdefault("signals_cooldown", {})
    stale = []
    for ck, cv in cooldown.items():
        cd_dt = _parse(cv) if cv else None
        if not cd_dt or (now - cd_dt).days >= config.SIGNAL_COOLDOWN_DAYS * 2:
            stale.append(ck)
    for ck in stale:
        cooldown.pop(ck, None)
    # Разбираемся с отсеянными раньше: чем они стали через неделю.
    rej = st.setdefault("signals_rej", [])
    if rej:
        price_map = {c["id"]: (c.get("current_price") or 0) for c in (data.get("all_coins") or [])}
        for r in rej:
            if r.get("final_change") is None:
                dt = _parse(r.get("dropped"))
                if dt and (now - dt).days >= config.SIGNAL_REJ_RESOLVE_DAYS:
                    p = price_map.get(r.get("cid"))
                    fp = r.get("first_price") or 0
                    if p and fp > 0:
                        r["final_change"] = round((p / fp - 1) * 100, 2)
                        r["resolved"] = now.isoformat(timespec="seconds")
        st["signals_rej"] = rej[-300:]
    eligible = []
    new_signals = []

    chart_ids = []
    for coin in data["all_coins"]:
        cid = coin["id"]
        if cid in opens:
            continue
        # Кулдаун: свежезакрытая монета не переоткрывается автоматически.
        cd_iso = cooldown.get(cid)
        if cd_iso:
            cd_dt = _parse(cd_iso)
            if cd_dt and (now - cd_dt).days < config.SIGNAL_COOLDOWN_DAYS:
                continue
        price = coin.get("current_price") or 0
        vol = coin.get("total_volume") or 0
        cap = coin.get("market_cap") or 0
        ath_change = coin.get("ath_change_percentage") or 0
        if ath_change > config.SIGNAL_BOTTOM_PCT or cap < config.SIGNAL_MIN_CAP or price <= 0:
            continue
        vol_ratio = vol / cap if cap else 0
        if vol_ratio < config.SIGNAL_MIN_VOL_RATIO:
            continue

        entry = cands.get(cid)
        if not entry:
            cands[cid] = {
                "name": coin.get("name", cid),
                "symbol": (coin.get("symbol") or "").upper(),
                "first_seen": now.isoformat(timespec="seconds"),
                "last_seen": now.isoformat(timespec="seconds"),
                "first_price": price,
                "last_price": price,
                "first_vol": vol,
                "last_vol": vol,
                "vol_ratio_max": vol_ratio,
            }
            log.info(
                "Кандидат сигнала: %s (дно %.0f%% от ATH, объём %.1f%% капы)",
                cid, ath_change, vol_ratio * 100,
            )
            continue

        entry["last_seen"] = now.isoformat(timespec="seconds")
        entry["last_price"] = price
        entry["last_vol"] = vol
        entry["vol_ratio_max"] = max(entry.get("vol_ratio_max", 0), vol_ratio)
        first_dt = _parse(entry["first_seen"])
        days = (now - first_dt).days if first_dt else 0

        # объём затух — наблюдение обнуляем (отсчёт заново)
        if vol < entry["first_vol"] * config.SIGNAL_VOL_KEEP:
            if days >= config.SIGNAL_MIN_DAYS:
                entry["first_seen"] = now.isoformat(timespec="seconds")
                entry["first_price"] = price
                entry["first_vol"] = vol
                entry["vol_ratio_max"] = vol_ratio
            continue
        # цена продолжает падать ниже точки входа наблюдения — не наш сценарий
        if price < entry["first_price"] * 0.9:
            cands.pop(cid, None)
            continue

        if days >= config.SIGNAL_MIN_DAYS:
            eligible.append((cid, coin, entry, days))

    if eligible:
        fng_q = fear_greed()
        frows = {}
        try:
            fr = binance._funding_binance() or []
            frows = {r[0]: r[1] for r in fr if r and r[0]}
        except Exception as e:
            log.warning("Фандинг для скоринга недоступен: %s", e.__class__.__name__)
        scored = []
        for cid, coin, entry, days in eligible:
            ms, mnote = _magnet_score(st, entry.get("symbol") or "", coin.get("current_price") or 0, data.get("btc_price") or 0)
            fs, fnote = _funding_score(entry.get("symbol") or "", frows)
            vs, vnote = _voldrift_score(coin, entry)
            cf, cnote = _percoin_factor(st, cid)
            scored.append((round(_qscore(coin, entry, fng_q, ms, fs, vs) * cf, 3), cid, coin, entry, days, mnote, fnote, cnote, vnote))
        scored.sort(key=lambda r: r[0], reverse=True)
        opened_n = 0
        min_score = _learn_min_score(st)
        for score, cid, coin, entry, days, mnote, fnote, cnote, vnote in scored:
            if opened_n >= config.SIGNAL_MAX_NEW_PER_RUN or len(opens) >= config.SIGNAL_MAX_OPEN:
                break
            if score < min_score:
                first_dt = _parse(entry["first_seen"])
                if first_dt and (now - first_dt).days >= config.SIGNAL_OBSERVE_MAX:
                    fp = entry.get("first_price") or 0
                    lp = coin.get("current_price") or entry.get("last_price") or 0
                    st.setdefault("signals_rej", []).append({
                        "cid": cid, "name": entry["name"], "symbol": entry["symbol"],
                        "qscore": score, "first_price": fp,
                        "dropped": now.isoformat(timespec="seconds"),
                        "change_at_drop": round((lp / fp - 1) * 100, 2) if fp > 0 and lp > 0 else None,
                    })
                    cands.pop(cid, None)
                    log.info("Кандидат отсеян по качеству: %s (score %.2f)", cid, score)
                continue
            sig = {
                "name": entry["name"],
                "symbol": entry["symbol"],
                "opened": now.isoformat(timespec="seconds"),
                "entry_price": coin.get("current_price") or entry["last_price"],
                "ath_change": coin.get("ath_change_percentage") or 0,
                "vol_ratio": entry.get("vol_ratio_max") or 0,
                "observe_days": days,
                "qscore": score,
                "mag_note": mnote,
                "fund_note": fnote,
                "coin_note": cnote,
                "vol_note": vnote,
                "notified": [],
                "max_change": 0.0,
                "dd_notified": False,
            }
            opens[cid] = sig
            cands.pop(cid, None)
            chart_ids.append(cid)
            new_signals.append(sig)
            opened_n += 1
            log.info("Сигнал открыт: %s (качество %.2f, копилось %s дн.)", cid, score, days)
    if not new_signals:
        return None, None
    btc_change = None
    for coin in data.get("all_coins") or []:
        if coin.get("id") == "bitcoin":
            btc_change = coin.get("price_change_percentage_24h")
    fng = fear_greed()

    msg = "🎯 НОВЫЕ СИГНАЛЫ — монета на дне, объёмы копились 🎯\n\n"
    for s in new_signals:
        msg += f"🪙 {s['name']} ({s['symbol']})\n"
        msg += f"Цена сигнала: {market.format_price(s['entry_price'])}\n"
        msg += f"На дне: {s['ath_change']:.0f}% от ATH\n"
        msg += f"Объём: {s['vol_ratio'] * 100:.1f}% капитализации, копился {s['observe_days']} дн.\n"
        msg += "Возможная аккумуляция китами на дне.\n"
        msg += f"Качество отбора: {s['qscore']:.2f}/1.0 (порог {_learn_min_score(st):.2f}).\n"
        hints = [x for x in (s.get("mag_note"), s.get("fund_note"), s.get("coin_note"), s.get("vol_note")) if x]
        if hints:
            msg += "Подсказки: " + ", ".join(hints) + ".\n"
        ctx = []
        if fng:
            ctx.append(f"настроение рынка: {LABEL_RU.get(fng[1], fng[1])} {fng[0]}/100")
        if btc_change is not None:
            sign = "+" if btc_change >= 0 else ""
            ctx.append(f"BTC за 24ч: {sign}{btc_change:.1f}%")
            if btc_change <= -5:
                msg += "⚠️ Контекст: BTC падает — алт-сигнал шумный, объёмы могут быть паникой, а не аккумуляцией. Размер позиции решай осторожно.\n"
        if ctx:
            msg += "Контекст: " + ", ".join(ctx) + ".\n"
        msg += "\n"
        msg += "Дальше слежу сам: +10% — подтверждение, +25% и выше — пора прикидывать фиксацию, "
        msg += "-20% — предупреждение о риске.\n\n"
    msg = msg.rstrip("\n") + "\n" + DISCLAIMER
    chart_targets = [
        {"id": cid, "name": s["name"], "symbol": s["symbol"], "entry_price": s["entry_price"]}
        for cid, s in zip(chart_ids, new_signals)
    ]
    return msg, chart_targets


def _fetch_prices(ids):
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ",".join(ids[:120]), "vs_currencies": "usd"},
            timeout=20,
        )
        raw = r.json() or {}
        return {cid: (row.get("usd") or 0) for cid, row in raw.items()}
    except Exception as e:
        log.error("Ошибка цен для отслеживания: %s", e)
        return {}


def track_signals(st, data=None):
    """Слежение за открытыми сигналами: подтверждения, профит, риски, откат от пика.

    Сообщение появляется только при пересечении нового уровня — без спама.
    """
    opens = st.setdefault("open_signals", {})
    if not opens:
        return None
    prices = {}
    if data and data.get("all_coins"):
        prices = {c["id"]: (c.get("current_price") or 0) for c in data["all_coins"]}
    missing = [cid for cid in opens if not prices.get(cid)]
    if missing:
        prices.update(_fetch_prices(missing))

    now = _now()
    lines = []
    close_out = []
    for cid in list(opens):
        s = opens[cid]
        if not isinstance(s, dict):
            continue
        entry = s.get("entry_price") or 0
        price = prices.get(cid, 0)
        if entry <= 0 or not price:
            # v19.14.15: бессмертные сигналы. Цена может пропасть навсегда (монету
            # сняли с торгов, сменился id) — раньше такие висели вечно. Ждём срока
            # и закрываем по последнему известному максимуму.
            od0 = _parse(s.get("opened"))
            d0 = (now - od0).days if od0 else None
            if d0 is not None and d0 >= config.SIGNAL_MAX_AGE_DAYS:
                mx0 = float(s.get("max_change") or 0.0)
                rec = _close(st, cid, mx0, "авто-закрытие по сроку (цена недоступна)")
                close_out.append((rec, "🗃 " + (s.get("name") or cid) +
                                  ": закрыл по сроку — цену с монеты уже не достать (сняли с торгов?), " +
                                  "итог по последнему известному максимуму " + f"{mx0:+.1f}" + "%."))
            continue
        change = (price - entry) / entry * 100
        opened_dt = _parse(s.get("opened"))
        days = (now - opened_dt).days if opened_dt else 0

        if days >= config.SIGNAL_MAX_AGE_DAYS:
            rec = _close(st, cid, change, "авто-закрытие по сроку")
            close_out.append((rec, f"🗃 {s.get('name', cid)}: сигнал закрыт по сроку ({config.SIGNAL_MAX_AGE_DAYS} дн.), итог {change:+.1f}%."))
            continue
        # Таймстоп: за N дней сигнал не дал первого подтверждения (+10%) —
        # закрываем автоматически и фиксируем исход в signals_log (0 = выключено).
        if config.SIGNAL_TIMESTOP_DAYS and days >= config.SIGNAL_TIMESTOP_DAYS and s.get("max_change", 0.0) < 10.0:
            rec = _close(st, cid, change, f"таймстоп: {config.SIGNAL_TIMESTOP_DAYS} дн. без +10%")
            close_out.append((rec, f"⌛ {s.get('name', cid)}: закрыт по таймстопу — {config.SIGNAL_TIMESTOP_DAYS} дн. без подтверждения (+10%), итог {change:+.1f}%."))
            continue
        # Стоп-лосс: идея не отыграла — не тащим труп в портфеле.
        if change <= config.SIGNAL_STOPLOSS_PCT:
            rec = _close(st, cid, change, f"стоп {config.SIGNAL_STOPLOSS_PCT:.0f}%")
            close_out.append((rec, f"🛑 {s.get('name', cid)} ({s.get('symbol', '?')}): стоп-лосс на {change:+.1f}% — закрыт."))
            continue
        # Фиксация профита: пик взят и отдача от пика велика — закрываем в плюс.
        mx_tp = s.get("max_change", 0.0)
        if mx_tp >= config.SIGNAL_TP_PEAK and change <= mx_tp - config.SIGNAL_TP_GIVEBACK:
            rec = _close(st, cid, change, f"фиксация: пик +{mx_tp:.1f}%, откат до {change:+.1f}%")
            close_out.append((rec, f"💰 {s.get('name', cid)} ({s.get('symbol', '?')}): пик был +{mx_tp:.1f}%, откат до {change:+.1f}% — закрыт."))
            continue

        s["max_change"] = max(s.get("max_change", 0.0), change)
        notified = s.setdefault("notified", [])
        notes = []
        for lvl in config.SIGNAL_PROFIT_LEVELS:
            if change >= lvl and lvl not in notified:
                notified.append(lvl)
                if lvl >= 25:
                    notes.append(f"💰 +{lvl}%: разумно зафиксировать часть профита.")
                else:
                    notes.append(f"🔥 Подтверждение: +{lvl}% от точки сигнала.")
        for lvl in config.SIGNAL_RISK_LEVELS:
            if change <= lvl and lvl not in notified:
                notified.append(lvl)
                if lvl <= -20:
                    notes.append(f"🛡 {lvl:.0f}%: риск растёт — стоит рассмотреть выход или хедж.")
                else:
                    notes.append(f"⚠️ Слабеет: {lvl:.0f}% от точки сигнала — пересмотри идею.")
        mx = s.get("max_change", 0.0)
        if mx >= 15 and change < mx - 10 and not s.get("dd_notified"):
            s["dd_notified"] = True
            notes.append(f"📉 Откат с максимума сигнала ({mx:.1f}%): пик пройден, фиксация уместна.")
        if notes:
            lines.append(
                f"📌 {s.get('name', cid)} ({s.get('symbol', '?')}): {change:+.1f}% от сигнала "
                f"за {days} дн. ({market.format_price(entry)} → {market.format_price(price)}).\n"
                + "\n".join(notes)
            )
    if close_out:
        if len(close_out) > 6:
            recs = [r for r, _ in close_out]
            pluses = [r for r in recs if r["final_change"] > 0]
            minuses = [r for r in recs if r["final_change"] < 0]
            flat = len(recs) - len(pluses) - len(minuses)
            parts_b = [f"📦 Закрыто {len(recs)} сигналов:"]
            if pluses:
                pb = max(pluses, key=lambda r: r["final_change"])
                parts_b.append(f"в плюс {len(pluses)} — лучший {pb['name']} {pb['final_change']:+.1f}%")
            if minuses:
                pw = min(minuses, key=lambda r: r["final_change"])
                parts_b.append(f"в минус {len(minuses)} — худший {pw['name']} {pw['final_change']:+.1f}%")
            if flat:
                parts_b.append(f"в ноль {flat}")
            lines.append("\n".join(parts_b) + "\nИстория в журнале сигналов, статистика копится честно.")
        else:
            for _, line in close_out:
                lines.append(line)
    if not lines:
        return None
    return "🔔 Обновление открытых сигналов:\n\n" + "\n\n".join(lines) + DISCLAIMER


def _close(st, cid, change, reason):
    opens = st.setdefault("open_signals", {})
    s = opens.pop(cid, None)
    if not s:
        return None
    record = {
        "name": s.get("name", cid),
        "symbol": s.get("symbol", "?"),
        "opened": s.get("opened"),
        "closed": _now().isoformat(timespec="seconds"),
        "entry_price": s.get("entry_price"),
        "final_change": round(change, 2),
        "max_change": round((s.get("max_change") or 0.0), 2),
        "qscore": s.get("qscore"),
        "reason": reason,
    }
    st.setdefault("signals_cooldown", {})[cid] = _now().isoformat(timespec="seconds")
    pc = st.setdefault("signals_percoin", {}).setdefault(cid, {"w": 0, "l": 0})
    if (record.get("final_change") or 0) > 0:
        pc["w"] = pc.get("w", 0) + 1
    else:
        pc["l"] = pc.get("l", 0) + 1
    st.setdefault("signals_log", []).append(record)
    _learn_update(st, [record])
    return record


def close_signal_command(st, full_text):
    """Обработка команды /закрыть ТИКЕР."""
    parts = (full_text or "").split()
    if len(parts) < 2:
        return "Укажи тикер, например: /закрыть BTC. Список открытых: /сигналы"
    opens = st.get("open_signals") or {}
    tick = parts[1].upper().lstrip("/")
    target = None
    for cid, s in opens.items():
        if (s.get("symbol") or "").upper() == tick or (s.get("name") or "").lower() == tick.lower():
            target = cid
            break
    if not target:
        return f"Открытого сигнала по {tick} нет. Открытые сигналы: /сигналы"
    s = opens[target]
    entry = s.get("entry_price") or 0
    price_map = _fetch_prices([target])
    price = price_map.get(target, 0)
    if not entry or not price:
        return f"Не удалось получить цену {tick} — попробуй позже."
    change = (price - entry) / entry * 100
    rec = _close(st, target, change, "закрыто командой")
    return (
        f"✅ Сигнал {rec['name']} ({rec['symbol']}) закрыт.\n"
        f"Вход: {market.format_price(entry)}, выход: {market.format_price(price)}.\n"
        f"Итог: {change:+.1f}%. Память бота пополнилась."
    ) + DISCLAIMER


def signals_report(st, data=None):
    """Для команды /сигналы: только значимое. Мелкие качели не мусорим —
    если все в боку, говорим об этом одной строкой."""
    opens = st.get("open_signals") or {}
    closed_log = st.get("signals_log") or []
    if not opens and not closed_log:
        return (
            "📭 Открытых сигналов нет, история пуста.\n"
            "Слежу за монетами на дне с копящимися объёмами — как только горизонт наберётся, пришлю сигнал."
        )
    prices = {}
    if opens:
        if data and data.get("all_coins"):
            prices = {c["id"]: (c.get("current_price") or 0) for c in data["all_coins"]}
        missing = [cid for cid in opens if not prices.get(cid)]
        if missing:
            prices.update(_fetch_prices(missing))
    now = _now()
    rows = []
    for cid, s in opens.items():
        entry = s.get("entry_price") or 0
        price = prices.get(cid, 0)
        change = (price - entry) / entry * 100 if entry and price else 0.0
        opened_dt = _parse(s.get("opened"))
        days = (now - opened_dt).days if opened_dt else 0
        rows.append((s, change, days))
    rows.sort(key=lambda r: abs(r[1]), reverse=True)

    MIN_MOVE = 2.0  # % — ниже уже не новость
    hot = [r for r in rows if abs(r[1]) >= MIN_MOVE or abs(r[0].get("max_change") or 0) >= 5.0]

    def _when(days):
        if days <= 0:
            return "с открытием сегодня"
        return f"в позиции {days} дн."

    def _state_line(s, change):
        notified = [l for l in (s.get("notified") or [])]
        if notified:
            lvl = notified[-1]
            return f"уровень {'+' if lvl > 0 else ''}{lvl}% уже взят"
        if change <= -3:
            return "проседает глубже плана — следим"
        if change < -MIN_MOVE:
            return "в минусе, копим выдержку"
        if abs(s.get("max_change") or 0) >= 5:
            return "уже топтал +5% — жадничать не надо"
        return "неспешно копит силу"

    lines = []
    if hot:
        lines.append(f"📋 Сигналы ({len(rows)} в работе):\n")
        for s, change, days in hot:
            lines.append(
                f"• {s.get('name', '?')} ({s.get('symbol', '?')}): {change:+.1f}% "
                f"{_when(days)} — {_state_line(s, change)}"
            )
        quiet = len(rows) - len(hot)
        if quiet:
            lines.append(f"\nЕщё {quiet} тихо сидят в копилке — не дёргаемся, копят силу.")
    else:
        lines.append(f"📋 Сигналы тихие: {len(rows)} монет у дна и никто не дёргается.")
        lines.append("Мелкие качели не новость — ждём настоящий ход.")

    msg = "\n".join(lines) + "\n\n"
    fng = fear_greed()
    if fng:
        msg += f"🧭 Настроение рынка: {LABEL_RU.get(fng[1], fng[1])} {fng[0]}/100\n\n"
    if closed_log:
        changes = [c.get("final_change", 0) for c in closed_log]
        wins = sum(1 for c in changes if c > 0)
        avg = sum(changes) / len(changes)
        msg += f"📚 Закрыто: {len(closed_log)}, прибыльных: {wins}, средний: {avg:+.1f}%\n\n"
        msg += "Последние закрытия:\n"
        for c in closed_log[-5:]:
            opened = (c.get("opened") or "?")[:10]
            msg += f"• {c['name']} ({c['symbol']}): {c['final_change']:+.1f}% (закрыт {opened}, {c.get('reason', '')})\n"
    return msg.rstrip() + DISCLAIMER



def signals_task(st, data):
    """Задача signals для ручного запуска. Возвращает (текст, chart_targets)."""
    parts = []
    chart_targets = None
    track = track_signals(st, data)
    if track:
        parts.append(track)
    scan_msg, scan_charts = scan_candidates(st, data)
    if scan_charts:
        chart_targets = scan_charts
    if scan_msg:
        parts.append(scan_msg)
    if not parts:
        parts.append(signals_report(st, data))
    return "\n\n".join(parts), chart_targets


# v16.2: карточка сигнальной сводки — PIL, тёмный стиль (как прогноз-карточка)
_SC_BG, _SC_PANEL, _SC_BORDER, _SC_LINE = "#0b0e13", "#141821", "#2a2f36", "#1c2128"
_SC_TXT, _SC_MUT, _SC_DIM, _SC_ACC = "#f5f5f7", "#9ba1a6", "#6e7681", "#e3b341"
_SC_UP, _SC_DOWN = "#3fb950", "#f85149"


def signals_card_png(st):
    """PNG сводки сигналов или None (при сбое — молча, без фото)."""
    try:
        cands = st.get("signals_candidates") or {}
        opens = st.get("open_signals") or {}
        if not cands and not opens:
            return None
        import io
        import os
        import matplotlib
        from PIL import Image, ImageDraw, ImageFont
        fdir = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf")
        f_tag = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 27)
        f_date = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 25)
        f_big = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 62)
        f_sub = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 24)
        f_name = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 28)
        f_note = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 23)
        f_val = ImageFont.truetype(os.path.join(fdir, "DejaVuSans-Bold.ttf"), 26)
        f_foot = ImageFont.truetype(os.path.join(fdir, "DejaVuSans.ttf"), 24)
        now = datetime.now(timezone.utc)
        def _dt(s):
            try:
                return datetime.fromisoformat(s)
            except Exception:
                return None
        top_r = max([float(e.get("vol_ratio_max") or 0) for e in cands.values()] or [0])
        sub = "кандидатов {0} · открытых {1} · топ объём ×{2:.1f}% капы".format(len(cands), len(opens), top_r * 100)
        if not opens:
            sub = "кандидатов {0} · топ объём ×{1:.1f}% капы".format(len(cands), top_r * 100)
        rows = []
        for c in sorted(cands.values(), key=lambda e: -float(e.get("vol_ratio_max") or 0)):
            if len(rows) >= 5:
                break
            try:
                r = float(c.get("vol_ratio_max") or 0)
            except Exception:
                r = 0.0
            fd, ld = _dt(c.get("first_seen") or ""), _dt(c.get("last_seen") or "")
            days = max(int(((ld - fd).total_seconds() + 86399) // 86400), 0) if fd and ld else 0
            days_s = (str(days) + " дн.") if days else "<1 дн."
            try:
                fp = float(c.get("first_price") or 0)
                chg = (float(c.get("last_price") or 0) / fp - 1) * 100 if fp > 0 else 0.0
            except Exception:
                chg = 0.0
            name_s = c.get("name") or "?"
            if len(name_s) > 20:
                name_s = name_s[:20].rstrip() + "…"
            rows.append({"title": (c.get("symbol") or "?") + " · " + name_s,
                         "note": "объём {0:.1f}% капы · {1} · цена {2:+.1f}%".format(r * 100, days_s, chg),
                         "chip": "▲ " + "{0:.1f}% КАПЫ".format(r * 100),
                         "col": _SC_UP if r * 100 >= 15 else _SC_DIM})
        if len(rows) < 3:
            for c in opens.values():
                if len(rows) >= 5:
                    break
                fd = _dt(c.get("opened") or "")
                days = max(int(((now - fd).total_seconds() + 86399) // 86400), 0) if fd else 0
                days_s = (str(days) + " дн.") if days else "<1 дн."
                try:
                    mc = float(c.get("max_change") or 0)
                except Exception:
                    mc = 0.0
                try:
                    ep = float(c.get("entry_price") or 0)
                    entry = ("{0:.4g}".format(ep) + "$") if ep > 0 else "?"
                except Exception:
                    entry = "?"
                name_s = c.get("name") or "?"
                if len(name_s) > 20:
                    name_s = name_s[:20].rstrip() + "…"
                rows.append({"title": (c.get("symbol") or "?") + " · " + name_s,
                             "note": "вход " + entry + " · максимум " + "{0:+.1f}%".format(mc) + " · " + days_s,
                             "chip": ("▲" if mc > 0 else ("▼" if mc < 0 else "·")) + " " + "{0:+.1f}%".format(mc),
                             "col": _SC_UP if mc > 0.01 else (_SC_DOWN if mc < -0.01 else _SC_DIM)})
        if not rows:
            return None
        M, W = 64, 1080
        row_h, hero_h = 76, 186
        H = 118 + 20 + hero_h + 18 + len(rows) * row_h + 112
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(bg).rounded_rectangle([0, 0, W, H], radius=36, fill=_SC_BG)
        img.alpha_composite(bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=36, outline=_SC_BORDER, width=2)
        d.ellipse([M, 46, M + 15, 61], fill=_SC_ACC)
        d.text((M + 28, 40), "СИГНАЛЬНАЯ СВОДКА", font=f_tag, fill=_SC_ACC)
        date_s = now.date().isoformat()
        d.text((W - M - d.textlength(date_s, font=f_date), 42), date_s, font=f_date, fill=_SC_DIM)
        d.line([M, 104, W - M, 104], fill=_SC_LINE, width=2)
        y0 = 122
        d.rounded_rectangle([M, y0, W - M, y0 + hero_h], radius=20, fill=_SC_PANEL, outline=_SC_BORDER, width=1)
        big = str(len(opens)) + " В РАБОТЕ" if opens else "СКАНЕР ОБЪЁМА"
        bcol = _SC_UP if opens else _SC_ACC
        d.text((M + 32, y0 + 24), big, font=f_big, fill=bcol)
        d.text((M + 32, y0 + 118), sub, font=f_sub, fill=_SC_MUT)
        y = y0 + hero_h + 18
        for row in rows:
            d.rounded_rectangle([M, y, W - M, y + row_h - 8], radius=16, fill=_SC_PANEL, outline=_SC_BORDER, width=1)
            chip_s = row["chip"]
            cw2 = d.textlength(chip_s, font=f_val) + 30
            d.rounded_rectangle([W - M - 24 - cw2, y + 16, W - M - 24, y + 60], radius=14, outline=row["col"], width=2)
            d.text((W - M - 24 - cw2 + 15, y + 22), chip_s, font=f_val, fill=row["col"])
            title_s = row["title"]
            max_w = (W - M - 24 - cw2 - 16) - (M + 28)
            while d.textlength(title_s, font=f_name) > max_w and len(title_s) > 3:
                title_s = title_s[:-1]
            if title_s != row["title"]:
                title_s += "…"
            d.text((M + 28, y + 11), title_s, font=f_name, fill=_SC_TXT)
            note_s = row["note"]
            while d.textlength(note_s, font=f_note) > max_w and len(note_s) > 3:
                note_s = note_s[:-1]
            if note_s != row["note"]:
                note_s += "…"
            d.text((M + 28, y + 40), note_s, font=f_note, fill=_SC_MUT)
            y += row_h
        fy = H - 74
        d.line([M, fy - 16, W - M, fy - 16], fill=_SC_LINE, width=2)
        foot_l = "КРИПТОАСИСТ · сигналы не команда на вход"
        d.text((M, fy), foot_l, font=f_foot, fill=_SC_DIM)
        foot_r = "НЕ КОПИРУЙ ВСЛЕПУЮ"
        xr = W - M - d.textlength(foot_r, font=f_foot)
        if xr > M + d.textlength(foot_l, font=f_foot) + 40:
            d.text((xr, fy), foot_r, font=f_foot, fill=_SC_DIM)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log.error("signals card: %s: %s", e.__class__.__name__, e)
        return None


def stats_block(st):
    """Честная сводка сигналов за 30 дней (методология: проценты только с 20 закрытий)."""
    opens = len(st.get("open_signals") or {})
    log_ = st.get("signals_log") or []
    cutoff = (_now() - timedelta(days=30)).isoformat(timespec="seconds")
    closed = [r for r in log_ if (r.get("closed") or "") >= cutoff]
    n = len(closed)
    if opens == 0 and n == 0:
        return None
    if n < 20:
        base = ("📊 Сигналы 30 дней: открыто %d, закрыто %d — копим честную статистику, "
                "проценты покажу с 20 закрытий." % (opens, n))
        q = quality_line(st)
        return base + ("\n" + q if q else "")
    wins = [r.get("final_change", 0) for r in closed if r.get("final_change", 0) > 0]
    losses = [r.get("final_change", 0) for r in closed if r.get("final_change", 0) < 0]
    flat = n - len(wins) - len(losses)
    wr = len(wins) / n * 100.0
    tail = ""
    if wins:
        tail += ", средний плюс +%.0f%%" % (sum(wins) / len(wins))
    if losses:
        tail += ", средний минус −%.0f%%" % (abs(sum(losses) / len(losses)))
    if flat:
        tail += ", в ноль %d" % flat
    base = "📊 Сигналы 30 дней: открыто %d, закрыто %d. Winrate %.0f%% (n=%d)%s." % (opens, n, wr, n, tail)
    q = quality_line(st)
    return base + ("\n" + q if q else "")
