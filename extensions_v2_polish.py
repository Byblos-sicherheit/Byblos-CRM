"""Globale Suche, Massenaktionen für Rechnungen, Monats-PDF-Bericht (nachgebaut, Stufe A)."""
import io
from datetime import date

import streamlit as st

# Bereich -> (SQL mit zwei Platzhaltern je Suchspalte, Anzahl Spalten)
SEARCH_SOURCES = {
    "Kunden": ("SELECT customer_no AS Nr, company AS Firma, contact_person AS Ansprechpartner, email AS EMail, phone AS Telefon "
               "FROM customers WHERE company LIKE ? OR contact_person LIKE ? OR email LIKE ? OR phone LIKE ? OR customer_no LIKE ?", 5),
    "Mitarbeiter": ("SELECT employee_no AS Nr, name AS Name, email AS EMail, phone AS Telefon "
                    "FROM employees WHERE name LIKE ? OR email LIKE ? OR employee_no LIKE ?", 3),
    "Rechnungen": ("SELECT invoice_no AS Nr, invoice_date AS Datum, description AS Beschreibung, gross_total AS Brutto, status AS Status "
                   "FROM invoices WHERE invoice_no LIKE ? OR description LIKE ?", 2),
    "Angebote": ("SELECT offer_no AS Nr, offer_date AS Datum, description AS Beschreibung, gross_total AS Brutto, status AS Status "
                 "FROM offers WHERE offer_no LIKE ? OR description LIKE ?", 2),
    "Objekte": ("SELECT object_no AS Nr, name AS Objekt, address AS Adresse FROM objects WHERE name LIKE ? OR address LIKE ?", 2),
    "Projekte": ("SELECT project_no AS Nr, project_name AS Projekt, status AS Status FROM projects "
                 "WHERE project_name LIKE ? OR project_no LIKE ?", 2),
}
MIN_QUERY = 2
MAX_HITS = 50


def global_search(df, query):
    """{Bereich: DataFrame} nur mit Treffern. Suchtext immer als Parameter."""
    q = (query or "").strip()
    if len(q) < MIN_QUERY:
        return {}
    pattern = f"%{q}%"
    found = {}
    for area, (sql, n) in SEARCH_SOURCES.items():
        try:
            hits = df(f"{sql} LIMIT {MAX_HITS}", (pattern,) * n)
        except Exception:
            continue  # Tabelle fehlt in älteren Datenbanken
        if not hits.empty:
            found[area] = hits
    return found


def page_global_search(df):
    st.header("🔎 Globale Suche")
    q = st.text_input("Suchbegriff (Kunde, Mitarbeiter, Rechnung, Angebot, Objekt, Projekt)")
    if len((q or "").strip()) < MIN_QUERY:
        st.caption(f"Mindestens {MIN_QUERY} Zeichen eingeben.")
        return
    results = global_search(df, q)
    if not results:
        st.info("Keine Treffer.")
        return
    st.success(f"Treffer in {len(results)} Bereich(en).")
    for area, hits in results.items():
        with st.expander(f"{area} ({len(hits)})", expanded=True):
            st.dataframe(hits.astype(str), use_container_width=True, hide_index=True)


# ── Massenaktionen ───────────────────────────────────────────────────────

BULK_ACTIONS = ["Als bezahlt markieren", "PDF neu erzeugen", "Zahlungserinnerung in E-Mail-Entwürfe"]


def mark_paid(run, refresh_invoice_totals, invoice_ids, paid_on):
    for iid in invoice_ids:
        run("UPDATE invoices SET paid_amount=gross_total, paid_date=? WHERE id=?", (paid_on, int(iid)))
        refresh_invoice_totals(int(iid))
    return len(invoice_ids)


def reminder_text(row):
    return (f"Sehr geehrte Damen und Herren,\n\nzu unserer Rechnung {row['invoice_no']} vom {row['invoice_date']} "
            f"über {float(row['gross_total'] or 0):.2f} EUR (fällig am {row['due_date']}) konnten wir noch keinen "
            "vollständigen Zahlungseingang feststellen. Bitte überweisen Sie den offenen Betrag in den nächsten Tagen.\n\n"
            "Sollte sich Ihre Zahlung mit diesem Schreiben überschnitten haben, betrachten Sie es bitte als gegenstandslos.\n\n"
            "Mit freundlichen Grüßen\nByblos Sicherheit")


def page_bulk_actions(run, df, log_action, refresh_invoice_totals, generate_invoice_pdf, queue_email):
    st.header("📦 Massenaktionen (Rechnungen)")
    status = st.multiselect("Status", ["offen", "ueberfaellig", "bezahlt"], default=["offen", "ueberfaellig"])
    if not status:
        st.info("Mindestens einen Status wählen.")
        return
    marks = ",".join("?" * len(status))
    inv = df(f"""SELECT i.id, i.invoice_no, i.invoice_date, i.due_date, i.gross_total, i.status,
                        c.company, c.email
                 FROM invoices i LEFT JOIN customers c ON c.id=i.customer_id
                 WHERE i.status IN ({marks}) ORDER BY i.invoice_date DESC""", tuple(status))
    if inv.empty:
        st.info("Keine Rechnungen mit diesem Status.")
        return
    labels = {int(r.id): f"{r.invoice_no} · {r.company or '–'} · {float(r.gross_total or 0):.2f} € · {r.status}" for r in inv.itertuples()}
    chosen = st.multiselect("Rechnungen", list(labels), format_func=labels.get)
    action = st.selectbox("Aktion", BULK_ACTIONS)
    confirm = st.checkbox(f"Ich bestätige die Aktion für {len(chosen)} Rechnung(en).")
    if not st.button("Ausführen", disabled=not (chosen and confirm)):
        return
    if action == BULK_ACTIONS[0]:
        n = mark_paid(run, refresh_invoice_totals, chosen, date.today().isoformat())
        log_action("bulk_mark_paid", ",".join(map(str, chosen)))
        st.success(f"{n} Rechnung(en) als bezahlt markiert.")
    elif action == BULK_ACTIONS[1]:
        ok = sum(1 for iid in chosen if generate_invoice_pdf(int(iid)))
        log_action("bulk_pdf", ",".join(map(str, chosen)))
        st.success(f"{ok} von {len(chosen)} PDF(s) erzeugt.")
    else:
        rows = inv[inv["id"].isin(chosen)]
        skipped = 0
        for _, r in rows.iterrows():
            if not r["email"]:
                skipped += 1
                continue
            queue_email(r["email"], f"Zahlungserinnerung Rechnung {r['invoice_no']}", reminder_text(r))
        log_action("bulk_reminder_drafts", ",".join(map(str, chosen)))
        st.success(f"{len(rows) - skipped} Entwurf/Entwürfe angelegt (Versand erst nach Prüfung im E-Mail-Bereich)."
                   + (f" {skipped} ohne E-Mail-Adresse übersprungen." if skipped else ""))


# ── PDF-Bericht ──────────────────────────────────────────────────────────

def month_report(df, month):
    """Kennzahlen für einen Monat 'YYYY-MM'."""
    one = lambda sql: float(df(sql, (month,)).iloc[0, 0] or 0)
    return {
        "Umsatz brutto (Rechnungen)": one("SELECT COALESCE(SUM(gross_total),0) FROM invoices WHERE substr(invoice_date,1,7)=?"),
        "Zahlungseingänge": one("SELECT COALESCE(SUM(paid_amount),0) FROM invoices WHERE substr(paid_date,1,7)=?"),
        "Ausgaben brutto": one("SELECT COALESCE(SUM(gross_amount),0) FROM expenses WHERE substr(expense_date,1,7)=?"),
        "Rechnungen gestellt": one("SELECT COUNT(*) FROM invoices WHERE substr(invoice_date,1,7)=?"),
        "Schichten": one("SELECT COUNT(*) FROM shifts WHERE substr(shift_date,1,7)=?")
                     + one("SELECT COUNT(*) FROM field_shifts WHERE substr(shift_date,1,7)=?"),
        "Offene Posten gesamt (heute)": float(df("SELECT COALESCE(SUM(gross_total-COALESCE(paid_amount,0)),0) FROM invoices "
                                                 "WHERE status IN ('offen','ueberfaellig')").iloc[0, 0] or 0),
    }


def report_pdf(month, figures):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, h = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, h - 60, f"Byblos CRM – Monatsbericht {month}")
    c.setFont("Helvetica", 9)
    c.drawString(50, h - 76, f"erstellt am {date.today().strftime('%d.%m.%Y')}")
    y = h - 110
    c.setFont("Helvetica", 11)
    for label, value in figures.items():
        is_count = label in ("Rechnungen gestellt", "Schichten")
        text = f"{int(value)}" if is_count else f"{value:,.2f} EUR".replace(",", "X").replace(".", ",").replace("X", ".")
        c.drawString(50, y, label)
        c.drawRightString(540, y, text)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


def page_pdf_report(df, BASE_DIR):
    st.header("📑 PDF-Berichte")
    today = date.today()
    months = [f"{y}-{m:02d}" for y in (today.year, today.year - 1) for m in range(12, 0, -1)
              if (y, m) <= (today.year, today.month)]
    month = st.selectbox("Monat", months)
    figures = month_report(df, month)
    st.table({"Kennzahl": list(figures), "Wert": [f"{v:,.2f}" for v in figures.values()]})
    st.download_button("📄 Monatsbericht als PDF", report_pdf(month, figures),
                       file_name=f"monatsbericht_{month}.pdf", mime="application/pdf")
