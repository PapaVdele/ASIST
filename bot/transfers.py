
import logging
import random
from datetime import datetime, timedelta, timezone, date

import requests

from . import config

log = logging.getLogger(__name__)

MIN_VALUE_USD = 1_000_000

# v19.14: спот-радар — работает поверх известных кошельков: ловит ВСЕ крупные
# BTC-переводы в свежих блоках, включая неизвестных китов (см. spot_whale_scan).



def _btc_time_bc(tx):
    """Время транзакции BlockCypher (ISO или ts) -> datetime utc, иначе None."""
    recv = tx.get("received") or ""
    try:
        if isinstance(recv, str) and recv:
            return datetime.fromisoformat(recv.replace("Z", "+00:00"))
    except Exception:
        pass
    try:
        if isinstance(recv, (int, float)):
            return datetime.fromtimestamp(recv, tz=timezone.utc)
    except Exception:
        pass
    return None


def _btc_balance(address):
    """Баланс BTC-адреса: BlockCypher, при сбое mempool.space. None, если оба молчат."""
    try:
        resp = requests.get(f"https://api.blockcypher.com/v1/btc/main/addrs/{address}/balance", timeout=30)
        data = resp.json()
        if data.get("balance") is not None:
            return data["balance"] / 10**8
    except Exception as e:
        log.warning("BlockCypher баланс %s: %s: %s", address, e.__class__.__name__, e)
    try:
        resp = requests.get(f"https://mempool.space/api/address/{address}", timeout=30)
        data = resp.json()
        cs = data.get("chain_stats") or {}
        return (cs.get("funded_txo_sum", 0) - cs.get("spent_txo_sum", 0)) / 10**8
    except Exception as e:
        log.warning("mempool.space баланс %s: %s: %s", address, e.__class__.__name__, e)
    return None


def _btc_txs(address, limit=20):
    """Последние транзакции BTC-адреса: BlockCypher, при сбое mempool.space.

    Возвращает кортежи (tx_hash, время_utc, btc_на_адрес, выход_с_адреса).
    """
    try:
        resp = requests.get(f"https://api.blockcypher.com/v1/btc/main/addrs/{address}",
                            params={"limit": limit}, timeout=30)
        data = resp.json()
        out = []
        for tx in data.get("txs") or []:
            try:
                my_outputs = [o for o in tx.get("outputs", [])
                              if o.get("addresses") and address in o["addresses"]]
                value_btc = sum(o["value"] for o in my_outputs) / 10**8
                inputs = tx.get("inputs", [])
                first_input = inputs[0]["addresses"][0] if inputs and inputs[0].get("addresses") else ""
                out.append((tx.get("hash"), _btc_time_bc(tx), value_btc, first_input == address))
            except Exception:
                continue
        if out:
            return out
    except Exception as e:
        log.warning("BlockCypher txs %s: %s: %s", address, e.__class__.__name__, e)
    try:
        resp = requests.get(f"https://mempool.space/api/address/{address}/txs", timeout=30)
        txs = resp.json()
        out = []
        for tx in (txs or [])[:limit]:
            try:
                if not (tx.get("status") or {}).get("confirmed"):
                    continue
                my_outputs = [o.get("value") or 0 for o in tx.get("vout", [])
                              if (o.get("scriptpubkey_address") or "") == address]
                value_btc = sum(my_outputs) / 10**8
                vins = tx.get("vin") or []
                first_input = (vins[0].get("prevout") or {}).get("scriptpubkey_address") or "" if vins else ""
                tx_time = datetime.fromtimestamp(int(tx["status"]["block_time"]), tz=timezone.utc)
                out.append((tx.get("txid"), tx_time, value_btc, first_input == address))
            except Exception:
                continue
        return out
    except Exception as e:
        log.warning("mempool.space txs %s: %s: %s", address, e.__class__.__name__, e)
    return []


def get_large_transfers(st, eth_price, btc_price, start_time=None):
    alerts = []
    checked = st.setdefault("checked_txs", {})
    balances = st.setdefault("balances", {})
    now_utc = datetime.now(timezone.utc)
    for address, info in config.KNOWN_ADDRESSES.items():
        name, asset = info["name"], info["asset"]
        if asset == "ETH":
            if not config.ETHERSCAN_API_KEY:
                continue
            params = {
                "module": "account",
                "action": "txlist",
                "address": address,
                "sort": "desc",
                "apikey": config.ETHERSCAN_API_KEY,
                "page": 1,
                "offset": 20,
            }
            try:
                resp = requests.get("https://api.etherscan.io/api", params=params, timeout=30)
                data = resp.json()
                if data.get("status") != "1":
                    log.error("Ошибка Etherscan для %s: %s", name, data.get("message"))
                    continue
                for tx in data.get("result", []):
                    tx_hash = tx.get("hash")
                    if not tx_hash or tx_hash in checked:
                        continue
                    try:
                        tx_time = datetime.fromtimestamp(int(tx["timeStamp"]), tz=timezone.utc)
                    except Exception:
                        continue
                    if start_time and tx_time < start_time:
                        continue
                    value_eth = int(tx.get("value") or 0) / 10**18
                    value_usd = value_eth * eth_price
                    if value_usd >= MIN_VALUE_USD:
                        direction = "ВЫВОД" if (tx.get("from") or "").lower() == address.lower() else "ДЕПОЗИТ"
                        alerts.append(
                            f"🐋 {direction} {name}: {_amt(value_eth)} ETH (${value_usd:,.0f})\n"
                            + random.choice(config.tx_phrases)
                            + f"\n      · \x01https://etherscan.io/tx/{tx_hash}|tx {tx_hash[:8]}…\x02"
                        )
                        checked[tx_hash] = now_utc.isoformat(timespec="seconds")
            except Exception as e:
                log.error("Ошибка Etherscan для %s: %s", name, e)
        elif asset == "BTC":
            try:
                first_seen = address not in balances
                balance = _btc_balance(address)
                if balance is None:
                    log.error("Нет BTC-источников для %s", name)
                    continue
                last_bal = (balances.get(address) or {}).get("balance", 0)
                change = balance - last_bal
                balances[address] = {"balance": balance, "asset": "BTC"}
                if first_seen:
                    # новый кошелёк — фиксируем базу и молча помечаем свежие хэши,
                    # чтобы следующий скан не выстрелил всей историей
                    for tx_hash, _tt, _v, _o in _btc_txs(address):
                        if tx_hash:
                            checked[tx_hash] = now_utc.isoformat(timespec="seconds")
                    continue
                for tx_hash, tx_time, value_btc, is_out in _btc_txs(address):
                    if not tx_hash or tx_hash in checked:
                        continue
                    if start_time and tx_time and tx_time < start_time:
                        continue
                    value_usd = value_btc * btc_price
                    if value_usd >= MIN_VALUE_USD:
                        direction = "ВЫВОД" if is_out else "ДЕПОЗИТ"
                        alerts.append(
                            f"🐋 {direction} {name}: {_amt(value_btc)} BTC (${value_usd:,.0f})\n"
                            + random.choice(config.tx_phrases)
                            + f"\n      · \x01https://blockchair.com/bitcoin/transaction/{tx_hash}|tx {tx_hash[:8]}…\x02"
                        )
                        checked[tx_hash] = now_utc.isoformat(timespec="seconds")
            except Exception as e:
                log.error("Ошибка BTC-источников для %s: %s", name, e)
    return alerts


def wallet_balances_report(st, eth_price, btc_price):
    """Кошельки в стиле «спит = молчит»: нули и пустышки в пост не выходят.
    Показываем только живые балансы; изменения — только когда они есть."""
    balances = st.setdefault("balances", {})
    lines = []
    for address, info in config.KNOWN_ADDRESSES.items():
        name, asset = info["name"], info["asset"]
        if asset == "ETH":
            if not config.ETHERSCAN_API_KEY:
                log.info("ETHERSCAN_API_KEY не задан — ETH-кошельки пропущены")
                continue
            params = {
                "module": "account",
                "action": "balance",
                "address": address,
                "tag": "latest",
                "apikey": config.ETHERSCAN_API_KEY,
            }
            try:
                resp = requests.get("https://api.etherscan.io/api", params=params, timeout=30)
                data = resp.json()
                if data.get("status") != "1":
                    log.error("Ошибка Etherscan для %s: %s", name, data.get("message"))
                    continue
                balance_eth = int(data["result"]) / 10**18
                last_bal = (balances.get(address) or {}).get("balance", 0)
                change = balance_eth - last_bal
                if balance_eth * eth_price < 1_000_000 or abs(change) < 1e-6:
                    continue  # пустышки и «без изменений» — молчим
                tail = f", {'копили' if change > 0 else 'тратили'} {abs(change):.2f} ETH"
                lines.append(
                    f"🏦 {name}: {balance_eth:.2f} ETH (${balance_eth * eth_price:,.0f}){tail}"
                )
                balances[address] = {"balance": balance_eth, "asset": "ETH"}
            except Exception as e:
                log.error("Ошибка баланса ETH для %s: %s", name, e)
        elif asset == "BTC":
            try:
                balance_btc = _btc_balance(address)
                if balance_btc is None:
                    log.error("Нет BTC-баланса для %s", name)
                    continue
                if address not in balances:
                    balances[address] = {"balance": balance_btc, "asset": "BTC"}
                    continue  # первичная фиксация — без строки «копили всё»
                last_bal = (balances.get(address) or {}).get("balance", 0)
                change = balance_btc - last_bal
                if balance_btc * btc_price < 1_000_000 or abs(change) < 1e-8:
                    continue  # пустышки и «без изменений» — молчим
                tail = f", {'копили' if change > 0 else 'тратили'} {abs(change):.2f} BTC"
                lines.append(
                    f"🏦 {name}: {balance_btc:.2f} BTC (${balance_btc * btc_price:,.0f}){tail}"
                )
                balances[address] = {"balance": balance_btc, "asset": "BTC"}
            except Exception as e:
                log.error("Ошибка баланса BTC для %s: %s", name, e)
    if not lines:
        return None  # спит — молчит
    return "😴 Кошельки:\n" + "\n".join(lines)


_SPOT_GIANT_BTC = 1000 * 10**8  # 1000 BTC — одиночный перегон-гигант остаётся новостью даже без бирж
_SPOT_GIANT_ETH = 1000  # 1000 ETH


def _amt(v):
    """Стиль: суммы без хвостовых нулей и с разделителями — 850 BTC, 1,131.5 BTC, 0.85 BTC."""
    s = f"{v:,.2f}".rstrip("0").rstrip(".")
    return s or "0"



def _wake_note(st, names):
    """v19.14.16: спящий кит ожил — известный адрес шевельнулся после долгой тишины."""
    now = datetime.now(timezone.utc).date()
    seen = st.setdefault("known_last_seen", {})
    woke = []
    for name in names:
        last = seen.get(name)
        seen[name] = now.isoformat()
        if not last:
            continue
        try:
            days = (now - date.fromisoformat(last)).days
        except Exception:
            continue
        if days >= config.SPOT_SLEEP_WAKE_DAYS:
            woke.append((name, days))
    return woke

def _wake_post(woke):
    """v19.14.16.1: строка про спящих китов (топ-3) или None."""
    if not woke:
        return None
    woke.sort(key=lambda x: -x[2])
    parts = ["%s — молчал %d дн." % (nm, dd) for nm, dd, _u in woke[:3]]
    return "🧊 Спящий кит ожил: " + "; ".join(parts)


def _xfer_word(n):
    """Грамматика: 1 перевод, 2 перевода, 5/11/104 переводов."""
    n %= 100
    if 11 <= n <= 14:
        return "переводов"
    n %= 10
    if n == 1:
        return "перевод"
    if 2 <= n <= 4:
        return "перевода"
    return "переводов"


def _spot_btc_scan(st, btc_price, record=True):
    """v19.14: спот-радар китов — все крупные BTC-переводы в свежих блоках.

    Спот-покупка внутри биржи снаружи не видна (ордербуки приватны), зато
    китский след в цепочке открыт каждому: перевод с биржевого хранилища
    (копят) или депозит на биржу (готовятся продавать). Сканируем последние
    блоки и ловим всё крупнее порога — независимо от того, знаем ли мы кошелёк.
    """
    if not btc_price:
        return None
    if record:
        seen = st.setdefault("spot_seen_txids", {})
    else:
        # команда /радар: смотрим, не отмечая txid — пост по расписанию ничего не потеряет
        seen = dict(st.get("spot_seen_txids") or {})
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    known = {a.lower(): info["name"] for a, info in config.KNOWN_ADDRESSES.items()
             if info.get("asset") == "BTC"}
    try:
        tip = requests.get("https://blockchain.info/latestblock", timeout=30).json()
        block_hash = tip.get("hash")
        if not block_hash:
            return None
    except Exception as e:
        log.warning("spot radar latestblock: %s: %s", e.__class__.__name__, e)
        return None
    big = []
    woke = []
    for _ in range(max(1, config.SPOT_SCAN_BLOCKS)):
        try:
            data = requests.get(f"https://blockchain.info/rawblock/{block_hash}", timeout=90).json()
        except Exception as e:
            log.warning("spot radar block %s: %s: %s", str(block_hash)[:12], e.__class__.__name__, e)
            break
        for tx in data.get("tx") or []:
            hsh = tx.get("hash")
            if not hsh or hsh in seen:
                continue
            total = sum((o.get("value") or 0) for o in (tx.get("out") or []))
            if total < config.SPOT_TX_MIN_BTC * 10**8:
                continue
            seen[hsh] = now_iso
            ins = [((i.get("prev_out") or {}).get("addr") or "") for i in (tx.get("inputs") or [])]
            outs = [(o.get("addr") or "") for o in (tx.get("out") or [])]
            in_names = sorted({known[a.lower()] for a in ins if a.lower() in known})
            out_names = sorted({known[a.lower()] for a in outs if a.lower() in known})
            for _nm, _dd in _wake_note(st, in_names + out_names):
                woke.append((_nm, _dd, total / 10**8))
            fin = next((a for a in ins if a), "").lower()
            tin = next((a for a in outs if a), "").lower()
            tags = st.setdefault("addr_tags", {})
            it = tags.get(fin)
            ot = tags.get(tin)
            in_tag = it["tag"] if it and it["n"] >= config.SPOT_TAG_MIN_N else None
            out_tag = ot["tag"] if ot and ot["n"] >= config.SPOT_TAG_MIN_N else None
            if out_names and not in_names:
                emoji, label = "🔴", "ввод на " + ", ".join(out_names) + " — готовятся продавать"
            elif in_names and not out_names:
                emoji, label = "🟢", "вывод с " + ", ".join(in_names) + " — копят"
            elif in_names and out_names:
                emoji, label = "🐳", "перегон " + ", ".join(in_names) + " → " + ", ".join(out_names)
            elif in_tag and out_tag and in_tag == out_tag:
                emoji, label = "🏛", "перегон внутри " + in_tag + " (узнали по соседям)"
            elif in_tag and out_tag:
                emoji, label = "🏛", "гонят из " + in_tag + " в " + out_tag
            elif in_tag or out_tag:
                if in_tag:
                    emoji, label = "🏛", "с " + in_tag + " ушло наружу — возможно, кит забрал"
                else:
                    emoji, label = "🏛", "в " + out_tag + " прилетело снаружи"
            else:
                emoji, label = "⛓", "по цепочке"
            sender_e = in_names[0] if in_names else in_tag
            recv_e = out_names[0] if out_names else out_tag
            if sender_e and tin and tin not in known:
                e = tags.get(tin)
                if e:
                    e["n"] += 1
                else:
                    tags[tin] = {"tag": sender_e, "n": 1}
            if recv_e and fin and fin not in known:
                e = tags.get(fin)
                if e:
                    e["n"] += 1
                else:
                    tags[fin] = {"tag": recv_e, "n": 1}
            if len(tags) > config.SPOT_ADDR_TAGS_MAX:
                st["addr_tags"] = dict(sorted(tags.items(), key=lambda kv: -kv[1]["n"])[:config.SPOT_ADDR_TAGS_MAX])
            big.append((total, emoji, label, hsh))
        block_hash = data.get("prev_block")
        if not block_hash:
            break
    if not big:
        if woke:  # спящий кит ожил — важнее «тишины на шуме», постим даже без движений бирж
            return _wake_post(woke)
        return None
    if record and len(seen) > 800:
        st["spot_seen_txids"] = dict(list(seen.items())[-500:])
    big.sort(reverse=True)
    agg = {"🟢": [0, 0.0], "🔴": [0, 0.0], "🐳": [0, 0.0], "⛓": [0, 0.0], "🏛": [0, 0.0]}
    for total, emoji, _label, _hsh in big:
        agg[emoji][0] += 1
        agg[emoji][1] += total / 10**8
    ex = [x for x in big if x[1] != "⛓"]
    if not ex:
        giant = [x for x in big if x[0] >= _SPOT_GIANT_BTC]
        if not giant:
            if woke:  # спящий кит ожил — важнее «тишины на шуме»
                return _wake_post(woke)
            return None  # одни внутренние перегоны бирж — тишина, шума не постим
        rows = sorted(giant, reverse=True)[:config.SPOT_TOP_ROWS]
    else:
        rows = ex[:config.SPOT_TOP_ROWS]
    out = ["🐋 Спот-радар китов (BTC, цепочка):"]
    if agg["🟢"][0]:
        out.append(f"  🟢 с бирж выведено {_amt(agg['🟢'][1])} BTC (${agg['🟢'][1] * btc_price:,.0f}, {agg['🟢'][0]} tx) — копят")
    if agg["🔴"][0]:
        out.append(f"  🔴 на биржи внесено {_amt(agg['🔴'][1])} BTC (${agg['🔴'][1] * btc_price:,.0f}, {agg['🔴'][0]} tx) — готовятся продавать")
    if agg["🐳"][0]:
        out.append(f"  🐳 перегон между известными адресами: {_amt(agg['🐳'][1])} BTC ({agg['🐳'][0]} tx)")
    if agg["🏛"][0]:
        out.append(f"  🏛 внутри бирж (распознали по соседям): {_amt(agg['🏛'][1])} BTC ({agg['🏛'][0]} tx)")
    if agg["⛓"][0]:
        out.append(f"  ⛓ по цепочке: {_amt(agg['⛓'][1])} BTC ({agg['⛓'][0]} tx) — обычно внутренние перегоны бирж")
    if rows:
        lines = []
        for total, emoji, label, hsh in rows:
            btc = total / 10**8
            lines.append(f"  {emoji} {_amt(btc)} BTC (${btc * btc_price:,.0f}) — {label} · \x01https://mempool.space/tx/{hsh}|tx {hsh[:8]}…\x02")
        out.append("\nКрупнейшие движения:\n" + "\n".join(lines))
    rest = len(big) - len(rows)
    if rows and rest > 0:  # хвост печатаем только если движения уже показаны — без дублей агрегата
        tot = (sum(x[0] for x in big) - sum(x[0] for x in rows)) / 10**8
        out.append(f"  + ещё {rest} {_xfer_word(rest)} на {_amt(tot)} BTC (${tot * btc_price:,.0f})")
    if woke:
        out.append(_wake_post(woke))
    return "\n".join(out)


def _spot_eth_scan(st, eth_price, record=True):
    """v19.14.1: спот-радар китов по ETH — крупные переводы в свежих блоках.

    Источник — eth.blockscout.com, публичный API без ключа. Логика та же:
    вывод с биржевого адреса (копят), ввод на биржу (готовятся продавать),
    переводы по цепочке — обычно внутренние перегоны бирж.
    """
    if not eth_price:
        return None
    if record:
        seen = st.setdefault("spot_seen_txids", {})
    else:
        # команда /радар: смотрим, не отмечая txid — пост по расписанию ничего не потеряет
        seen = dict(st.get("spot_seen_txids") or {})
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    known = {a.lower(): info["name"] for a, info in config.KNOWN_ADDRESSES.items()
             if info.get("asset") == "ETH"}
    items = []
    url = "https://eth.blockscout.com/api/v2/transactions?filter=validated"
    for _ in range(max(1, config.SPOT_SCAN_ETH_PAGES)):
        try:
            data = requests.get(url, timeout=30).json()
        except Exception as e:
            log.warning("spot radar eth page: %s: %s", e.__class__.__name__, e)
            break
        page = data.get("items") or []
        if not page:
            break
        items.extend(page)
        nxt = data.get("next_page_params")
        if not nxt:
            break
        from urllib.parse import urlencode
        url = "https://eth.blockscout.com/api/v2/transactions?" + urlencode(nxt)
    big = []
    woke = []
    for t in items:
        hsh = t.get("hash")
        if not hsh or hsh in seen:
            continue
        try:
            eth = int(t.get("value") or 0) / 10**18
        except Exception:
            continue
        if eth < config.SPOT_TX_MIN_ETH:
            continue
        seen[hsh] = now_iso
        fin = ((t.get("from") or {}).get("hash") or "").lower()
        tin = ((t.get("to") or {}).get("hash") or "").lower()
        in_names = sorted({known[fin]} if fin in known else set())
        out_names = sorted({known[tin]} if tin in known else set())
        for _nm, _dd in _wake_note(st, in_names + out_names):
            woke.append((_nm, _dd, 0.0))
        tags = st.setdefault("addr_tags", {})
        it = tags.get(fin)
        ot = tags.get(tin)
        in_tag = it["tag"] if it and it["n"] >= config.SPOT_TAG_MIN_N else None
        out_tag = ot["tag"] if ot and ot["n"] >= config.SPOT_TAG_MIN_N else None
        if out_names and not in_names:
            emoji, label = "🔴", "ввод на " + ", ".join(out_names) + " — готовятся продавать"
        elif in_names and not out_names:
            emoji, label = "🟢", "вывод с " + ", ".join(in_names) + " — копят"
        elif in_names and out_names:
            emoji, label = "🐳", "перегон " + ", ".join(in_names) + " → " + ", ".join(out_names)
        elif in_tag and out_tag and in_tag == out_tag:
            emoji, label = "🏛", "перегон внутри " + in_tag + " (узнали по соседям)"
        elif in_tag and out_tag:
            emoji, label = "🏛", "гонят из " + in_tag + " в " + out_tag
        elif in_tag or out_tag:
            if in_tag:
                emoji, label = "🏛", "с " + in_tag + " ушло наружу — возможно, кит забрал"
            else:
                emoji, label = "🏛", "в " + out_tag + " прилетело снаружи"
        else:
            emoji, label = "⛓", "по цепочке"
        sender_e = in_names[0] if in_names else in_tag
        recv_e = out_names[0] if out_names else out_tag
        if sender_e and tin and tin not in known:
            e = tags.get(tin)
            if e:
                e["n"] += 1
            else:
                tags[tin] = {"tag": sender_e, "n": 1}
        if recv_e and fin and fin not in known:
            e = tags.get(fin)
            if e:
                e["n"] += 1
            else:
                tags[fin] = {"tag": recv_e, "n": 1}
        if len(tags) > config.SPOT_ADDR_TAGS_MAX:
            st["addr_tags"] = dict(sorted(tags.items(), key=lambda kv: -kv[1]["n"])[:config.SPOT_ADDR_TAGS_MAX])
        big.append((eth, emoji, label, hsh))
    if not big:
        return None
    if record and len(seen) > 800:
        st["spot_seen_txids"] = dict(list(seen.items())[-500:])
    big.sort(reverse=True)
    agg = {"🟢": [0, 0.0], "🔴": [0, 0.0], "🐳": [0, 0.0], "⛓": [0, 0.0], "🏛": [0, 0.0]}
    for eth, emoji, _label, _hsh in big:
        agg[emoji][0] += 1
        agg[emoji][1] += eth
    ex = [x for x in big if x[1] != "⛓"]
    if not ex:
        giant = [x for x in big if x[0] >= _SPOT_GIANT_ETH]
        if not giant:
            return None  # одни внутренние перегоны бирж — тишина, шума не постим
        rows = sorted(giant, reverse=True)[:config.SPOT_TOP_ROWS]
    else:
        rows = ex[:config.SPOT_TOP_ROWS]
    out = ["🐋 Спот-радар китов (ETH, цепочка):"]
    if agg["🟢"][0]:
        out.append(f"  🟢 с бирж выведено {_amt(agg['🟢'][1])} ETH (${agg['🟢'][1] * eth_price:,.0f}, {agg['🟢'][0]} tx) — копят")
    if agg["🔴"][0]:
        out.append(f"  🔴 на биржи внесено {_amt(agg['🔴'][1])} ETH (${agg['🔴'][1] * eth_price:,.0f}, {agg['🔴'][0]} tx) — готовятся продавать")
    if agg["🐳"][0]:
        out.append(f"  🐳 перегон между известными адресами: {_amt(agg['🐳'][1])} ETH ({agg['🐳'][0]} tx)")
    if agg["🏛"][0]:
        out.append(f"  🏛 внутри бирж (распознали по соседям): {_amt(agg['🏛'][1])} ETH ({agg['🏛'][0]} tx)")
    if agg["⛓"][0]:
        out.append(f"  ⛓ по цепочке: {_amt(agg['⛓'][1])} ETH ({agg['⛓'][0]} tx) — обычно внутренние перегоны бирж")
    if rows:
        lines = []
        for eth, emoji, label, hsh in rows:
            lines.append(f"  {emoji} {_amt(eth)} ETH (${eth * eth_price:,.0f}) — {label} · \x01https://etherscan.io/tx/{hsh}|tx {hsh[:8]}…\x02")
        out.append("\nКрупнейшие движения:\n" + "\n".join(lines))
    rest = len(big) - len(rows)
    if rows and rest > 0:  # хвост печатаем только если движения уже показаны — без дублей агрегата
        tot = (sum(x[0] for x in big) - sum(x[0] for x in rows))  # ETH уже в единицах, делить на 10**18 нельзя
        out.append(f"  + ещё {rest} {_xfer_word(rest)} на {_amt(tot)} ETH (${tot * eth_price:,.0f})")
    if woke:
        out.append(_wake_post(woke))
    return "\n".join(out)


def spot_whale_scan(st, btc_price, eth_price=0, record=True):
    """v19.14/v19.14.1: спот-радар китов — BTC и ETH, все крупные переводы в свежих блоках."""
    sections = []
    try:
        b = _spot_btc_scan(st, btc_price, record=record)
        if b:
            sections.append(b)
    except Exception as e:
        log.warning("spot radar btc: %s: %s", e.__class__.__name__, e)
    try:
        e = _spot_eth_scan(st, eth_price, record=record)
        if e:
            sections.append(e)
    except Exception as e2:
        log.warning("spot radar eth: %s: %s", e2.__class__.__name__, e2)
    return "\n\n".join(sections) or None


def spot_radar_command(st, data):
    """/радар: прогон спот-радара прямо сейчас — не отмечая txid, пост по расписанию не теряет движений."""
    if not isinstance(data, dict):
        return "🛰 Радар подскользнулся — рынок не отвечает. Попробуй позже."
    try:
        txt = spot_whale_scan(st, data.get("btc_price", 0), data.get("eth_price", 0), record=False)
    except Exception as e:
        log.error("spot radar command: %s: %s", e.__class__.__name__, e)
        return "🛰 Радар подскользнулся (%s) — попробуй позже." % e.__class__.__name__
    return txt or ("😴 Радар молчит: в свежих блоках только перегоны бирж —"
                   " гигантов от 1000 BTC/ETH не видно. Движение с бирж или кит — покажу в постах.")
