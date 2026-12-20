"""Druckansicht Dienstplan und interne Nachrichten (nachgebaut, Stufe A)."""
from datetime import date, timedelta
from html import escape

import streamlit as st

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

SCHEDULE_SQL = """
SELECT s.shift_date AS datum, s.start_time AS von, s.end_time AS bis,
       COALESCE(e.name, 'unbesetzt') AS mitarbeiter,
       COALESCE(c.company, s.location, '') AS ort, COALESCE(s.shift_type, '') AS art
FROM shifts s
LEFT JOIN employees e ON e.id = s.employee_id
LEFT JOIN customers c ON c.id = s.customer_id
WHERE s.shift_date BETWEEN ? AND ?
UNION ALL
SELECT f.shift_date, f.start_time, f.end_time, COALESCE(e.name, 'unbesetzt'),
       COALESCE(o.name, ''), COALESCE(f.service_type, '')
FROM field_shifts f
LEFT JOIN employees e ON e.id = f.employee_id
LEFT JOIN objects o ON o.id = f.object_id
WHERE f.shift_date BETWEEN ? AND ?
ORDER BY 1, 2
"""


def week_start(day):
    return day - timedelta(days=day.weekday())


def load_schedule(df, start):
    end = start + timedelta(days=6)
    return df(SCHEDULE_SQL, (start.isoformat(), end.isoformat(), start.isoformat(), end.isoformat()))


def schedule_html(rows, start):
    """Druckfertiges HTML (alle Werte escaped)."""
    end = start + timedelta(days=6)
    body = []
    for i in range(7):
        day = start + timedelta(days=i)
        day_rows = rows[rows["datum"] == day.isoformat()] if not rows.empty else rows
        body.append(f"<h2>{WEEKDAYS[i]} {day.strftime('%d.%m.%Y')}</h2>")
        if day_rows.empty:
            body.append("<p class='leer'>keine Schichten</p>")
            continue
        body.append("<table><tr><th>Von</th><th>Bis</th><th>Mitarbeiter</th><th>Ort</th><th>Art</th></tr>")
        for _, r in day_rows.iterrows():
            cells = "".join(f"<td>{escape(str(r[k] or ''))}</td>" for k in ("von", "bis", "mitarbeiter", "ort", "art"))
            body.append(f"<tr>{cells}</tr>")
        body.append("</table>")
    return (
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        f"<title>Dienstplan {start.strftime('%d.%m.')}–{end.strftime('%d.%m.%Y')}</title>"
        "<style>body{font-family:sans-serif;margin:16mm}table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #999;padding:4px 6px;text-align:left}h2{margin:14px 0 4px;font-size:15px}"
        ".leer{color:#777}@media print{h2{page-break-after:avoid}}</style></head><body>"
        f"<h1>Dienstplan KW {start.isocalendar()[1]} ({start.strftime('%d.%m.')}–{end.strftime('%d.%m.%Y')})</h1>"
        + "".join(body) + "</body></html>"
    )


def page_print_schedule(df):
    st.header("🖨️ Druckansicht Dienstplan")
    picked = st.date_input("Woche (beliebiger Tag)", value=date.today())
    start = week_start(picked)
    rows = load_schedule(df, start)
    st.caption(f"KW {start.isocalendar()[1]}: {start.strftime('%d.%m.')} – {(start + timedelta(days=6)).strftime('%d.%m.%Y')} · {len(rows)} Schichten")
    if rows.empty:
        st.info("Keine Schichten in dieser Woche.")
    else:
        st.dataframe(rows.astype(str), use_container_width=True, hide_index=True)
    st.download_button("📄 Druckversion herunterladen (HTML, im Browser drucken)",
                       schedule_html(rows, start).encode("utf-8"),
                       file_name=f"dienstplan_{start.isoformat()}.html", mime="text/html")


# ── Interne Nachrichten ──────────────────────────────────────────────────

ALL = ""  # recipient '' = an alle


def ensure_chat_table(run):
    run("""CREATE TABLE IF NOT EXISTS internal_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        sender TEXT NOT NULL, recipient TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL, read_at TEXT)""")


def send_message(run, sender, recipient, text):
    text = (text or "").strip()
    if not text:
        return "Nachricht ist leer."
    if len(text) > 2000:
        return "Nachricht ist zu lang (max. 2000 Zeichen)."
    run("INSERT INTO internal_messages(sender, recipient, message) VALUES(?,?,?)", (sender, recipient or ALL, text))
    return None


def inbox(df, username):
    return df("""SELECT id, created_at AS Zeit, sender AS Von,
                        CASE recipient WHEN '' THEN 'alle' ELSE recipient END AS An,
                        message AS Nachricht, read_at
                 FROM internal_messages WHERE recipient IN (?, '') OR sender=?
                 ORDER BY id DESC LIMIT 200""", (username, username))


def mark_read(run, username):
    run("UPDATE internal_messages SET read_at=CURRENT_TIMESTAMP WHERE recipient=? AND read_at IS NULL", (username,))


def page_internal_chat(run, df, current_user):
    st.header("💬 Interne Nachrichten")
    ensure_chat_table(run)
    me = (current_user() or {}).get("username", "")
    if not me:
        st.warning("Bitte anmelden.")
        return
    users = [u for u in df("SELECT username FROM users WHERE active=1 ORDER BY username")["username"].tolist() if u != me]
    with st.form("chat_send", clear_on_submit=True):
        to = st.selectbox("An", ["alle"] + users)
        text = st.text_area("Nachricht", max_chars=2000)
        if st.form_submit_button("Senden"):
            problem = send_message(run, me, "" if to == "alle" else to, text)
            if problem:
                st.error(problem)
            else:
                st.success("Gesendet.")
    msgs = inbox(df, me)
    unread = int(((msgs["read_at"].isna()) & (msgs["An"] == me)).sum()) if not msgs.empty else 0
    st.subheader(f"Verlauf ({unread} ungelesen)")
    if msgs.empty:
        st.info("Noch keine Nachrichten.")
    else:
        st.dataframe(msgs.drop(columns=["id", "read_at"]).astype(str), use_container_width=True, hide_index=True)
    mark_read(run, me)
