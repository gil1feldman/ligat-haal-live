# -*- coding: utf-8 -*-
"""
build_site.py - בונה את עמוד "ליגת העל לייב" (index.html) מתוך הנתונים שהסקריפט ligat_haal_update.py מייצר.

הרצה (אחרי ligat_haal_update.py --no-open):
    python build_site.py

קורא:  ligat_haal_data.json, live_template.html
כותב:  index.html    - העמוד שעולה לרשת
       version.json  - חותמת הנתונים. עמוד פתוח בודק אותה ונטען מחדש כשעלו נתונים חדשים

כשהנתונים לא השתנו מאז הבנייה הקודמת (חוץ משעת ההפקה) שום קובץ לא נכתב,
וב-GitHub Actions נרשם changed=false כדי שלא ייווצר commit ריק.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_JSON = BASE_DIR / "ligat_haal_data.json"
TEMPLATE = BASE_DIR / "live_template.html"
OUTPUT_HTML = BASE_DIR / "index.html"
VERSION = BASE_DIR / "version.json"
DATA_MARKER = "/*__LIGA_DATA__*/null"
NEEDED = ("season", "teams", "games", "players", "generated", "tables")


def set_output(changed):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")


def main():
    for p in (DATA_JSON, TEMPLATE):
        if not p.exists():
            sys.exit(f"חסר קובץ: {p.name}")
    data = json.loads(DATA_JSON.read_text(encoding="utf-8"))
    missing = [k for k in NEEDED if k not in data]
    if missing:
        sys.exit(f"בקובץ הנתונים חסרים שדות: {', '.join(missing)}. העמוד הקודם לא שונה.")
    if not data["teams"] or not data["games"]:
        sys.exit("אין קבוצות או משחקים בנתונים. העמוד הקודם לא שונה.")
    tpl = TEMPLATE.read_text(encoding="utf-8")
    if DATA_MARKER not in tpl:
        sys.exit("סמן הנתונים לא נמצא בתבנית live_template.html")

    body = {k: v for k, v in data.items() if k != "generated"}
    digest = hashlib.sha256((json.dumps(body, ensure_ascii=False, sort_keys=True) + tpl).encode("utf-8")).hexdigest()
    try:
        prev = json.loads(VERSION.read_text(encoding="utf-8")) if VERSION.exists() else {}
    except ValueError:
        prev = {}
    if prev.get("hash") == digest and OUTPUT_HTML.exists():
        print("הנתונים לא השתנו מאז הבנייה הקודמת - העמוד נשאר כמו שהוא")
        set_output(False)
        return

    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    OUTPUT_HTML.write_text(tpl.replace(DATA_MARKER, js), encoding="utf-8")
    VERSION.write_text(json.dumps({"generated": data["generated"], "hash": digest}, ensure_ascii=False), encoding="utf-8")
    done = sum(1 for g in data["games"] if g.get("st") == 3)
    print(f"נכתב: {OUTPUT_HTML.name} ({OUTPUT_HTML.stat().st_size // 1024} KB) · {done} משחקים שהסתיימו · נתונים מ-{data['generated']}")
    set_output(True)


if __name__ == "__main__":
    main()
