
import logging
import random
from datetime import datetime, timedelta, timezone

import requests

from . import config

log = logging.getLogger(__name__)

MIN_VALUE_USD = 1_000_000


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
                url = f"https://api.blockcypher.com/v1/btc/main/addrs/{address}"
                resp = requests.get(url, params={"limit": 20}, timeout=30)
                data = resp.json()
                balance = data.get("balance", 0) / 10**8
                last_bal = (balances.get(address) or {}).get("balance", 0)
                change = balance - last_bal
                direction = "копили" if change > 0 else "тратили" if change < 0 else "без изменений"
                balances[address] = {"balance": balance, "asset": "BTC"}
                for tx in data.get("txs", []):
                    tx_hash = tx.get("hash")
                    if not tx_hash or tx_hash in checked:
                        continue
                    try:
                        my_outputs = [o for o in tx.get("outputs", [])
                                      if o.get("addresses") and address in o["addresses"]]
                        value_btc = sum(o["value"] for o in my_outputs) / 10**8
                    except Exception:
                        continue
                    value_usd = value_btc * btc_price
                    if value_usd >= MIN_VALUE_USD:
                        try:
                            inputs = tx.get("inputs", [])
                            first_input = inputs[0]["addresses"][0] if inputs and inputs[0].get("addresses") else ""
                        except Exception:
                            first_input = ""
                        direction = "ВЫВОД" if first_input == address else "ДЕПОЗИТ"
                        alerts.append(
                            f"🐋 {direction} {name}: {value_btc:.2f} BTC (${value_usd:,.0f})\n"
                            + random.choice(config.tx_phrases)
                            + f"\nХэш: https://blockchair.com/bitcoin/transaction/{tx_hash}"
                        )
                        checked[tx_hash] = now_utc.isoformat(timespec="seconds")
            except Exception as e:
                log.error("Ошибка Blockcypher для %s: %s", name, e)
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
                if balance_eth <= 0 and abs(change) < 1e-8:
                    continue  # пустышка — молчим
                tail = f", {'копили' if change > 0 else 'тратили'} {abs(change):.2f} ETH" if change else " — по местам"
                lines.append(
                    f"🏦 {name}: {balance_eth:.2f} ETH (${balance_eth * eth_price:,.0f}){tail}"
                )
                balances[address] = {"balance": balance_eth, "asset": "ETH"}
            except Exception as e:
                log.error("Ошибка баланса ETH для %s: %s", name, e)
        elif asset == "BTC":
            try:
                url = f"https://api.blockcypher.com/v1/btc/main/addrs/{address}/balance"
                resp = requests.get(url, timeout=30)
                data = resp.json()
                balance_btc = data.get("balance", 0) / 10**8
                last_bal = (balances.get(address) or {}).get("balance", 0)
                change = balance_btc - last_bal
                if balance_btc <= 0 and abs(change) < 1e-8:
                    continue  # пустышка — молчим
                tail = f", {'копили' if change > 0 else 'тратили'} {abs(change):.2f} BTC" if change else " — по местам"
                lines.append(
                    f"🏦 {name}: {balance_btc:.2f} BTC (${balance_btc * btc_price:,.0f}){tail}"
                )
                balances[address] = {"balance": balance_btc, "asset": "BTC"}
            except Exception as e:
                log.error("Ошибка баланса BTC для %s: %s", name, e)
    if not lines:
        return "😴 Кошельки тихие: ноль движений — и хорошо."
    return "😴 Кошельки:\n" + "\n".join(lines)
