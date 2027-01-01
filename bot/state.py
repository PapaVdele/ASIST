
import base64
import copy
import json
import logging
import os
import requests
from datetime import datetime, timezone

from . import config

_REPO = "PapaVdele/ASIST"
STATE_FILE = "bot/state.json"
_ALWAYS_LOCAL = ("tg_offset", "last_run")
# Отдельный файл под счёт прогнозов: state.json мержится и уже однажды
# терял эти ключи (история коммитов 24.12) — статистика важнее всего.
STATS_FILE = os.path.join(os.path.dirname(__file__), "forecast_stats.json")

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
    # Прогнозная статистика в дефолтах — страховка от любых будущих фильтров.
    "forecast": None,
    "forecast_stats": {"total": 0, "hits": 0},
    "forecast_recent": [],
    "vote_stats": {},
}


def load_state(path=None):
    path = path or config.STATE_PATH
    st = dict(DEFAULT_STATE)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # НЕ фильтруем незнакомые ключи: задачи кладут в state живые данные
            # (прогноз, перевод и т.д.) — выкидывать их значило бы терять работу.
            st.update(data)
        except Exception as e:
            log.error("Не удалось прочитать state.json: %s", e)
    # Статистика прогнозов копится месяцами — если state.json откатился или
    # потерял ключи (мерж/конфликт git), восстанавливаем счёт из sidecar.
    try:
        if os.path.exists(STATS_FILE):
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for key in ("forecast_stats", "vote_stats", "forecast_recent"):
                fresh = saved.get(key)
                cur = st.get(key)
                empty = (not cur) or (key == "forecast_stats" and not cur.get("total"))
                if fresh and empty:
                    st[key] = fresh
    except Exception as e:
        log.error("forecast stats sidecar load: %s", e)
    global _ST0
    _ST0 = copy.deepcopy(st)
    return st


def _mirror_docs(st):
    """Публикует копию state.json на Pages (docs/state.json).
    Дашборд мини-аппа тянет данные с того же домена, что и сам сайт:
    raw.githubusercontent.com из РФ-сетей местами недоступен, а github.io — жив.
    Сбои не фатальны."""
    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        return
    api = "https://api.github.com/repos/%s/contents/docs/state.json" % _REPO
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "crypto-assist-bot",
    }
    # v19.14.15: минификация — дашборду пробелы без разницы, blob на ~35% тоньше.
    try:
        r = requests.get(api, params={"ref": "main"}, headers=headers, timeout=25)
        remote_docs = None
        if r.status_code == 200:
            try:
                remote_docs = json.loads(base64.b64decode(r.json().get("content") or "e30="))
            except Exception:
                remote_docs = None
        sha = r.json().get("sha") if r.status_code == 200 else None
        # Тихие прогоны (изменился только last_run) в docs не коммитим: зеркало
        # обновляется по реальному изменению state или раз в 40 минут, чтобы
        # плашка «спит» на дашборде (порог 75 мин) не врала: 40 + 30 = 70 < 75.
        due = True
        prev_ts = None
        if isinstance(remote_docs, dict):
            prev_ts = remote_docs.get("docs_mirror_ts") or None
        if prev_ts:
            try:
                prev = datetime.fromisoformat(prev_ts)
                if (datetime.now(timezone.utc) - prev).total_seconds() < 40 * 60:
                    due = False
            except Exception:
                due = True
        if isinstance(remote_docs, dict) and not due:
            a = {k: v for k, v in (st or {}).items() if k not in ("last_run", "docs_mirror_ts")}
            b = {k: v for k, v in remote_docs.items() if k not in ("last_run", "docs_mirror_ts")}
            if a == b:
                log.info("docs mirror: тихий прогон — PUT пропущен")
                return
        st2 = dict(st or {})
        st2["docs_mirror_ts"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        body = json.dumps(st2, ensure_ascii=False, separators=(",", ":"))
        payload = {
            "message": "docs mirror [skip ci]",
            "branch": "main",
            "content": base64.b64encode(body.encode("utf-8")).decode("ascii"),
        }
        if sha:
            payload["sha"] = sha
        r2 = requests.put(api, headers=headers, data=json.dumps(payload), timeout=30)
        if r2.status_code not in (200, 201):
            log.warning("docs mirror: PUT %s", r2.status_code)
    except Exception as e:
        log.warning("docs mirror: %s", e)


def save_state(st, path=None):
    path = path or config.STATE_PATH
    st["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # v19.14.15 (аудит): дедуп-окнам хватает меньшего — 250 новостей это 2-3
    # месяца свежести, 800 хэшей — дни. Меньше state — дешевле каждый коммит.
    st["sent_news_urls"] = (st.get("sent_news_urls") or [])[-250:]
    st["sent_news_titles"] = (st.get("sent_news_titles") or [])[-250:]
    txs = st.get("checked_txs") or {}
    if len(txs) > 800:
        st["checked_txs"] = dict(list(txs.items())[-800:])
    if len(st.get("signals_log") or []) > 1000:
        st["signals_log"] = st["signals_log"][-1000:]
    # v19.14.15: кеш переводов новостей — чистые тексты копились без капа
    # (на момент аудита 363 записи = треть state.json). Хвост-400 стабилен.
    nt = st.get("news_trans") or {}
    if len(nt) > 250:
        st["news_trans"] = dict(list(nt.items())[-250:])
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
    # Дубль счёта прогнозов в sidecar-файл: живёт независимо от мержа state.
    try:
        sidecar = {
            "forecast_stats": st.get("forecast_stats") or {"total": 0, "hits": 0},
            "forecast_recent": (st.get("forecast_recent") or [])[-90:],
            "vote_stats": st.get("vote_stats") or {},
        }
        with open(STATS_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(sidecar, f, ensure_ascii=False, indent=1)
        os.replace(STATS_FILE + ".tmp", STATS_FILE)
    except Exception as e:
        log.error("forecast stats sidecar save: %s", e)
    merged = _push_state_api(st)
    if merged is not None:
        # Локальный файл приводим к слитой версии, чтобы git-шаг не унёс
        # поверх свежего слитого состояния свои устаревшие значения.
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    try:
        _mirror_docs(merged if merged is not None else st)
    except Exception as e:
        log.warning("docs mirror: %s", e)


def _merge_node(remote, local, base):
    """Слияние для мержа состояний: незатронутые локально ветки остаются
    от удалённого (свежее), затронутые локально — локальные. Рекурсивно."""
    if isinstance(remote, dict) and isinstance(local, dict):
        base_d = base if isinstance(base, dict) else {}
        out = dict(remote)
        for k, lv in local.items():
            if k in base_d and lv == base_d[k]:
                continue  # локально не менялось — берём свежую удалённую версию
            out[k] = lv
        return out
    return local


_CAP_KEYS = ("news_trans", "sent_news_urls", "sent_news_titles", "checked_txs", "signals_log")
_CAP_LIMITS = {"news_trans": 250, "sent_news_urls": 250, "sent_news_titles": 250,
               "checked_txs": 800, "signals_log": 1000}


def _merge_cap(remote, local, base, limit):
    """v19.14.15: кап-ключи нельзя сливать поэлементно — merge восстановит
    записи, которые локально срезал кап (news_trans 363 вместо 250).
    Правило: чужой прирост поверх base подтягиваем, затем режем тем же капом,
    что и в save_state. Порядок хвоста сохраняется: свежее — в конце."""
    if isinstance(remote, list):
        b = base if isinstance(base, list) else []
        new = remote[len(b):] if len(remote) > len(b) and remote[:len(b)] == b else [x for x in remote if x not in b]
        merged = list(local or []) + list(new)
        return merged[-limit:]
    if isinstance(remote, dict):
        bkeys = set(base.keys()) if isinstance(base, dict) else set()
        merged = dict(local or {})
        for kk, vv in remote.items():
            if kk not in bkeys:
                merged[kk] = vv
        return dict(list(merged.items())[-limit:])
    return local


def _merge_state(remote, local, base):
    out = {}
    for k, rv in remote.items():
        if k not in local:
            out[k] = rv
            continue
        lv = local[k]
        bv = base.get(k)
        if k in _ALWAYS_LOCAL:
            out[k] = lv
            continue
        if k in _CAP_KEYS:
            # v19.14.15: срезание капой — не «изменение», merge-узел вернёт
            # срезанное с удалённого. Чужой прирост поверх base подтягиваем
            # и режем тем же капом, что и в save_state.
            out[k] = _merge_cap(rv, lv, bv if bv is not None else ({} if isinstance(rv, dict) else []), _CAP_LIMITS.get(k, 250))
            continue
        if k in base and lv == base.get(k):
            out[k] = rv  # локально не менялось — берём удалённое
        elif isinstance(rv, dict) and isinstance(lv, dict) and isinstance(bv, dict):
            out[k] = _merge_node(rv, lv, bv)
        else:
            out[k] = lv
    for k, lv in local.items():
        if k not in remote:
            out[k] = lv  # новый ключ — локальный
    return out


BACKUP_BRANCH = "state-backup"
BACKUP_DOW = 5  # суббота


def backup_state(st):
    """Тихий снимок state.json в ветку state-backup по субботам (раз в сутки).
    Правило «спит = молчит»: сбои логируются, в группу ничего не постится."""
    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        return None
    today = datetime.now(timezone.utc).date()
    if st.get("state_backup_done") == today.isoformat():
        return None
    if today.weekday() != BACKUP_DOW:
        return None
    api = "https://api.github.com/repos/%s" % _REPO
    headers = {"Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json",
               "User-Agent": "crypto-assist-bot"}
    try:
        r = requests.get(api + "/git/refs/heads/" + BACKUP_BRANCH, headers=headers, timeout=25)
        if r.status_code == 200:
            pass
        elif r.status_code == 404:
            r2 = requests.get(api + "/git/refs/heads/main", headers=headers, timeout=25)
            if r2.status_code != 200:
                log.warning("state backup: main ref %s", r2.status_code)
                return None
            r3 = requests.post(api + "/git/refs", headers=headers, timeout=25,
                               json={"ref": "refs/heads/" + BACKUP_BRANCH,
                                     "sha": r2.json()["object"]["sha"]})
            if r3.status_code not in (200, 201):
                log.warning("state backup: create ref %s", r3.status_code)
                return None
        else:
            log.warning("state backup: ref %s", r.status_code)
            return None
        sha = None
        r4 = requests.get(api + "/contents/" + STATE_FILE, headers=headers,
                          params={"ref": BACKUP_BRANCH}, timeout=25)
        if r4.status_code == 200:
            sha = r4.json().get("sha")
        payload = {"message": "backup state %s (снимок недели)" % today.isoformat(),
                   "branch": BACKUP_BRANCH,
                   "content": base64.b64encode(
                       json.dumps(st, ensure_ascii=False, indent=1).encode()).decode()}
        if sha:
            payload["sha"] = sha
        r5 = requests.put(api + "/contents/" + STATE_FILE, headers=headers, timeout=25, json=payload)
        if r5.status_code in (200, 201):
            st["state_backup_done"] = today.isoformat()
            log.info("state backup: снимок %s в ветку %s записан", today.isoformat(), BACKUP_BRANCH)
            return True
        log.warning("state backup: PUT %s", r5.status_code)
        return None
    except Exception as e:
        log.warning("state backup: %s", e.__class__.__name__)
        return None


def _push_state_api(st):
    """Сохраняет state.json через Contents API со слиянием версий.
    Возвращает слитое состояние или None, если API-путь недоступен."""
    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token or not _ST0:
        return None
    api = "https://api.github.com/repos/%s/contents/%s" % (_REPO, STATE_FILE)
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "crypto-assist-bot",
    }
    for attempt in range(3):
        try:
            r = requests.get(api, params={"ref": "main"}, headers=headers, timeout=25)
            if r.status_code != 200:
                log.warning("state push: GET %s", r.status_code)
                return None
            js = r.json()
            remote = json.loads(base64.b64decode(js.get("content") or "{}"))
            merged = _merge_state(remote, st, _ST0)
            if merged == remote:
                log.info("state push: свежее удалённое состояние уже включает наши изменения")
                return merged
            # v19.14.15: отличаемся только last_run — смысла в прогоне нет,
            # коммит не нужен: свежий last_run живёт в зеркале docs и в локале.
            a = {k: v for k, v in merged.items() if k != "last_run"}
            b = {k: v for k, v in remote.items() if k != "last_run"}
            if a == b:
                log.info("state push: диф только last_run — PUT пропущен")
                return merged
            payload = {
                "message": "state merge [skip ci]",
                "branch": "main",
                "content": base64.b64encode(json.dumps(merged, ensure_ascii=False, indent=1).encode("utf-8")).decode("ascii"),
                "sha": js["sha"],
            }
            r2 = requests.put(api, headers=headers, data=json.dumps(payload), timeout=30)
            if r2.status_code in (200, 201):
                log.info("state push: сохранено через API со слиянием (попытка %d)", attempt + 1)
                return merged
            if r2.status_code == 409:
                continue
            log.warning("state push: PUT %s %s", r2.status_code, r2.json().get("message"))
            return None
        except Exception as e:
            log.warning("state push: %s", e)
            return None
    log.warning("state push: слияние не удалось за 3 попытки, сохранение идёт через git")
    return None
