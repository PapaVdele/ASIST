
import json
import os
import logging
from datetime import datetime, timezone

from . import config

log = logging.getLogger(__name__)

DEFAULT_STATE = {
    "sent_news_urls": [],
    "sent_news_titles": [],
    "last_published_news": [],
    "last_alerts": {},
    "checked_txs": {},
    "balances": {},
    "daily_sent": None,
    "final_sent": None,
    "tg_offset": 0,
    "last_run": None,
    "signals_candidates": {},
    "open_signals": {},
    "signals_log": [],
    "fng_last": None,
    "auto_done": "",
    "magnets_alerted": [],
    "whale_snap": {},
    "whale_scan_date": "",
    "whale_discovered": [],
}


def load_state(path=None):
    path = path or config.STATE_PATH
    st = dict(DEFAULT_STATE)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            st.update({k: v for k, v in data.items() if k in DEFAULT_STATE})
        except Exception as e:
            log.error("Не удалось прочитать state.json: %s", e)
    return st


def save_state(st, path=None):
    path = path or config.STATE_PATH
    st["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    st["sent_news_urls"] = (st.get("sent_news_urls") or [])[-500:]
    st["sent_news_titles"] = (st.get("sent_news_titles") or [])[-500:]
    txs = st.get("checked_txs") or {}
    if len(txs) > 2000:
        st["checked_txs"] = dict(list(txs.items())[-2000:])
    if len(st.get("signals_log") or []) > 1000:
        st["signals_log"] = st["signals_log"][-1000:]
    for cid in list((st.get("signals_candidates") or {}).keys()):
        info = st["signals_candidates"][cid]
        if isinstance(info, dict):
            seen = info.get("last_seen")
            dt = None
            try:
                dt = datetime.fromisoformat(seen)
            except Exception:
                pass
            if dt is None:
                st["signals_candidates"].pop(cid, None)
    for info in (st.get("last_alerts") or {}).values():
        if isinstance(info, dict):
            h = info.get("history") or []
            if len(h) > 30:
                info["history"] = h[-30:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
