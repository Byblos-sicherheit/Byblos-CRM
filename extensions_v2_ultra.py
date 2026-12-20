"""Ultra-Seiten (nachgebaut, Stufe C): Stempeluhr, Mahngebühren, CRM-Assistent (lokal), Executive Summary,
Onboarding-Assistent. Keine Daten verlassen den Rechner."""
import io
import re
from datetime import date, datetime

import pandas as pd
import streamlit as st


def _eur(value):
    return f"{float(value or 0):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


# ── Stempeluhr ───────────────────────────────────────────────────────────

def ensure_checkins(run):
    run("""CREATE TABLE IF NOT EXISTS gps_checkins (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL, employee_id INTEGER, object_id INTEGER,
        kind TEXT NOT NULL CHECK(kind IN ('kommen','gehen')), checkin_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        lat REAL, lon REAL, note TEXT)""")


def last_stamp(df, username):
    rows = df("SELECT kind, checkin_time FROM gps_checkins WHERE username=? ORDER BY id DESC LIMIT 1", (username,))
    return None if rows.empty else rows.iloc[0]


def stamp(run, df, username, employee_id, object_id, kind, note=""):
    last = last_stamp(df, username)
    if kind == "kommen" and last is not None and last["kind"] == "kommen":
        return "Du bist schon eingestempelt."
    if kind == "gehen" and (last is None or last["kind"] != "kommen"):
        return "Du bist nicht eingestempelt."
    run("INSERT INTO gps_checkins(username, employee_id, object_id, kind, note) VALUES(?,?,?,?,?)",
        (username, employee_id, object_id, kind, (note or "")[:300]))
    return None


def worked_today(df, username, today=None):
    day = (today or date.today()).isoformat()
    rows = df("SELECT kind, checkin_time FROM gps_checkins WHERE username=? AND substr(checkin_time,1,10)=? ORDER BY id",
              (username, day))
    total, start = 0.0, None
    for r in rows.itertuples():
        t = datetime.fromisoformat(str(r.checkin_time).replace(" ", "T"))
        if r.kind == "kommen":
            start = t
        elif start:
            total += (t - start).total_seconds() / 3600
            start = None
    return round(total, 2)


def page_gps_checkin(run, df, log_action, current_user):
    st.header("📍 Stempeluhr")
    ensure_checkins(run)
    user = current_user() or {}
    me = user.get("username", "")
    if not me:
        st.warning("Bitte anmelden.")
        return
    st.caption("Datenschutz: Es wird nur der Zeitpunkt und das gewählte Objekt gespeichert – kein Standort, keine "
               "Dauerortung. Eine Ortung per Gerät bräuchte Einwilligung bzw. Betriebsvereinbarung.")
    emp = df("SELECT employee_id FROM users WHERE username=?", (me,))
    employee_id = None if emp.empty or pd.isna(emp.iloc[0, 0]) else int(emp.iloc[0, 0])
    objects = df("SELECT id, name FROM objects WHERE COALESCE(active,1)=1 ORDER BY name")
    oid = st.selectbox("Objekt", [None] + objects["id"].tolist(),
                       format_func=lambda i: "–" if i is None else objects.loc[objects["id"] == i, "name"].iloc[0])
    note = st.text_input("Notiz (optional)")
    last = last_stamp(df, me)
    st.info("Status: " + ("eingestempelt seit " + str(last["checkin_time"]) if last is not None and last["kind"] == "kommen"
                          else "ausgestempelt"))
    c1, c2 = st.columns(2)
    for col, kind, label in ((c1, "kommen", "🟢 Kommen"), (c2, "gehen", "🔴 Gehen")):
        if col.button(label):
            problem = stamp(run, df, me, employee_id, oid, kind, note)
            if problem:
                st.error(problem)
            else:
                log_action("stamp_" + kind, me)
                st.rerun()
    st.metric("Heute gearbeitet", f"{worked_today(df, me):.2f} h")
    mine = df("SELECT checkin_time AS Zeit, kind AS Art, note AS Notiz FROM gps_checkins WHERE username=? ORDER BY id DESC LIMIT 20", (me,))
    st.dataframe(mine.astype(str), use_container_width=True, hide_index=True)


# ── Mahngebühren / Verzugszinsen (§ 288 BGB) ─────────────────────────────

B2B_POINTS, B2C_POINTS, B2B_FLAT = 9.0, 5.0, 40.0


def ensure_late_fees(run):
    run("""CREATE TABLE IF NOT EXISTS late_fees (
        id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL, calc_date TEXT NOT NULL,
        days_late INTEGER, open_amount REAL, interest REAL, flat_fee REAL, total REAL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def late_fee(open_amount, due, today, base_rate, b2b=True):
    """Verzugszinsen + Pauschale. base_rate = Basiszinssatz in % (von der Bundesbank, halbjährlich)."""
    days = max((today - due).days, 0)
    if days == 0 or open_amount <= 0:
        return {"days": 0, "interest": 0.0, "flat": 0.0, "total": 0.0}
    rate = base_rate + (B2B_POINTS if b2b else B2C_POINTS)
    interest = round(open_amount * rate / 100 * days / 365, 2)
    flat = B2B_FLAT if b2b else 0.0
    return {"days": days, "interest": interest, "flat": flat, "total": round(interest + flat, 2)}


def page_late_fees(run, df, log_action, refresh_invoice_totals):
    st.header("⚠️ Mahngebühren & Verzugszinsen")
    ensure_late_fees(run)
    st.caption("§ 288 BGB: Geschäftskunden Basiszinssatz + 9 Prozentpunkte und 40 € Pauschale, Verbraucher + 5 Punkte. "
               "Den aktuellen Basiszinssatz bei der Deutschen Bundesbank nachsehen. Die Rechnung selbst wird nicht verändert.")
    base_rate = st.number_input("Basiszinssatz in % (aktuellen Wert eintragen)", value=None, step=0.01, format="%.2f")
    b2b = st.radio("Kundenart", ["Geschäftskunde", "Verbraucher"], horizontal=True) == "Geschäftskunde"
    if base_rate is None:
        st.info("Bitte zuerst den aktuellen Basiszinssatz eintragen.")
        return
    today = date.today()
    inv = df("""SELECT i.id, i.invoice_no, i.due_date, i.gross_total-COALESCE(i.paid_amount,0) AS open_amount,
                       COALESCE(c.company,'–') AS company FROM invoices i LEFT JOIN customers c ON c.id=i.customer_id
                WHERE i.status IN ('offen','ueberfaellig') AND i.due_date < ? ORDER BY i.due_date""", (today.isoformat(),))
    if inv.empty:
        st.success("Keine überfälligen Rechnungen.")
        return
    rows = []
    for r in inv.itertuples():
        try:
            due = date.fromisoformat(str(r.due_date)[:10])
        except ValueError:
            continue
        fee = late_fee(float(r.open_amount or 0), due, today, float(base_rate), b2b)
        rows.append({"id": r.id, "Rechnung": r.invoice_no, "Kunde": r.company, "Tage": fee["days"], "Offen": float(r.open_amount),
                     "Zinsen": fee["interest"], "Pauschale": fee["flat"], "Summe": fee["total"]})
    table = pd.DataFrame(rows)
    st.dataframe(table.drop(columns=["id"]).astype(str), use_container_width=True, hide_index=True)
    if st.button("Berechnung speichern (für Mahnung)"):
        for r in rows:
            run("""INSERT INTO late_fees(invoice_id, calc_date, days_late, open_amount, interest, flat_fee, total)
                   VALUES(?,?,?,?,?,?,?)""", (int(r["id"]), today.isoformat(), r["Tage"], r["Offen"], r["Zinsen"], r["Pauschale"], r["Summe"]))
        log_action("late_fees_calc", f"{len(rows)} Rechnungen")
        st.success("Gespeichert.")


# ── CRM-Assistent (lokal, ohne KI-Dienst) ────────────────────────────────

INTENTS = [
    (r"überfällig|ueberfaellig|mahn", "overdue"),
    (r"offen|unbezahlt|außenstände|aussenstaende", "open"),
    (r"umsatz|einnahmen", "revenue"),
    (r"unbesetzt|nicht besetzt|ohne mitarbeiter", "unfilled"),
    (r"schicht|dienst", "shifts_today"),
    (r"kunden?", "customers"),
    (r"mitarbeiter|personal", "employees"),
]


def answer(df, question):
    q = (question or "").lower()
    intent = next((name for pattern, name in INTENTS if re.search(pattern, q)), None)
    month = date.today().strftime("%Y-%m")
    if intent == "overdue":
        r = df("SELECT COUNT(*) n, COALESCE(SUM(gross_total-COALESCE(paid_amount,0)),0) s FROM invoices WHERE status='ueberfaellig'").iloc[0]
        return f"{int(r.n)} überfällige Rechnung(en), zusammen {_eur(r.s)}."
    if intent == "open":
        r = df("SELECT COUNT(*) n, COALESCE(SUM(gross_total-COALESCE(paid_amount,0)),0) s FROM invoices WHERE status IN ('offen','ueberfaellig')").iloc[0]
        return f"{int(r.n)} offene Rechnung(en), zusammen {_eur(r.s)}."
    if intent == "revenue":
        s = df("SELECT COALESCE(SUM(gross_total),0) s FROM invoices WHERE substr(invoice_date,1,7)=?", (month,)).iloc[0, 0]
        return f"Umsatz (Rechnungen brutto) im {month}: {_eur(s)}."
    if intent == "unfilled":
        n = df("SELECT COUNT(*) FROM shifts WHERE employee_id IS NULL AND shift_date BETWEEN date('now') AND date('now','+7 day')").iloc[0, 0]
        return f"{int(n)} unbesetzte Schicht(en) in den nächsten 7 Tagen."
    if intent == "shifts_today":
        n = df("SELECT COUNT(*) FROM shifts WHERE shift_date=date('now')").iloc[0, 0]
        return f"Heute sind {int(n)} Schicht(en) geplant."
    if intent == "customers":
        return f"Es gibt {int(df('SELECT COUNT(*) FROM customers').iloc[0, 0])} Kunden."
    if intent == "employees":
        return f"Es gibt {int(df('SELECT COUNT(*) FROM employees WHERE active=1').iloc[0, 0])} aktive Mitarbeiter."
    return ("Das kann ich noch nicht beantworten. Frag z. B. nach: offene Rechnungen, überfällige Rechnungen, "
            "Umsatz, Schichten heute, unbesetzte Schichten, Kunden, Mitarbeiter.")


def page_ai_chatbot(df):
    st.header("🤖 CRM-Assistent")
    st.caption("Beantwortet Fragen direkt aus deiner Datenbank – ohne KI-Dienst, es verlässt nichts den Rechner.")
    st.session_state.setdefault("assistant_log", [])
    q = st.chat_input("Frage stellen, z. B. „Welche Rechnungen sind überfällig?“")
    if q:
        st.session_state["assistant_log"].append((q, answer(df, q)))
    for question, reply in st.session_state["assistant_log"][-20:]:
        st.chat_message("user").write(question)
        st.chat_message("assistant").write(reply)


# ── Executive Summary ────────────────────────────────────────────────────

def summary_figures(df, today=None):
    today = today or date.today()
    year, month = str(today.year), today.strftime("%Y-%m")
    one = lambda sql, p=(): float(df(sql, p).iloc[0, 0] or 0)
    return {
        "Umsatz lfd. Jahr": one("SELECT SUM(gross_total) FROM invoices WHERE substr(invoice_date,1,4)=?", (year,)),
        "Umsatz lfd. Monat": one("SELECT SUM(gross_total) FROM invoices WHERE substr(invoice_date,1,7)=?", (month,)),
        "Offene Posten": one("SELECT SUM(gross_total-COALESCE(paid_amount,0)) FROM invoices WHERE status IN ('offen','ueberfaellig')"),
        "davon überfällig": one("SELECT SUM(gross_total-COALESCE(paid_amount,0)) FROM invoices WHERE status='ueberfaellig'"),
        "Ausgaben lfd. Monat": one("SELECT SUM(gross_amount) FROM expenses WHERE substr(expense_date,1,7)=?", (month,)),
        "Angebote offen": one("SELECT COUNT(*) FROM offers WHERE status IN ('offen','gesendet')"),
        "Unbesetzte Schichten (7 Tage)": one("SELECT COUNT(*) FROM shifts WHERE employee_id IS NULL "
                                             "AND shift_date BETWEEN date('now') AND date('now','+7 day')"),
    }


def page_executive_summary(df, get_setting, BASE_DIR):
    st.header("📈 Executive Summary")
    figures = summary_figures(df)
    cols = st.columns(3)
    for i, (label, value) in enumerate(figures.items()):
        counts = label.startswith(("Angebote", "Unbesetzte"))
        cols[i % 3].metric(label, f"{int(value)}" if counts else _eur(value))
    top = df("""SELECT COALESCE(c.company,'–') AS Kunde, ROUND(SUM(i.gross_total),2) AS Umsatz FROM invoices i
                LEFT JOIN customers c ON c.id=i.customer_id WHERE substr(i.invoice_date,1,4)=?
                GROUP BY i.customer_id ORDER BY Umsatz DESC LIMIT 5""", (str(date.today().year),))
    st.subheader("Top-Kunden (Jahr)")
    st.dataframe(top.astype(str), use_container_width=True, hide_index=True)
    lines = [f"{k}: {v:,.2f}" for k, v in figures.items()] + ["", "Top-Kunden:"] + \
            [f"  {r.Kunde}: {r.Umsatz}" for r in top.itertuples()]
    st.download_button("⬇️ Zusammenfassung (Text)", "\n".join(lines).encode("utf-8"),
                       file_name=f"executive_summary_{date.today()}.txt", mime="text/plain")


# ── Onboarding-Assistent ─────────────────────────────────────────────────

def setup_status(df, get_setting, verify_default_password=None):
    """Liste (Schritt, erledigt, Hinweis) aus dem tatsächlichen Datenbestand."""
    n = lambda sql: int(df(sql).iloc[0, 0] or 0)
    steps = [
        ("Firmen-E-Mail und SMTP eingetragen", bool(get_setting("smtp_host", "") and get_setting("company_email", "")),
         "Einstellungen → E-Mail"),
        ("Mindestens ein Kunde angelegt", n("SELECT COUNT(*) FROM customers") > 0, "CRM → Kunden"),
        ("Mitarbeiter mit Stundensatz", n("SELECT COUNT(*) FROM employees WHERE active=1 AND COALESCE(hourly_rate,0)>0") > 0,
         "Personal → Mitarbeiter"),
        ("Soll-Stunden je Mitarbeiter", n("SELECT COUNT(*) FROM employees WHERE active=1 AND COALESCE(weekly_hours,0)>0") > 0,
         "Berichte → Soll-Stunden"),
        ("Weitere Benutzer (nicht nur admin)", n("SELECT COUNT(*) FROM users WHERE active=1") > 1, "System → Benutzer/Rechte"),
        ("Datensicherung vorhanden", n("SELECT COUNT(*) FROM backups") > 0, "System → Backup-Manager"),
        ("Zwei-Faktor für Admin", n("SELECT COUNT(*) FROM two_factor_secrets") > 0, "Sicherheit → Zwei-Faktor-Auth"),
    ]
    if verify_default_password is not None:
        steps.insert(0, ("Standard-Passwort geändert", not verify_default_password(), "beim ersten Login erzwungen"))
    return steps


def page_onboarding(run, df, get_setting):
    st.header("🚀 Onboarding-Assistent")
    steps = setup_status(df, get_setting)
    done = sum(1 for _, ok, _ in steps if ok)
    st.progress(done / len(steps), text=f"{done} von {len(steps)} erledigt")
    for label, ok, where in steps:
        st.write(f"{'✅' if ok else '⬜'} **{label}**" + ("" if ok else f" – {where}"))
