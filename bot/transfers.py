
import logging
import random
from datetime import datetime, timedelta, timezone

import requests

from . import config

log = logging.getLogger(__name__)

MIN_VALUE_USD = 1_000_000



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
                            f"🐋 {direction} {name}: {value_eth:.2f} ETH (${value_usd:,.0f})\n"
                            + random.choice(config.tx_phrases)
                            + f"\nХэш: https://etherscan.io/tx/{tx_hash}"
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
                            f"🐋 {direction} {name}: {value_btc:.2f} BTC (${value_usd:,.0f})\n"
                            + random.choice(config.tx_phrases)
                            + f"\nХэш: https://blockchair.com/bitcoin/transaction/{tx_hash}"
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
