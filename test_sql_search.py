"""Suchfelder dürfen Freitext nie in SQL einbauen (SQL-Injection)."""
import re
import sqlite3
import subprocess
from pathlib import Path

import pandas as pd


def _tracked_py_files():
    out = subprocess.run(["git", "ls-files", "*.py"], capture_output=True, text=True, check=True).stdout
    return [Path(p) for p in out.split() if not p.startswith(("ai-suite/", "omniroute/"))]


def test_no_freetext_interpolated_into_like():
    bad = []
    for path in _tracked_py_files():
        for no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if re.search(r"LIKE '%\{", line):
                bad.append(f"{path}:{no}")
    assert bad == [], "Freitext direkt in LIKE eingebaut: " + ", ".join(bad)


def test_wiki_search_query_treats_quote_as_text(tmp_path):
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE wiki_articles (title TEXT, category TEXT, content TEXT)")
        c.execute("INSERT INTO wiki_articles VALUES ('Dienstanweisung', 'Intern', 'geheim')")

    def df(sql, params=()):
        with sqlite3.connect(db) as c:
            return pd.read_sql_query(sql, c, params=params)

    evil = "x' OR '1'='1"
    pattern = f"%{evil}%"
    hits = df("SELECT title FROM wiki_articles WHERE title LIKE ? OR content LIKE ?", (pattern, pattern))
    assert hits.empty
