"""Protokoll-Export, Passwort-Generator, Update-Info (nachgebaut, Stufe A). Nur Admin (Bereich 🖥️ System)."""
import io
import re
import secrets
import string
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

import crm_stage8

# ── Protokoll-Export ─────────────────────────────────────────────────────

def load_protocol(df, start, end, username=""):
    sql = ("SELECT id, ts AS Zeit, username AS Benutzer, action AS Aktion, details AS Details FROM audit_log "
           "WHERE substr(ts,1,10) BETWEEN ? AND ?")
    params = [start.isoformat(), end.isoformat()]
    if username:
        sql += " AND username=?"
        params.append(username)
    return df(sql + " ORDER BY id", tuple(params))


def to_excel(frame):
    buf = io.BytesIO()
    frame.to_excel(buf, index=False, sheet_name="Protokoll")
    return buf.getvalue()


def page_protocol_export(df, BASE_DIR):
    st.header("📜 Protokoll-Export")
    c1, c2, c3 = st.columns(3)
    start = c1.date_input("Von", value=date.today() - timedelta(days=30))
    end = c2.date_input("Bis", value=date.today())
    users = [""] + df("SELECT DISTINCT username FROM audit_log WHERE username IS NOT NULL ORDER BY username")["username"].tolist()
    user = c3.selectbox("Benutzer", users, format_func=lambda u: u or "alle")
    if start > end:
        st.error("'Von' liegt nach 'Bis'.")
        return
    rows = load_protocol(df, start, end, user)
    st.caption(f"{len(rows)} Einträge")
    st.dataframe(rows.astype(str), use_container_width=True, hide_index=True)
    if rows.empty:
        return
    name = f"protokoll_{start}_{end}"
    st.download_button("⬇️ CSV", rows.to_csv(index=False, sep=";").encode("utf-8-sig"), f"{name}.csv", "text/csv")
    st.download_button("⬇️ Excel", to_excel(rows), f"{name}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ── Passwort-Generator ───────────────────────────────────────────────────

AMBIGUOUS = set("0O1lI|`'\"\\")
SYMBOLS = "-_.!?#%+="


def generate_password(length=16, symbols=True):
    """Zufälliges Passwort (secrets), mind. je ein Klein-, Großbuchstabe, Ziffer (+ Sonderzeichen)."""
    length = max(length, crm_stage8.MIN_PASSWORD_LENGTH)
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits] + ([SYMBOLS] if symbols else [])
    groups = ["".join(ch for ch in g if ch not in AMBIGUOUS) for g in groups]
    alphabet = "".join(groups)
    while True:
        pw = [secrets.choice(g) for g in groups] + [secrets.choice(alphabet) for _ in range(length - len(groups))]
        secrets.SystemRandom().shuffle(pw)
        pw = "".join(pw)
        if crm_stage8.password_problem(pw, pw) is None:
            return pw


def set_user_password(run, hash_password, user_id, password):
    problem = crm_stage8.password_problem(password, password)
    if problem:
        return problem
    run("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), int(user_id)))
    return None


def page_password_generator(run, df, hash_password):
    st.header("🔑 Passwort-Generator")
    c1, c2 = st.columns(2)
    length = c1.slider("Länge", crm_stage8.MIN_PASSWORD_LENGTH, 40, 16)
    symbols = c2.checkbox("Sonderzeichen", value=True)
    if st.button("Neues Passwort") or "generated_pw" not in st.session_state:
        st.session_state["generated_pw"] = generate_password(length, symbols)
    pw = st.session_state["generated_pw"]
    st.code(pw, language=None)
    st.caption("Wird nirgends gespeichert, bis du es unten einem Benutzer zuweist. Nur über einen sicheren Weg weitergeben.")
    users = df("SELECT id, username FROM users WHERE active=1 ORDER BY username")
    if users.empty:
        return
    st.subheader("Einem Benutzer zuweisen")
    uid = st.selectbox("Benutzer", users["id"].tolist(),
                       format_func=lambda i: users.loc[users["id"] == i, "username"].iloc[0])
    ok = st.checkbox("Ich habe das Passwort notiert und gebe es dem Benutzer persönlich.")
    if st.button("Passwort setzen", disabled=not ok):
        problem = set_user_password(run, hash_password, uid, pw)
        if problem:
            st.error(problem)
        else:
            st.success("Passwort gesetzt.")
            st.session_state.pop("generated_pw", None)


# ── Updates ──────────────────────────────────────────────────────────────

APP_DIR = Path(__file__).resolve().parent


def installed_version(base=APP_DIR):
    text = (base / "pyproject.toml").read_text(encoding="utf-8") if (base / "pyproject.toml").exists() else ""
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else "unbekannt"


def git_commit(base=APP_DIR):
    """Aktueller Commit aus .git, ohne Git-Programm und ohne Netz; None ohne Git."""
    head = base / ".git" / "HEAD"
    if not head.exists():
        return None
    ref = head.read_text().strip()
    if ref.startswith("ref: "):
        target = base / ".git" / ref[5:]
        if target.exists():
            return target.read_text().strip()[:7]
        packed = base / ".git" / "packed-refs"
        if packed.exists():
            for line in packed.read_text().splitlines():
                if line.endswith(ref[5:]):
                    return line.split()[0][:7]
        return None
    return ref[:7]


def page_update_checker(get_setting, set_setting):
    st.header("⬆️ Updates")
    commit = git_commit()
    c1, c2 = st.columns(2)
    c1.metric("Version", installed_version())
    c2.metric("Stand (Commit)", commit or "ZIP-Installation")
    st.caption(f"Zuletzt geprüft: {get_setting('update_last_check', 'nie')}")
    st.markdown(
        "Das CRM sucht **nicht selbst im Internet** nach Updates (keine Daten nach außen).\n\n"
        "**So aktualisierst du:**\n"
        "1. Datensicherung erstellen (Backup-Manager).\n"
        "2. Git-Installation: im Programmordner `git pull`, dann `pip install -r requirements.txt`.\n"
        "   ZIP-Installation: neue ZIP entpacken und `INSTALL.py` ausführen – die Datenbank bleibt erhalten.\n"
        "3. CRM neu starten; Datenbank-Änderungen laufen automatisch (`python crm_stage8.py migrate`)."
    )
    if st.button("Als geprüft markieren"):
        set_setting("update_last_check", date.today().isoformat())
        st.success("Gespeichert.")
