"""SystemPlus-Seiten (nachgebaut, Stufe B): Liquidität, Validierung, Genehmigungen, Lieferscheine,
Schicht-Vorlagen, Backup-Verschlüsselung, Personalkosten, Hinweis-Center, Webhooks."""
import base64
import io
import json
import os
import sqlite3
import tempfile
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st


def _eur(value):
    return f"{float(value or 0):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _minutes(t):
    h, m = str(t or "0:0").split(":")[:2]
    return int(h) * 60 + int(m)


def shift_hours(start, end):
    """Dauer in Stunden; Nachtschicht über Mitternacht zählt richtig."""
    try:
        mins = _minutes(end) - _minutes(start)
    except ValueError:
        return 0.0
    return round((mins if mins > 0 else mins + 24 * 60) / 60, 2)


# ── Liquiditätsplanung ───────────────────────────────────────────────────

def liquidity_plan(df, start, weeks, opening):
    """Wochenweise: erwartete Eingänge (offene Rechnungen nach Fälligkeit) und Ausgänge (offene Ausgaben)."""
    end = start + timedelta(weeks=weeks) - timedelta(days=1)
    inc = df("""SELECT due_date AS d, SUM(gross_total-COALESCE(paid_amount,0)) AS v FROM invoices
                WHERE status IN ('offen','ueberfaellig') GROUP BY due_date""")
    out = df("""SELECT COALESCE(due_date, expense_date) AS d, SUM(gross_amount-COALESCE(paid_amount,0)) AS v FROM expenses
                WHERE paid_date IS NULL AND COALESCE(status,'') NOT IN ('bezahlt','storniert') GROUP BY 1""")
    rows, balance = [], float(opening)
    for w in range(weeks):
        ws, we = start + timedelta(weeks=w), start + timedelta(weeks=w, days=6)

        def total(frame, first=False):
            if frame.empty:
                return 0.0
            d = pd.to_datetime(frame["d"], errors="coerce").dt.date
            mask = (d >= ws) & (d <= we)
            if first:  # Überfälliges fließt in Woche 1
                mask |= d < start
            return float(frame.loc[mask, "v"].fillna(0).sum())

        i, o = total(inc, w == 0), total(out, w == 0)
        balance += i - o
        rows.append({"Woche": f"KW {ws.isocalendar()[1]} ({ws.strftime('%d.%m.')})", "Eingänge": round(i, 2),
                     "Ausgänge": round(o, 2), "Saldo": round(balance, 2)})
    return pd.DataFrame(rows), end


def page_liquidity_planning(df):
    st.header("💧 Liquiditätsplanung")
    c1, c2 = st.columns(2)
    opening = c1.number_input("Kontostand heute (€)", value=0.0, step=100.0)
    weeks = c2.slider("Wochen", 4, 26, 12)
    start = date.today() - timedelta(days=date.today().weekday())
    plan, _ = liquidity_plan(df, start, weeks, opening)
    st.line_chart(plan.set_index("Woche")["Saldo"])
    st.dataframe(plan.astype(str), use_container_width=True, hide_index=True)
    low = plan[plan["Saldo"] < 0]
    if not low.empty:
        st.error(f"Saldo wird negativ ab {low.iloc[0]['Woche']}.")
    st.caption("Grundlage: offene Rechnungen und offene Ausgaben mit Fälligkeit. Löhne und Daueraufträge separat einplanen.")


# ── Validierungs-Center ──────────────────────────────────────────────────

CHECKS = {
    "Kunden ohne E-Mail": "SELECT customer_no, company FROM customers WHERE COALESCE(TRIM(email),'')=''",
    "Kunden ohne Adresse": "SELECT customer_no, company FROM customers WHERE COALESCE(TRIM(street),'')='' OR COALESCE(TRIM(zip_city),'')=''",
    "Rechnungen ohne Positionen": "SELECT invoice_no, invoice_date FROM invoices i WHERE NOT EXISTS (SELECT 1 FROM invoice_items x WHERE x.invoice_id=i.id)",
    "Offene Rechnungen mit Fälligkeit in der Vergangenheit": "SELECT invoice_no, due_date FROM invoices WHERE status='offen' AND due_date < date('now')",
    "Aktive Mitarbeiter ohne Stundensatz": "SELECT employee_no, name FROM employees WHERE active=1 AND COALESCE(hourly_rate,0)=0",
    "Schichten (nächste 14 Tage) ohne Mitarbeiter": "SELECT shift_date, start_time, location FROM shifts WHERE employee_id IS NULL AND shift_date BETWEEN date('now') AND date('now','+14 day')",
    "Doppelte Kundennamen": "SELECT company, COUNT(*) AS anzahl FROM customers GROUP BY LOWER(TRIM(company)) HAVING COUNT(*)>1",
}


def run_checks(df):
    return {name: df(sql) for name, sql in CHECKS.items()}


def page_validation_center(run, df):
    st.header("✓ Validierungs-Center")
    results = run_checks(df)
    problems = {k: v for k, v in results.items() if not v.empty}
    st.metric("Prüfungen mit Befund", f"{len(problems)} / {len(results)}")
    for name, rows in results.items():
        icon = "⚠️" if not rows.empty else "✅"
        with st.expander(f"{icon} {name} ({len(rows)})", expanded=not rows.empty):
            if rows.empty:
                st.caption("Alles in Ordnung.")
            else:
                st.dataframe(rows.astype(str), use_container_width=True, hide_index=True)


# ── Genehmigungs-Workflow (Vier-Augen-Prinzip für Rechnungen) ────────────

def request_approval(run, df, invoice_id, requested_by):
    if not df("SELECT 1 FROM invoice_approvals WHERE invoice_id=? AND status='angefragt'", (int(invoice_id),)).empty:
        return "Für diese Rechnung läuft schon eine Anfrage."
    run("INSERT INTO invoice_approvals(invoice_id, requested_by, status) VALUES(?,?,'angefragt')", (int(invoice_id), requested_by))
    return None


def decide(run, df, approval_id, approver, approve, comment=""):
    row = df("SELECT requested_by, status FROM invoice_approvals WHERE id=?", (int(approval_id),))
    if row.empty or row.iloc[0]["status"] != "angefragt":
        return "Anfrage nicht offen."
    if row.iloc[0]["requested_by"] == approver:
        return "Vier-Augen-Prinzip: Wer angefragt hat, darf nicht selbst freigeben."
    run("UPDATE invoice_approvals SET status=?, approved_by=?, comments=?, decided_at=CURRENT_TIMESTAMP WHERE id=?",
        ("freigegeben" if approve else "abgelehnt", approver, comment, int(approval_id)))
    return None


def page_approval_workflow(run, df, log_action, current_user, get_setting, set_setting):
    st.header("✅ Genehmigungs-Workflow")
    me = (current_user() or {}).get("username", "")
    threshold = float(get_setting("approval_threshold", "1000") or 1000)
    new = st.number_input("Freigabe nötig ab Rechnungsbetrag (brutto, €)", value=threshold, step=100.0)
    if new != threshold and st.button("Schwelle speichern"):
        set_setting("approval_threshold", str(new))
        st.success("Gespeichert.")
    todo = df("""SELECT i.id, i.invoice_no, i.gross_total, COALESCE(c.company,'–') AS company FROM invoices i
                 LEFT JOIN customers c ON c.id=i.customer_id
                 WHERE i.gross_total>=? AND i.status IN ('offen','ueberfaellig')
                   AND NOT EXISTS (SELECT 1 FROM invoice_approvals a WHERE a.invoice_id=i.id)""", (threshold,))
    st.subheader(f"Ohne Freigabe ({len(todo)})")
    if not todo.empty:
        labels = {int(r.id): f"{r.invoice_no} · {r.company} · {_eur(r.gross_total)}" for r in todo.itertuples()}
        iid = st.selectbox("Rechnung", list(labels), format_func=labels.get)
        if st.button("Freigabe anfragen"):
            problem = request_approval(run, df, iid, me)
            if problem:
                st.error(problem)
            else:
                log_action("approval_request", labels[iid])
                st.success("Angefragt.")
    open_ = df("""SELECT a.id, i.invoice_no, i.gross_total, a.requested_by, a.requested_at FROM invoice_approvals a
                  JOIN invoices i ON i.id=a.invoice_id WHERE a.status='angefragt' ORDER BY a.id""")
    st.subheader(f"Offene Anfragen ({len(open_)})")
    for r in open_.itertuples():
        c1, c2, c3 = st.columns([3, 1, 1])
        c1.write(f"{r.invoice_no} · {_eur(r.gross_total)} · von {r.requested_by}")
        for col, ok, label in ((c2, True, "Freigeben"), (c3, False, "Ablehnen")):
            if col.button(label, key=f"ap{r.id}{ok}"):
                problem = decide(run, df, r.id, me, ok)
                if problem:
                    st.error(problem)
                else:
                    log_action("approval_" + ("ok" if ok else "no"), r.invoice_no)
                    st.rerun()


# ── Lieferscheine / Leistungsnachweise ───────────────────────────────────

def ensure_delivery_notes(run):
    run("""CREATE TABLE IF NOT EXISTS delivery_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, note_no TEXT UNIQUE NOT NULL, customer_id INTEGER,
        note_date TEXT NOT NULL, description TEXT, lines TEXT NOT NULL DEFAULT '[]',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def delivery_note_pdf(company, no, note_date, customer, description, lines):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
    from xml.sax.saxutils import escape

    s = getSampleStyleSheet()
    rows = [["Leistung", "Menge", "Einheit"]] + [[Paragraph(escape(str(l["text"])), s["Normal"]), f"{float(l['qty']):g}", escape(str(l["unit"]))]
                                                  for l in lines]
    story = [Paragraph(f"<b>{escape(company)}</b>", s["Normal"]), Spacer(1, 8 * mm),
             Paragraph(escape(customer or ""), s["Normal"]), Spacer(1, 8 * mm),
             Paragraph(f"<b>Lieferschein / Leistungsnachweis {escape(no)}</b>", s["Heading2"]),
             Paragraph(f"Datum: {escape(note_date)}", s["Normal"]), Paragraph(escape(description or ""), s["Normal"]),
             Spacer(1, 4 * mm), Table(rows, colWidths=[110 * mm, 25 * mm, 25 * mm]), Spacer(1, 20 * mm),
             Paragraph("Leistung erhalten: ______________________ (Datum, Unterschrift Kunde)", s["Normal"])]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm).build(story)
    return buf.getvalue()


def page_delivery_notes(run, df, next_number, log_action, get_setting, BASE_DIR):
    st.header("📦 Lieferscheine / Leistungsnachweise")
    ensure_delivery_notes(run)
    customers = df("SELECT id, company FROM customers ORDER BY company")
    with st.form("dn_new"):
        cid = st.selectbox("Kunde", customers["id"].tolist(),
                           format_func=lambda i: customers.loc[customers["id"] == i, "company"].iloc[0]) if not customers.empty else None
        note_date = st.date_input("Datum", value=date.today())
        description = st.text_input("Einsatz / Beschreibung")
        lines_df = st.data_editor(pd.DataFrame([{"text": "", "qty": 1.0, "unit": "Std."}]), num_rows="dynamic", key="dn_lines")
        if st.form_submit_button("Anlegen") and cid is not None:
            lines = [{"text": str(r["text"]), "qty": float(r["qty"] or 0), "unit": str(r["unit"] or "")}
                     for _, r in lines_df.iterrows() if str(r["text"] or "").strip()]
            if not lines:
                st.error("Mindestens eine Position.")
            else:
                no = next_number("delivery_notes", "note_no", "LS-")
                run("INSERT INTO delivery_notes(note_no, customer_id, note_date, description, lines) VALUES(?,?,?,?,?)",
                    (no, int(cid), note_date.isoformat(), description, json.dumps(lines, ensure_ascii=False)))
                log_action("delivery_note", no)
                st.success(f"{no} angelegt.")
    notes = df("""SELECT d.id, d.note_no, d.note_date, d.description, d.lines, COALESCE(c.company,'') AS company
                  FROM delivery_notes d LEFT JOIN customers c ON c.id=d.customer_id ORDER BY d.id DESC LIMIT 100""")
    for r in notes.itertuples():
        pdf = delivery_note_pdf(get_setting("company_name", "Byblos Sicherheit") or "Byblos Sicherheit", r.note_no, r.note_date,
                                r.company, r.description, json.loads(r.lines or "[]"))
        st.download_button(f"📄 {r.note_no} · {r.company} · {r.note_date}", pdf, file_name=f"{r.note_no}.pdf",
                           mime="application/pdf", key=f"dn{r.id}")


# ── Schicht-Vorlagen ─────────────────────────────────────────────────────

def ensure_shift_templates(run):
    run("""CREATE TABLE IF NOT EXISTS shift_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
        customer_id INTEGER, location TEXT, shift_type TEXT, weekdays TEXT NOT NULL DEFAULT '0,1,2,3,4',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def apply_template(run, df, template_id, week_monday):
    """Legt die Schichten der Vorlage für eine Woche an; vorhandene gleiche Schichten werden übersprungen."""
    t = df("SELECT * FROM shift_templates WHERE id=?", (int(template_id),)).iloc[0]
    created = 0
    for wd in [int(x) for x in str(t["weekdays"]).split(",") if x.strip().isdigit()]:
        day = (week_monday + timedelta(days=wd)).isoformat()
        exists = df("""SELECT 1 FROM shifts WHERE shift_date=? AND start_time=? AND end_time=?
                       AND COALESCE(customer_id,0)=COALESCE(?,0) AND COALESCE(location,'')=COALESCE(?,'')""",
                    (day, t["start_time"], t["end_time"], t["customer_id"], t["location"]))
        if exists.empty:
            run("""INSERT INTO shifts(shift_date, start_time, end_time, customer_id, location, shift_type, status)
                   VALUES(?,?,?,?,?,?,'geplant')""",
                (day, t["start_time"], t["end_time"], None if pd.isna(t["customer_id"]) else int(t["customer_id"]),
                 t["location"], t["shift_type"]))
            created += 1
    return created


def page_shift_templates(run, df, log_action):
    st.header("📋 Schicht-Vorlagen")
    ensure_shift_templates(run)
    days = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    customers = df("SELECT id, company FROM customers ORDER BY company")
    with st.form("tpl_new"):
        name = st.text_input("Name der Vorlage")
        c1, c2 = st.columns(2)
        start = c1.text_input("Beginn (HH:MM)", "06:00")
        end = c2.text_input("Ende (HH:MM)", "14:00")
        cid = st.selectbox("Kunde", [None] + customers["id"].tolist(),
                           format_func=lambda i: "–" if i is None else customers.loc[customers["id"] == i, "company"].iloc[0])
        location = st.text_input("Ort")
        wds = st.multiselect("Wochentage", list(range(7)), default=[0, 1, 2, 3, 4], format_func=lambda i: days[i])
        if st.form_submit_button("Speichern"):
            try:
                ok = name.strip() and wds and shift_hours(start, end) > 0 and _minutes(start) >= 0
            except ValueError:
                ok = False
            if not ok:
                st.error("Name, Wochentage und Zeiten im Format HH:MM angeben.")
            else:
                run("INSERT INTO shift_templates(name, start_time, end_time, customer_id, location, weekdays) VALUES(?,?,?,?,?,?)",
                    (name.strip(), start, end, cid, location, ",".join(map(str, sorted(wds)))))
                log_action("shift_template", name)
                st.success("Vorlage gespeichert.")
    tpls = df("SELECT id, name, start_time, end_time, weekdays FROM shift_templates ORDER BY name")
    if tpls.empty:
        st.info("Noch keine Vorlagen.")
        return
    st.dataframe(tpls.drop(columns=["id"]).astype(str), use_container_width=True, hide_index=True)
    tid = st.selectbox("Vorlage anwenden", tpls["id"].tolist(), format_func=lambda i: tpls.loc[tpls["id"] == i, "name"].iloc[0])
    week = st.date_input("Woche (beliebiger Tag)", value=date.today() + timedelta(days=7))
    if st.button("Schichten anlegen"):
        monday = week - timedelta(days=week.weekday())
        n = apply_template(run, df, tid, monday)
        log_action("shift_template_apply", f"{tid} {monday}")
        st.success(f"{n} Schicht(en) angelegt (ohne Mitarbeiter – im Dienstplan besetzen).")


# ── Backup-Verschlüsselung ───────────────────────────────────────────────

MAGIC = b"BYBLOSENC1"
ITERATIONS = 390_000


def _fernet(password, salt):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8"))))


def encrypt_bytes(data, password):
    salt = os.urandom(16)
    return MAGIC + salt + _fernet(password, salt).encrypt(data)


def decrypt_bytes(blob, password):
    from cryptography.fernet import InvalidToken
    if not blob.startswith(MAGIC):
        raise ValueError("Keine verschlüsselte Byblos-Sicherung.")
    salt, token = blob[len(MAGIC):len(MAGIC) + 16], blob[len(MAGIC) + 16:]
    try:
        return _fernet(password, salt).decrypt(token)
    except InvalidToken:
        raise ValueError("Falsches Passwort oder beschädigte Datei.") from None


def snapshot_db(db_path):
    """Konsistente Kopie der laufenden DB (SQLite-Backup-API) als Bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "copy.db"
        with sqlite3.connect(db_path) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        return target.read_bytes()


def page_backup_encryption(run, df, BASE_DIR):
    st.header("🔐 Backup-Verschlüsselung")
    db_path = Path(BASE_DIR) / "byblos_crm.db"
    st.caption("AES-Verschlüsselung (Fernet) mit Passwort. Ohne Passwort ist die Sicherung nicht wiederherstellbar – "
               "das Passwort wird nirgends gespeichert.")
    pw = st.text_input("Passwort (mind. 12 Zeichen)", type="password")
    pw2 = st.text_input("Passwort wiederholen", type="password")
    if st.button("Verschlüsselte Sicherung erstellen"):
        if len(pw) < 12 or pw != pw2:
            st.error("Passwörter stimmen nicht überein oder sind zu kurz.")
        elif not db_path.exists():
            st.error("Datenbank nicht gefunden.")
        else:
            st.session_state["enc_backup"] = encrypt_bytes(snapshot_db(db_path), pw)
            run("INSERT INTO backup_encryption_keys(key_name, key_hash) VALUES(?, ?)",
                (f"Sicherung {datetime.now():%Y-%m-%d %H:%M}", "nicht gespeichert"))
    if st.session_state.get("enc_backup"):
        st.download_button("⬇️ Sicherung herunterladen", st.session_state["enc_backup"],
                           file_name=f"byblos_backup_{date.today()}.byblosenc", mime="application/octet-stream")
    st.subheader("Prüfen / entschlüsseln")
    up = st.file_uploader("Verschlüsselte Sicherung", type=["byblosenc"])
    upw = st.text_input("Passwort der Sicherung", type="password", key="dec_pw")
    if up and upw and st.button("Entschlüsseln"):
        try:
            plain = decrypt_bytes(up.getvalue(), upw)
        except ValueError as e:
            st.error(str(e))
        else:
            st.success("Sicherung ist lesbar. Zum Wiederherstellen die Datei speichern und im Backup-Manager einspielen.")
            st.download_button("⬇️ Entschlüsselte Datenbank", plain, file_name="byblos_crm_wiederhergestellt.db")


# ── Personalkosten ───────────────────────────────────────────────────────

def personnel_costs(df, month):
    shifts = df("""SELECT e.id, e.name, COALESCE(e.hourly_rate,0) AS rate, s.start_time, s.end_time FROM shifts s
                   JOIN employees e ON e.id=s.employee_id WHERE substr(s.shift_date,1,7)=?
                   UNION ALL
                   SELECT e.id, e.name, COALESCE(e.hourly_rate,0), f.start_time, f.end_time FROM field_shifts f
                   JOIN employees e ON e.id=f.employee_id WHERE substr(f.shift_date,1,7)=?""", (month, month))
    if shifts.empty:
        planned = pd.DataFrame(columns=["id", "name", "Stunden", "Plankosten"])
    else:
        shifts["Stunden"] = [shift_hours(a, b) for a, b in zip(shifts["start_time"], shifts["end_time"])]
        shifts["Plankosten"] = shifts["Stunden"] * shifts["rate"]
        planned = shifts.groupby(["id", "name"], as_index=False)[["Stunden", "Plankosten"]].sum()
    payroll = df("""SELECT employee_id AS id, SUM(gross_salary) AS Brutto, SUM(COALESCE(employer_contribution,0)) AS AG_Anteil
                    FROM payroll_records WHERE payroll_month=? GROUP BY employee_id""", (month,))
    out = planned.merge(payroll, on="id", how="outer")
    if out.empty:
        return out
    names = df("SELECT id, name FROM employees")
    out = out.drop(columns=["name"], errors="ignore").merge(names, on="id", how="left").fillna(0)
    out["Kosten gesamt"] = out.apply(lambda r: r["Brutto"] + r["AG_Anteil"] if r["Brutto"] else r["Plankosten"], axis=1)
    return out[["name", "Stunden", "Plankosten", "Brutto", "AG_Anteil", "Kosten gesamt"]].round(2)


def page_personnel_costs(df):
    st.header("💼 Personalkosten")
    month = st.text_input("Monat (JJJJ-MM)", value=date.today().strftime("%Y-%m"))
    table = personnel_costs(df, month)
    if table.empty:
        st.info("Keine Schichten oder Lohnabrechnungen in diesem Monat.")
        return
    st.metric("Kosten gesamt", _eur(table["Kosten gesamt"].sum()))
    st.dataframe(table.astype(str), use_container_width=True, hide_index=True)
    st.caption("Mit Lohnabrechnung: Brutto + Arbeitgeberanteil. Sonst: geplante Stunden × Stundensatz.")


# ── Hinweis-Center ───────────────────────────────────────────────────────

def refresh_notifications(run, df):
    """Erzeugt fehlende Hinweise (je Ereignis nur einmal)."""
    found = []
    for r in df("SELECT id, invoice_no, due_date FROM invoices WHERE status='ueberfaellig'").itertuples():
        found.append(("invoice", r.id, "warning", f"Rechnung {r.invoice_no} überfällig", f"fällig seit {r.due_date}"))
    for r in df("""SELECT id, shift_date, start_time, location FROM shifts WHERE employee_id IS NULL
                   AND shift_date BETWEEN date('now') AND date('now','+7 day')""").itertuples():
        found.append(("shift", r.id, "warning", f"Schicht {r.shift_date} {r.start_time} unbesetzt", r.location or ""))
    new = 0
    for ref_type, ref_id, level, title, msg in found:
        if df("SELECT 1 FROM notifications WHERE ref_type=? AND ref_id=?", (ref_type, int(ref_id))).empty:
            run("INSERT INTO notifications(type, level, title, message, ref_type, ref_id, read, dismissed) VALUES(?,?,?,?,?,?,0,0)",
                ("auto", level, title, msg, ref_type, int(ref_id)))
            new += 1
    return new


def page_notifications_bell(run, df, current_user):
    st.header("🔔 Hinweis-Center")
    refresh_notifications(run, df)
    items = df("SELECT id, created_at, level, title, message, read FROM notifications WHERE COALESCE(dismissed,0)=0 ORDER BY id DESC")
    st.metric("Ungelesen", int((items["read"] == 0).sum()) if not items.empty else 0)
    if items.empty:
        st.success("Keine offenen Hinweise.")
        return
    if st.button("Alle als gelesen markieren"):
        run("UPDATE notifications SET read=1 WHERE COALESCE(dismissed,0)=0")
        st.rerun()
    for r in items.itertuples():
        c1, c2 = st.columns([5, 1])
        c1.write(f"{'🔴' if not r.read else '⚪'} **{r.title}** – {r.message or ''}")
        if c2.button("Erledigt", key=f"nt{r.id}"):
            run("UPDATE notifications SET dismissed=1, read=1 WHERE id=?", (int(r.id),))
            st.rerun()


# ── Webhooks ─────────────────────────────────────────────────────────────

EVENTS = ["rechnung_bezahlt", "schicht_unbesetzt", "test"]


def ensure_webhooks(run):
    run("""CREATE TABLE IF NOT EXISTS webhooks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL, event TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 0, last_status TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def valid_webhook_url(url):
    u = urllib.parse.urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname:
        return "Nur https://-Adressen."
    host = u.hostname.lower()
    if host in ("localhost",) or host.endswith(".local") or host.replace(".", "").isdigit():
        return "Keine lokalen Adressen oder IP-Adressen."
    return None


def send_webhook(url, event, payload, timeout=10):
    body = json.dumps({"event": event, "sent_at": datetime.now().isoformat(timespec="seconds"), "data": payload}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                          "User-Agent": "ByblosCRM-Webhook"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return f"HTTP {resp.status}"
    except Exception as e:  # Netzfehler sollen die App nicht stoppen
        return f"Fehler: {e.__class__.__name__}"


def page_webhooks(run, df, log_action):
    st.header("🔗 Webhooks")
    ensure_webhooks(run)
    st.warning("Webhooks schicken Daten an fremde Server. Nur Dienste eintragen, mit denen ein "
               "Auftragsverarbeitungsvertrag (DSGVO) besteht. Neue Webhooks sind zunächst inaktiv.")
    with st.form("wh_new"):
        name = st.text_input("Name")
        url = st.text_input("URL (https://…)")
        event = st.selectbox("Ereignis", EVENTS)
        if st.form_submit_button("Anlegen"):
            problem = valid_webhook_url(url) or (None if name.strip() else "Name fehlt.")
            if problem:
                st.error(problem)
            else:
                run("INSERT INTO webhooks(name, url, event) VALUES(?,?,?)", (name.strip(), url.strip(), event))
                log_action("webhook_new", name)
                st.success("Angelegt (inaktiv).")
    hooks = df("SELECT id, name, url, event, active, last_status FROM webhooks ORDER BY id")
    for h in hooks.itertuples():
        c1, c2, c3 = st.columns([4, 1, 1])
        c1.write(f"**{h.name}** · {h.event} · {h.url} · {'aktiv' if h.active else 'inaktiv'} · {h.last_status or '–'}")
        if c2.button("Aus" if h.active else "Ein", key=f"wht{h.id}"):
            run("UPDATE webhooks SET active=? WHERE id=?", (0 if h.active else 1, int(h.id)))
            log_action("webhook_toggle", h.name)
            st.rerun()
        if c3.button("Test", key=f"whs{h.id}"):
            status = send_webhook(h.url, "test", {"hinweis": "Testnachricht ohne Kundendaten"})
            run("UPDATE webhooks SET last_status=? WHERE id=?", (status, int(h.id)))
            st.info(status)
    st.caption("Aktuell lösen nur Test-Nachrichten aus; Ereignisse werden in einer späteren Stufe angebunden.")
