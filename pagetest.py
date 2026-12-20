"""Hilfen für Seiten-Tests: echte App-Datenbank (app.init_db) in einer Temp-Datei, Seite per AppTest rendern."""
import os
import textwrap
from pathlib import Path

from streamlit.testing.v1 import AppTest

HERE = Path(__file__).resolve().parent


def make_db(tmp_path):
    """Temp-DB mit vollständigem App-Schema; gibt den Pfad zurück."""
    import app
    db = tmp_path / "byblos_crm.db"
    old = app.DB_PATH
    app.DB_PATH = db
    try:
        app.init_db()
    finally:
        app.DB_PATH = old
    return db


def render(db, call, username="admin", role="admin", timeout=60):
    """Rendert `call` (Python-Code, z. B. "from m import p; p(run, df)") mit run/df/... aus app gegen db."""
    script = textwrap.dedent(f"""
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(HERE)!r})
        import streamlit as st
        import app
        app.DB_PATH = Path({str(db)!r})
        st.session_state.setdefault("user", {{"username": {username!r}, "role": {role!r}}})
        run, df, log_action, current_user = app.run, app.df, app.log_action, app.current_user
        get_setting, set_setting, next_number = app.get_setting, app.set_setting, app.next_number
        refresh_invoice_totals, generate_invoice_pdf = app.refresh_invoice_totals, app.generate_invoice_pdf
        queue_email, send_email_smtp, hash_password = app.queue_email, app.send_email_smtp, app.hash_password
        BASE_DIR = Path({str(db.parent)!r})
    """) + call
    at = AppTest.from_string(script, default_timeout=timeout)
    os.environ.setdefault("STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false")
    return at.run()
