# -*- coding: utf-8 -*-
"""
ligat_haal_update.py - דשבורד ליגת העל: משיכה מה-API של אתר מנהלת הליגות (football.co.il),
חישוב טבלה, כושר, רצפים ומובילים, בניית HTML ופתיחתו בכרום.

הרצה:
    python ligat_haal_update.py                # עונה נוכחית
    python ligat_haal_update.py --season 25/26
    python ligat_haal_update.py --no-open

דרישות:
    pip install requests

קבצים (באותה תיקייה):
    ligat_haal_template.html  - התבנית
    ligat_haal_dashboard.html - הפלט
    ligat_haal_data.json      - הנתונים המחושבים
    ligat_haal_players_cache.json - מטמון שמות שחקנים (הקובץ הגדול נמשך פעם ביום)

הערות:
    * robots.txt של football.co.il מבקש השהיה של 5 שניות בין בקשות - הסקריפט מכבד זאת.
    * זה API פנימי של האתר (ספק: bamboo-cloud). אם המבנה ישתנה - הסקריפט יצטרך עדכון.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import webbrowser
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

# ---------------------------------------------------------------- הגדרות
TOURNAMENT_ID = 902           # ליגת העל (719 = הליגה הלאומית)
REQUEST_DELAY = 5             # שניות בין בקשות (Crawl-delay באתר)
TIMEOUT = 60
FORM_N = 5                    # "5 אחרונים"
LEADERS_MIN_SHARE = 0.3       # למדדי אחוזים: שחקן ששיחק לפחות 30% מדקות הקבוצה
PLAYERS_CACHE_HOURS = 24

SITE = "https://www.football.co.il/"
API = "https://cdnapi.bamboo-cloud.com/api/football/"
IL_TZ = ZoneInfo("Asia/Jerusalem")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Referer": SITE, "Origin": SITE.rstrip("/"), "Accept": "application/json, text/plain, */*",
}
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
]

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = BASE_DIR / "ligat_haal_template.html"
OUTPUT_HTML = BASE_DIR / "ligat_haal_dashboard.html"
OUTPUT_JSON = BASE_DIR / "ligat_haal_data.json"
PLAYERS_CACHE = BASE_DIR / "ligat_haal_players_cache.json"
ROUNDS_CACHE = BASE_DIR / "ligat_haal_rounds_cache.json"
REFRESH_LAST_ROUNDS = 2       # מחזורים אחרונים שנמשכים מחדש בכל ריצה (שאר המחזורים - מהמטמון)
DATA_MARKER = "/*__LIGA_DATA__*/null"
LAST_IID = None               # מזהה ה-API מהריצה הנוכחית; נכתב לנתונים כדי שאזור הלייב בדשבורד יוכל לפנות לשרת

STAT_FIELDS = ["appearances", "totalMinutesPlayed", "Goal", "Assist", "expectedGoals", "OnTarget",
               "totalScoringAtt", "passes", "accuratePasses", "YellowCard", "RedCard", "cleanNet",
               "CopedGoal", "duelWon", "duel", "tackles", "tacklesSuccess", "chanceTotal",
               "wonDribble", "ballRecovery", "SubIn"]
POS_KEY = {"goalie": "GK", "goalkeeper": "GK", "defenseman": "DF", "defender": "DF",
           "mid-fielder": "MF", "midfielder": "MF", "forward": "FW", "striker": "FW"}


# ---------------------------------------------------------------- רשת
class Client:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.last = 0.0
        self.iid = None

    def _wait(self):
        gap = time.time() - self.last
        if gap < REQUEST_DELAY:
            time.sleep(REQUEST_DELAY - gap)
        self.last = time.time()

    def get(self, url, tries=3):
        for i in range(1, tries + 1):
            self._wait()
            try:
                r = self.s.get(url, timeout=TIMEOUT)
                r.raise_for_status()
                return r
            except Exception as e:  # noqa: BLE001
                print(f"  ! ניסיון {i} נכשל: {e}")
                if i == tries:
                    raise

    def find_iid(self):
        html = self.get(SITE).text
        m = re.search(r"iid=([0-9a-f]{24})", html)
        if not m:
            raise RuntimeError("לא נמצא מזהה ה-API (iid) בעמוד הבית של football.co.il")
        self.iid = m.group(1)
        global LAST_IID
        LAST_IID = self.iid

    def api(self, endpoint, **params):
        parts = [f"format=json", f"iid={self.iid}"]
        for k, v in params.items():
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            parts.append(f"{k}={quote(str(v), safe='')}")
        parts.append("useCache=false")
        return self.get(API + endpoint + "?" + "&".join(parts)).json()


def current_season(today=None):
    today = today or date.today()
    y = today.year if today.month >= 7 else today.year - 1
    return f"{str(y)[-2:]}/{str(y + 1)[-2:]}"


def fetch_all(season):
    c = Client()
    print("מאתר את מזהה ה-API...")
    c.find_iid()
    print("מושך מחזורים ומשחקים...")
    rounds = c.api("round", filter={"seasonName": season})
    print("מושך טבלה...")
    standings = c.api("standings", filter={"$or": [{"tournamentId": TOURNAMENT_ID}, {"tournamentId": 719}],
                                           "seasonName": season},
                      returnZeros="true", disableDefaultFilter="true")
    print("מושך קבוצות...")
    teams = c.api("team", filter={}, returnZeros="false", expand=["instatId"])
    print("מושך סטטיסטיקות שחקנים...")
    stats = c.api("stats", filter={"tournamentId": TOURNAMENT_ID, "seasonName": season, "round": 0},
                  returnZeros="false", expand=["playerInstatId", "teamInstatId"], disableDefaultFilter="true")
    round_rows = fetch_round_stats(c, season, rounds)
    players = load_players_cache()
    if players is None:
        print("מושך רשימת שחקנים (קובץ גדול, נשמר במטמון ליום)...")
        raw = c.api("player", returnZeros="false", expand=["instatId", "teamInstatId"])
        players = slim_players(raw)
        PLAYERS_CACHE.write_text(json.dumps({"v": 2, "ts": time.time(), "players": players}, ensure_ascii=False), encoding="utf-8")
    else:
        print("שמות שחקנים מהמטמון")
    return rounds, standings, teams, stats, players, round_rows


# שדות שנשמרים מכל שורת סטטיסטיקה של מחזור (שחקן או קבוצה=-1)
ROUND_FIELDS = ["totalMinutesPlayed", "Goal", "Assist", "expectedGoals", "OnTarget", "totalScoringAtt",
                "chanceTotal", "YellowCard", "RedCard", "CopedGoal", "OwnGoal", "MissedPenalty",
                "tacklesSuccess", "ballRecovery", "passes", "accuratePasses", "ballPossession",
                "Corner", "foul", "Offside", "PenaltyShot_Goal"]
# נתוני משחק קבוצתיים שעוברים לדשבורד (מסך "מחוץ לשגרה")
TSTAT_FIELDS = ["expectedGoals", "OnTarget", "totalScoringAtt", "chanceTotal", "YellowCard", "RedCard",
                "tacklesSuccess", "ballRecovery", "passes", "accuratePasses", "ballPossession",
                "Corner", "foul", "Offside"]
ROUNDS_CACHE_VERSION = 2      # עולה כשמשתנה רשימת השדות, כדי שהמטמון הישן יימשך מחדש


def fetch_round_stats(c, season, rounds_js):
    """סטטיסטיקות לכל מחזור שהסתיים. מחזורים ישנים נשמרים במטמון; האחרונים נמשכים מחדש."""
    finished_rounds = sorted({g["r"] for g in parse_games(rounds_js) if g["st"] in (2, 3)})
    cache = {}
    if ROUNDS_CACHE.exists():
        try:
            js = json.loads(ROUNDS_CACHE.read_text(encoding="utf-8"))
            if js.get("season") == season and js.get("v") == ROUNDS_CACHE_VERSION:
                cache = js.get("rounds", {})
        except ValueError:
            cache = {}
    refresh = set(finished_rounds[-REFRESH_LAST_ROUNDS:])
    todo = [r for r in finished_rounds if str(r) not in cache or r in refresh]
    if todo:
        print(f"מושך סטטיסטיקות לפי מחזור ({len(todo)} מחזורים, ~{len(todo) * REQUEST_DELAY} שניות)...")
    for r in todo:
        try:
            js = c.api("stats", filter={"tournamentId": TOURNAMENT_ID, "seasonName": season, "round": r},
                       returnZeros="false", expand=["playerInstatId", "teamInstatId"], disableDefaultFilter="true")
        except Exception as e:  # noqa: BLE001
            print(f"  ! מחזור {r} נכשל ({e}) - ממשיך")
            continue
        data = js.get("data") or {}
        items = data.values() if isinstance(data, dict) else data
        rows = []
        for v in items:
            if not isinstance(v, dict) or not v.get("gameId"):
                continue
            rows.append([v.get("gameId"), v.get("round") or r, v.get("stage") or "RegularSeason",
                         v.get("teamId"), v.get("playerId")] + [v.get(f) or 0 for f in ROUND_FIELDS])
        cache[str(r)] = rows
    ROUNDS_CACHE.write_text(json.dumps({"v": ROUNDS_CACHE_VERSION, "season": season, "rounds": cache}, ensure_ascii=False), encoding="utf-8")
    return [row for rows in cache.values() for row in rows]


def slim_players(raw):
    out = {}
    data = raw.get("data", {})
    items = data.values() if isinstance(data, dict) else data
    for p in items:
        if not isinstance(p, dict) or "id" not in p:
            continue
        out[str(p["id"])] = [p.get("name") or "", p.get("hebrewName") or p.get("name") or "",
                             p.get("position") or "", p.get("shirtNumber") or "", birth_date(p)]
    return out


def birth_date(p):
    sec = (p.get("dateOfBirth") or {}).get("sec") if isinstance(p.get("dateOfBirth"), dict) else None
    if sec:
        return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%d")
    s = p.get("stringBirthDate") or ""
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{2})$", s)
    if m:
        y = int(m.group(3))
        y += 1900 if y > 40 else 2000
        return f"{y}-{m.group(2)}-{m.group(1)}"
    return ""


def load_players_cache():
    if not PLAYERS_CACHE.exists():
        return None
    try:
        js = json.loads(PLAYERS_CACHE.read_text(encoding="utf-8"))
        if js.get("v") == 2 and time.time() - js.get("ts", 0) < PLAYERS_CACHE_HOURS * 3600:
            return js["players"]
    except (ValueError, KeyError):
        pass
    return None


# ---------------------------------------------------------------- חישוב
def il_date(sec):
    return datetime.fromtimestamp(sec, tz=timezone.utc).astimezone(IL_TZ)


def parse_games(rounds_js):
    games = []
    for r in rounds_js.get("data", []):
        if r.get("tournamentId") not in (None, TOURNAMENT_ID):
            continue
        objs = (r.get("games") or {}).get("objects") or {}
        for g in objs.values():
            h = (g.get("homeTeamId") or {}).get("id")
            a = (g.get("awayTeamId") or {}).get("id")
            if not h or not a:
                continue
            sec = (g.get("date") or {}).get("sec")
            dt = il_date(sec) if sec else None
            # מועד שטרם נקבע מגיע כ-23:59 UTC (01:59 שעון ישראל) - מציגים רק את התאריך
            tbd = bool(sec) and datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%H:%M") == "23:59"
            if tbd:
                dt = datetime.fromtimestamp(sec, tz=timezone.utc)
            games.append({
                "id": g.get("id"), "st": g.get("status"),
                "h": int(h), "a": int(a),
                "hs": g.get("homeScore"), "as": g.get("awayScore"),
                "ts": sec, "d": dt.strftime("%Y-%m-%d") if dt else None,
                "t": "" if tbd else (g.get("hour") or (dt.strftime("%H:%M") if dt else "")),
                "tbd": 1 if tbd else 0,
                "r": int(r.get("name") or g.get("round") or 0),
                "stage": g.get("stage") or r.get("stage") or "RegularSeason",
                "min": g.get("currentMinute"),
            })
    games.sort(key=lambda g: (g["ts"] or 0, g["id"] or 0))
    return games


def result(gf, ga):
    return "W" if gf > ga else "D" if gf == ga else "L"


def run_of(results, pred):
    n = 0
    for x in reversed(results):
        if not pred(x):
            break
        n += 1
    return n


def find_standings(js):
    """מחזיר {שלב: [שורות]} של ליגת העל, בכל אחד מהמבנים שה-API עשוי להחזיר."""
    data = js.get("data") if isinstance(js, dict) else js
    if isinstance(data, dict):
        for key in (str(TOURNAMENT_ID), TOURNAMENT_ID):
            if isinstance(data.get(key), dict):
                return data[key]
        if any(k in data for k in ("RegularSeason", "ChampionshipRound", "RelegationRound")):
            return data
        for v in data.values():   # למשל {"<מזהה כלשהו>": {"902": {...}}}
            if isinstance(v, dict) and isinstance(v.get(str(TOURNAMENT_ID)), dict):
                return v[str(TOURNAMENT_ID)]
    if isinstance(data, list):     # רשימת שורות עם tournamentId / stage
        out = defaultdict(list)
        for r in data:
            if isinstance(r, dict) and r.get("tournamentId") in (None, TOURNAMENT_ID) and "id" in r:
                out[r.get("stage") or "RegularSeason"].append(r)
        return dict(out)
    return {}


def table_from_games(finished):
    tab = defaultdict(lambda: {"pts": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "p": 0, "pen": 0})
    for g in finished:
        if g["stage"] != "RegularSeason":
            continue
        for tid, gf, ga in ((g["h"], g["hs"], g["as"]), (g["a"], g["as"], g["hs"])):
            x = tab[tid]
            x["p"] += 1; x["gf"] += gf; x["ga"] += ga
            k = "w" if gf > ga else "d" if gf == ga else "l"
            x[k] += 1
            x["pts"] += 3 if k == "w" else 1 if k == "d" else 0
    rows = sorted(tab.items(), key=lambda kv: (-kv[1]["pts"], -(kv[1]["gf"] - kv[1]["ga"]), -kv[1]["gf"]))
    return [dict(id=tid, pos=i, **v) for i, (tid, v) in enumerate(rows, 1)]


POS_PTS_GOAL = {"GK": 6, "DF": 6, "MF": 5, "FW": 4}
POS_PTS_CS = {"GK": 4, "DF": 4, "MF": 1}


def perf_score(pos, mins, g, a, conceded, yc, rc, og, mp, chances, defacts):
    """מדד ביצוע למשחק (בסגנון פנטזי): הופעה, שערים, בישולים, שער נקי, ספיגות, כרטיסים, ומעט תרומה כללית."""
    if not mins:
        return None
    s = 2 if mins >= 60 else 1
    s += g * POS_PTS_GOAL.get(pos, 4) + a * 3
    if mins >= 60 and conceded == 0:
        s += POS_PTS_CS.get(pos, 0)
    if pos in ("GK", "DF"):
        s -= conceded // 2
    s -= yc + 3 * rc + 2 * og + 2 * mp
    s += 0.5 * chances + defacts / 6
    return round(s, 1)


def round_logs(round_rows, players, teams):
    """playerId -> [[stage, round, gameId, min, G, A, xG, SoT, chances, YC, RC, score], ...]"""
    out = defaultdict(list)
    seen = set()
    for row in round_rows or []:
        gid, rnd, stage, tid, pid = row[:5]
        v = dict(zip(ROUND_FIELDS, row[5:]))
        if not pid or pid <= 0 or tid not in teams or (pid, gid) in seen:
            continue
        mins = int(v["totalMinutesPlayed"] or 0)
        if not mins:
            continue
        seen.add((pid, gid))
        info = players.get(str(pid), ["", "", "", "", ""])
        pos = POS_KEY.get((info[2] or "").lower(), "")
        sc = perf_score(pos, mins, int(v["Goal"]), int(v["Assist"]), int(v["CopedGoal"]), int(v["YellowCard"]),
                        int(v["RedCard"]), int(v["OwnGoal"]), int(v["MissedPenalty"]), int(v["chanceTotal"]),
                        int(v["tacklesSuccess"]) + int(v["ballRecovery"]))
        out[str(pid)].append([stage, int(rnd), gid, mins, int(v["Goal"]), int(v["Assist"]),
                              round(float(v["expectedGoals"] or 0), 2), int(v["OnTarget"]), int(v["chanceTotal"]),
                              int(v["YellowCard"]), int(v["RedCard"]), sc])
    order = {"RegularSeason": 0, "ChampionshipRound": 1, "RelegationRound": 1}
    for pid in out:
        out[pid].sort(key=lambda x: (order.get(x[0], 2), x[1]))
    return out


STAGE_ORDER = {"RegularSeason": 0, "ChampionshipRound": 1, "RelegationRound": 2}


def round_summary(finished, round_rows):
    """סיכום לכל מחזור: שערים ותוצאות מתוך המשחקים; כרטיסים, בעיטות, קרנות וכו' משורות הסיכום הקבוצתיות (playerId = -1).
    מחזור שעוד אין לו שורות סטטיסטיקה מקבל has=0, והתבנית מציגה בו רק את נתוני התוצאות."""
    stat = defaultdict(lambda: defaultdict(float))
    team_rows = set()
    for row in round_rows or []:
        gid, rnd, stage, tid, pid = row[:5]
        if pid != -1 or (gid, tid) in team_rows:
            continue
        team_rows.add((gid, tid))
        v = dict(zip(ROUND_FIELDS, row[5:]))
        for k in ("YellowCard", "RedCard", "expectedGoals", "totalScoringAtt", "OnTarget", "Corner", "foul", "Offside",
                  "PenaltyShot_Goal", "MissedPenalty", "OwnGoal"):
            stat[gid][k] += float(v.get(k) or 0)
    by = defaultdict(list)
    for g in finished:
        by[(g["stage"], g["r"])].append(g)
    out = []
    for (stage, r) in sorted(by, key=lambda k: (STAGE_ORDER.get(k[0], 3), k[1])):
        gs = by[(stage, r)]
        with_stats = [g for g in gs if sum(1 for (gid, _) in team_rows if gid == g["id"]) == 2]
        tot = lambda k: sum(stat[g["id"]][k] for g in with_stats)
        top = max(gs, key=lambda g: (g["hs"] + g["as"], abs(g["hs"] - g["as"])))
        big = max(gs, key=lambda g: (abs(g["hs"] - g["as"]), g["hs"] + g["as"]))
        row = {"s": stage, "r": r, "n": len(gs),
               "g": sum(g["hs"] + g["as"] for g in gs), "hg": sum(g["hs"] for g in gs), "ag": sum(g["as"] for g in gs),
               "hw": sum(g["hs"] > g["as"] for g in gs), "dr": sum(g["hs"] == g["as"] for g in gs), "aw": sum(g["hs"] < g["as"] for g in gs),
               "nil": sum(g["hs"] == 0 and g["as"] == 0 for g in gs),
               "cs": sum((g["hs"] == 0) + (g["as"] == 0) for g in gs),
               "top": top["id"], "big": big["id"] if big["hs"] != big["as"] else None,
               "has": 1 if len(with_stats) == len(gs) else 0}
        if row["has"]:
            row.update({"yc": int(tot("YellowCard")), "rc": int(tot("RedCard")), "xg": round(tot("expectedGoals"), 1),
                        "sh": int(tot("totalScoringAtt")), "sot": int(tot("OnTarget")), "co": int(tot("Corner")),
                        "fo": int(tot("foul")), "off": int(tot("Offside")),
                        "pk": int(tot("PenaltyShot_Goal") + tot("MissedPenalty")), "pkg": int(tot("PenaltyShot_Goal")),
                        "og": int(tot("OwnGoal"))})
        out.append(row)
    return out


def compute(rounds_js, standings_js, teams_js, stats_js, players, season, now=None, round_rows=None):
    now = now or datetime.now(timezone.utc)
    games = parse_games(rounds_js)
    finished = [g for g in games if g["st"] == 3 and g["hs"] is not None]
    if not finished:
        raise RuntimeError("לא נמצאו משחקים שהסתיימו בעונה " + season)

    # ---- טבלאות (לפי השלב: עונה סדירה / פלייאוף עליון / תחתון)
    st_all = find_standings(standings_js)
    stage_order = ["ChampionshipRound", "RelegationRound", "RegularSeason"]
    tables = {}
    for stg in stage_order:
        rows = st_all.get(stg)
        if not rows:
            continue
        tables[stg] = [{"id": int(t["id"]), "pos": t.get("position"), "pts": t.get("points"),
                        "w": t.get("wins"), "d": t.get("draws"), "l": t.get("losses"),
                        "gf": t.get("goalsScored"), "ga": t.get("goalsReceived"),
                        "p": t.get("gamesCount"), "pen": t.get("penaltyPoints") or 0}
                       for t in sorted(rows, key=lambda x: x.get("position") or 99)]
    if "RegularSeason" not in tables:
        debug = BASE_DIR / "ligat_haal_debug_standings.json"
        debug.write_text(json.dumps(standings_js, ensure_ascii=False)[:200000], encoding="utf-8")
        print(f"  ! הטבלה לא נמצאה בתשובת ה-API (נשמרה ל-{debug.name}) - מחשב טבלה מהתוצאות")
        tables["RegularSeason"] = table_from_games(finished)
    # ---- הפחתת נקודות: השדה penaltyPoints ב-API לא תמיד מעודכן, ולכן ההפחתה בפועל נגזרת מהפער
    #      בין הנקודות שנצברו במשחקים לבין הנקודות בטבלה הרשמית (רק כשמספר המשחקים זהה).
    calc = {r["id"]: r for r in table_from_games(finished)}
    for t in tables["RegularSeason"]:
        c = calc.get(t["id"])
        if c and c["p"] == t["p"] and t["pts"] is not None and c["pts"] - t["pts"] > 0:
            t["pen"] = c["pts"] - t["pts"]
    ids = [t["id"] for t in tables["RegularSeason"]]
    playoff = "ChampionshipRound" in tables

    # ---- פרטי קבוצות
    traw = teams_js.get("data") or {}
    titems = traw.values() if isinstance(traw, dict) else traw
    tinfo = {int(t["id"]): t for t in titems if isinstance(t, dict) and "id" in t}
    teams = {}
    for tid in ids:
        t = tinfo.get(tid, {})
        teams[tid] = {
            "he": t.get("hebrewName") or str(tid), "heFull": t.get("hebrewFullName") or t.get("hebrewName") or "",
            "en": re.sub(r"\s+FC$", "", t.get("name") or str(tid)),
            "color": t.get("color") or "#1d428a", "color2": t.get("secondaryColor") or "",
            "logo": t.get("logoUrl") or f"https://www.football.co.il/wp-content/themes/kingclub-theme/images/teams/{tid}.png",
            "coach": t.get("hebrewCoachName") or "",
        }

    # ---- יומני משחקים
    logs = {tid: [] for tid in ids}
    for g in finished:
        for tid, opp, home, gf, ga in ((g["h"], g["a"], 1, g["hs"], g["as"]), (g["a"], g["h"], 0, g["as"], g["hs"])):
            if tid in logs:
                logs[tid].append([g["d"], opp, home, gf, ga, g["r"], g["stage"]])

    # ---- מיקום אחרי כל מחזור (עונה סדירה; נקודות, הפרש, זכות)
    reg = [g for g in finished if g["stage"] == "RegularSeason"]
    max_round = max((g["r"] for g in reg), default=0)
    pts, gd, gfs = defaultdict(int), defaultdict(int), defaultdict(int)
    pen = {t["id"]: t["pen"] for t in tables["RegularSeason"]}
    by_round = defaultdict(list)
    for g in reg:
        by_round[g["r"]].append(g)
    pos_series = {tid: [] for tid in ids}
    round_labels = []
    for r in range(1, max_round + 1):
        for g in by_round.get(r, []):
            for tid, gf, ga in ((g["h"], g["hs"], g["as"]), (g["a"], g["as"], g["hs"])):
                pts[tid] += 3 if gf > ga else 1 if gf == ga else 0
                gd[tid] += gf - ga
                gfs[tid] += gf
        if r not in by_round:
            continue
        order = sorted(ids, key=lambda t: (-(pts[t] - pen.get(t, 0)), -gd[t], -gfs[t]))
        for i, t in enumerate(order, 1):
            pos_series[t].append(i)
        round_labels.append(r)

    # ---- מדדים לכל קבוצה
    pos_now = {}
    for stg in ("ChampionshipRound", "RelegationRound"):
        for i, row in enumerate(tables.get(stg, []), 1):
            pos_now[row["id"]] = (stg, i if stg == "ChampionshipRound" else 6 + i)
    for row in tables["RegularSeason"]:
        pos_now.setdefault(row["id"], ("RegularSeason", row["pos"]))
    reg_row = {r["id"]: r for r in tables["RegularSeason"]}

    for tid in ids:
        T = teams[tid]
        log = logs[tid]
        res = [result(x[3], x[4]) for x in log]
        T["group"], T["rank"] = pos_now[tid]
        row = next((r for r in tables.get(T["group"], []) if r["id"] == tid), reg_row[tid])
        T.update({k: row[k] for k in ("pts", "w", "d", "l", "gf", "ga", "p", "pen")})
        T["pen"] = max(T["pen"] or 0, reg_row[tid]["pen"] or 0)
        T["form"] = res[-FORM_N:]
        T["last10"] = res[-10:]
        if res:
            T["streak"] = [res[-1], run_of(res, lambda x: x == res[-1])]
        else:
            T["streak"] = ["", 0]
        T["unbeaten"] = run_of(res, lambda x: x != "L")
        T["winless"] = run_of(res, lambda x: x != "W")
        home = [x for x in log if x[2] == 1]
        away = [x for x in log if x[2] == 0]
        rec = lambda xs: [sum(result(x[3], x[4]) == k for x in xs) for k in "WDL"]
        T["homeRec"], T["awayRec"] = rec(home), rec(away)
        T["homePts"] = sum(3 if x[3] > x[4] else 1 if x[3] == x[4] else 0 for x in home)
        T["awayPts"] = sum(3 if x[3] > x[4] else 1 if x[3] == x[4] else 0 for x in away)
        T["cs"] = sum(1 for x in log if x[4] == 0)
        T["fts"] = sum(1 for x in log if x[3] == 0)
        T["ppg"] = round(T["pts"] / T["p"], 2) if T["p"] else 0
        T["l5pts"] = sum(3 if r == "W" else 1 if r == "D" else 0 for r in res[-FORM_N:])
        T["posSeries"] = pos_series[tid]
        T["rankChange"] = (pos_series[tid][-2] - pos_series[tid][-1]) if len(pos_series[tid]) > 1 and T["group"] == "RegularSeason" else 0
        T["log"] = log
        T["upcoming"] = []

    # ---- משחקים קרובים
    now_sec = now.timestamp()
    upcoming = [g for g in games if g["st"] != 3 and g["ts"] and g["ts"] >= now_sec - 3 * 3600]
    for g in upcoming:
        for tid, opp, home in ((g["h"], g["a"], 1), (g["a"], g["h"], 0)):
            if tid in teams and len(teams[tid]["upcoming"]) < 5:
                teams[tid]["upcoming"].append([g["d"], g["t"], opp, home, g["r"], g["st"]])

    # ---- שחקנים
    sdata = stats_js.get("data") or {}
    sitems = sdata.values() if isinstance(sdata, dict) else sdata
    plist = []
    team_min = defaultdict(int)
    team_xg = defaultdict(float)
    team_shots = defaultdict(int)
    team_sot = defaultdict(int)
    for s in sitems:
        if not isinstance(s, dict):
            continue
        tid, pid = s.get("teamId"), s.get("playerId")
        if tid not in teams or not pid or pid <= 0:
            continue
        info = (players.get(str(pid)) or []) + ["", "", "", "", ""]
        vals = [s.get(f) or 0 for f in STAT_FIELDS]
        if not vals[0] and not vals[1]:
            continue
        team_xg[tid] += float(s.get("expectedGoals") or 0)
        team_shots[tid] += int(s.get("totalScoringAtt") or 0)
        team_sot[tid] += int(s.get("OnTarget") or 0)
        team_min[tid] = max(team_min[tid], int(s.get("totalMinutesPlayed") or 0))
        plist.append([int(pid), info[0] or str(pid), info[1] or info[0] or str(pid), int(tid),
                      POS_KEY.get((info[2] or "").lower(), ""), str(info[3] or "")]
                     + [round(float(v), 2) if isinstance(v, float) else v for v in vals]
                     + [info[4] or ""])
    for tid in ids:
        teams[tid]["xg"] = round(team_xg[tid], 1)
        teams[tid]["shots"] = team_shots[tid]
        teams[tid]["sot"] = team_sot[tid]

    # ---- xG נגד והחזקת כדור: משורות הסיכום הקבוצתיות של כל משחק (playerId = -1)
    tg = defaultdict(dict)
    for row in round_rows or []:
        gid, rnd, stage, tid, pid = row[:5]
        if pid == -1 and tid in teams:
            tg[gid][tid] = dict(zip(ROUND_FIELDS, row[5:]))
    xga, poss = defaultdict(float), defaultdict(list)
    for sides in tg.values():
        if len(sides) != 2:
            continue
        (a, va), (b, vb) = sides.items()
        for me, mv, ov in ((a, va, vb), (b, vb, va)):
            xga[me] += float(ov.get("expectedGoals") or 0)
            p = float(mv.get("ballPossession") or 0)
            if p:
                poss[me].append(p)
    for tid in ids:
        if tid in xga:
            teams[tid]["xga"] = round(xga[tid], 1)
        if poss[tid]:
            teams[tid]["poss"] = round(sum(poss[tid]) / len(poss[tid]), 1)
    # נתוני כל קבוצה בכל משחק: {gameId: {teamId: [ערכים לפי TSTAT_FIELDS]}}
    tstat = {"f": TSTAT_FIELDS,
             "g": {str(gid): {str(tid): [round(float(v.get(f) or 0), 2) for f in TSTAT_FIELDS] for tid, v in sides.items()}
                   for gid, sides in tg.items() if len(sides) == 2}}

    last_round = max(g["r"] for g in finished if g["stage"] == finished[-1]["stage"])
    last_stage = finished[-1]["stage"]

    return {
        "generated": datetime.now(IL_TZ).strftime("%d/%m/%Y %H:%M"),
        "season": season,
        "lastDate": finished[-1]["d"],
        "lastRound": last_round, "lastStage": last_stage,
        "playoff": playoff,
        "formN": FORM_N,
        "minShare": LEADERS_MIN_SHARE,
        "statFields": STAT_FIELDS,
        "roundLabels": round_labels,
        "tables": {k: [r["id"] for r in v] for k, v in tables.items()},
        "teams": {str(k): v for k, v in teams.items()},
        "games": games,
        "players": plist,
        "pr": round_logs(round_rows, players, teams),
        "rstats": round_summary(finished, round_rows),
        "tstat": tstat,
    }


# ---------------------------------------------------------------- פלט
def finished_ids(data):
    """מזהי המשחקים שהסתיימו (להשוואה עם הריצה הקודמת)."""
    return {str(g.get("id")) for g in data.get("games", []) if g.get("st", 3) == 3 and g.get("id") is not None}


def write_outputs(data, open_browser=True, only_if_new=False):
    prev = None
    try:
        if OUTPUT_JSON.exists():
            prev = finished_ids(json.loads(OUTPUT_JSON.read_text(encoding="utf-8")))
    except (ValueError, OSError):
        prev = None
    new = finished_ids(data) - (prev or set())
    # לאזור הלייב: הדף עצמו פונה ל-API בזמן משחק, וצריך בשביל זה את המזהה ואת מספר הליגה
    if LAST_IID:
        data.setdefault("iid", LAST_IID)
    data.setdefault("tournamentId", TOURNAMENT_ID)
    OUTPUT_JSON.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    if DATA_MARKER not in tpl:
        raise RuntimeError("סמן הנתונים לא נמצא בתבנית")
    OUTPUT_HTML.write_text(tpl.replace(DATA_MARKER, js), encoding="utf-8")
    print(f"נכתב: {OUTPUT_HTML}")
    print(f"משחקים חדשים מאז הריצה הקודמת: {len(new)}" if prev is not None else "ריצה ראשונה (אין נתונים קודמים להשוואה)")
    if open_browser and (not only_if_new or prev is None or new):
        open_in_chrome(OUTPUT_HTML)
    elif open_browser:
        print("אין משחקים חדשים - הדשבורד עודכן ולא נפתח")


def open_in_chrome(path):
    for c in CHROME_PATHS:
        exe = os.path.expandvars(c)
        if os.path.exists(exe):
            subprocess.Popen([exe, path.as_uri()])
            return
    for name in ("google-chrome", "chrome", "chromium"):
        try:
            webbrowser.get(name).open(path.as_uri())
            return
        except webbrowser.Error:
            pass
    webbrowser.open(path.as_uri())


def main():
    t0 = time.time()
    ap = argparse.ArgumentParser(description="דשבורד ליגת העל")
    ap.add_argument("--season", help='למשל 26/27 (ברירת מחדל: העונה הנוכחית)')
    ap.add_argument("--no-open", action="store_true", help="לא לפתוח דפדפן בסיום")
    ap.add_argument("--open-if-new", action="store_true", help="לפתוח את הדשבורד רק אם נוספו משחקים שהסתיימו (לריצת הבוקר)")
    args = ap.parse_args()
    if not TEMPLATE_PATH.exists():
        sys.exit(f"חסר קובץ תבנית: {TEMPLATE_PATH}")
    season = args.season or current_season()
    print(f"עונה: {season}")

    rounds, standings, teams, stats, players, round_rows = fetch_all(season)
    data = compute(rounds, standings, teams, stats, players, season, round_rows=round_rows)
    print(f"  {sum(1 for g in data['games'] if g['st'] == 3)} משחקים הסתיימו · מחזור אחרון: {data['lastRound']}"
          f" · {len(data['players'])} שחקנים עם סטטיסטיקה")
    write_outputs(data, open_browser=not args.no_open, only_if_new=args.open_if_new)

    el = time.time() - t0
    print(f"\nזמן ריצה כולל: {el:.1f} שניות ({el / 60:.2f} דקות)")


if __name__ == "__main__":
    main()
