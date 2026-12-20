"""Wiederherstellung von extensions_v2_prod1: Belegtext-Erkennung, TOTP und (Stufe B) die Seiten
Angebots-PDF, Lohnzettel-Versand, Rechnungsnummern-Check, Projekt-zu-Rechnung.

"Intelligenter Import" nutzt die eingebaute Seite in app.py (page_smart_import). TOTP liegt in crm_stage8.
"""
import re

import crm_stage8

_AMOUNT = r"(\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_INVOICE_NO = re.compile(r"(?:Rechnungs?\s*-?\s*(?:nummer|nr\.?)|Invoice\s*No\.?)\s*:?\s*([A-Z0-9][A-Z0-9\-/]*)", re.I)
_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_GROSS = re.compile(r"(?:Gesamtbetrag|Rechnungsbetrag|Bruttobetrag|Brutto|Gesamtsumme|Endbetrag|Zu zahlen)\s*:?\s*" + _AMOUNT, re.I)
_NET = re.compile(r"(?:Nettobetrag|Netto|Zwischensumme)\s*:?\s*" + _AMOUNT, re.I)
_VAT = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*%\s*(?:MwSt|USt|Umsatzsteuer|Mehrwertsteuer)|(?:MwSt|USt)\.?\s*(\d{1,2}(?:[.,]\d)?)\s*%", re.I)
_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?)\b")


def parse_de_amount(text):
    """Betrag aus '1.234,56', '1234,56', '1234.56', '2.380,50 €' oder '1 234,56'."""
    s = str(text).replace("€", "").replace("EUR", "").replace(" ", "").replace(" ", "").strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.split(".")[1]) == 3):
        s = s.replace(".", "")  # nur Tausenderpunkte, z. B. 1.190
    return float(s)


def _date_iso(match):
    d, m, y = (int(x) for x in match.groups())
    return f"{y:04d}-{m:02d}-{d:02d}"


def extract_invoice_data_from_text(text):
    """Rechnungsnummer, Datum, Beträge, Steuersatz und IBAN aus Belegtext. Nur gefundene Felder im Ergebnis."""
    text = text or ""
    result = {}
    if m := _INVOICE_NO.search(text):
        result["invoice_no"] = m.group(1)
    dated = re.search(r"(?:Rechnungsdatum|Datum|Date)\s*:?\s*" + _DATE.pattern, text, re.I)
    if dated or (dated := _DATE.search(text)):
        result["invoice_date"] = _date_iso(re.search(_DATE, dated.group(0)))
    if m := _GROSS.search(text):
        result["gross_total"] = parse_de_amount(m.group(1))
    if m := _NET.search(text):
        result["net_total"] = parse_de_amount(m.group(1))
    if m := _VAT.search(text):
        result["vat_rate"] = float((m.group(1) or m.group(2)).replace(",", "."))
    if m := _IBAN.search(text):
        result["sender_iban"] = m.group(1).replace(" ", "")
    return result


def generate_totp_secret():
    return crm_stage8.new_secret()


def get_totp_uri(secret, username, issuer="Byblos CRM"):
    return crm_stage8.provisioning_uri(username, secret, issuer)


verify_totp = crm_stage8.verify_totp


# ═════════════════════════════════════════════════════════════════════════
# Seiten (Stufe B)
# ═════════════════════════════════════════════════════════════════════════
import io  # noqa: E402
from datetime import date, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402

import streamlit as st  # noqa: E402

import crm_stage6  # noqa: E402


def _eur(value):
    return f"{float(value or 0):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


# ── Angebots-PDF ─────────────────────────────────────────────────────────

def offer_pdf_bytes(df, offer_id):
    """PDF für ein Angebot; Absender je nach Sparte des Kunden (crm_stage6.ISSUERS)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    head = df("""SELECT o.*, c.company, c.contact_person, c.street, c.zip_city, c.sparte
                 FROM offers o LEFT JOIN customers c ON c.id=o.customer_id WHERE o.id=?""", (int(offer_id),))
    if head.empty:
        return None
    o = head.iloc[0]
    items = df("SELECT position, description, quantity, unit, unit_price, total FROM offer_items WHERE offer_id=? ORDER BY position",
               (int(offer_id),))
    issuer = crm_stage6.ISSUERS.get("Facility" if str(o.get("sparte") or "").lower().startswith(("fac", "rein")) else "Sicherheit")
    e = lambda v: escape(str(v if v is not None else ""))
    styles = getSampleStyleSheet()
    story = [
        Paragraph(f"<b>{e(issuer['name'])}</b><br/>{e(issuer['street'])}, {e(issuer['city'])}<br/>"
                  f"{e(issuer['email'])} · {e(issuer['phone'])}", styles["Normal"]),
        Spacer(1, 10 * mm),
        Paragraph(f"{e(o['company'])}<br/>{e(o['contact_person'])}<br/>{e(o['street'])}<br/>{e(o['zip_city'])}", styles["Normal"]),
        Spacer(1, 8 * mm),
        Paragraph(f"<b>Angebot {e(o['offer_no'])}</b>", styles["Heading2"]),
        Paragraph(f"Datum: {e(o['offer_date'])} · gültig bis: {e(o['valid_until'])}", styles["Normal"]),
        Spacer(1, 4 * mm),
        Paragraph(e(o["description"]), styles["Normal"]),
        Spacer(1, 4 * mm),
    ]
    rows = [["Pos.", "Leistung", "Menge", "Einzelpreis", "Gesamt"]]
    for it in items.itertuples():
        rows.append([str(it.position or ""), Paragraph(e(it.description), styles["Normal"]),
                     f"{float(it.quantity or 0):g} {it.unit or ''}", _eur(it.unit_price), _eur(it.total)])
    rows += [["", "Netto", "", "", _eur(o["net_total"])],
             ["", f"USt {float(o['vat_rate'] or 0):g} %", "", "", _eur(o["vat_total"])],
             ["", "Gesamt", "", "", _eur(o["gross_total"])]]
    table = Table(rows, colWidths=[12 * mm, 85 * mm, 25 * mm, 28 * mm, 28 * mm])
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.5, "#555555"), ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTNAME", (1, -1), (-1, -1), "Helvetica-Bold")]))
    story += [table, Spacer(1, 8 * mm),
              Paragraph(f"USt-IdNr.: {e(issuer['vat_id'])} · {e(issuer['website'])}", styles["Normal"])]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm).build(story)
    return buf.getvalue()


def page_offer_pdf(run, df, get_setting, BASE_DIR):
    st.header("📄 Angebots-PDF")
    offers = df("""SELECT o.id, o.offer_no, o.offer_date, o.gross_total, o.status, COALESCE(c.company,'–') AS company
                   FROM offers o LEFT JOIN customers c ON c.id=o.customer_id ORDER BY o.id DESC LIMIT 300""")
    if offers.empty:
        st.info("Noch keine Angebote.")
        return
    labels = {int(r.id): f"{r.offer_no} · {r.company} · {_eur(r.gross_total)} · {r.status}" for r in offers.itertuples()}
    oid = st.selectbox("Angebot", list(labels), format_func=labels.get)
    pdf = offer_pdf_bytes(df, oid)
    if not pdf:
        st.error("Angebot nicht gefunden.")
        return
    no = offers.loc[offers["id"] == oid, "offer_no"].iloc[0]
    st.download_button("📄 PDF herunterladen", pdf, file_name=f"Angebot_{no}.pdf", mime="application/pdf")
    if st.button("Im Angebotsordner speichern"):
        folder = Path(BASE_DIR) / "generated" / "offers"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Angebot_{no}.pdf"
        path.write_bytes(pdf)
        run("UPDATE offers SET pdf_path=? WHERE id=?", (str(path), int(oid)))
        st.success(f"Gespeichert: {path.name}")


# ── Lohnzettel-Versand ───────────────────────────────────────────────────

PAYSLIP_TEXT = ("Hallo {name},\n\nanbei deine Lohnabrechnung für {month}.\n\n"
                "Bei Fragen melde dich bitte im Büro.\n\nViele Grüße\nByblos Sicherheit")


def payslip_candidates(df, month):
    return df("""SELECT p.employee_id, e.name, e.email, p.net_salary
                 FROM payroll_records p JOIN employees e ON e.id=p.employee_id
                 WHERE p.payroll_month=? ORDER BY e.name""", (month,))


def page_payroll_email(run, df, queue_email, send_email_smtp, get_setting, BASE_DIR):
    st.header("✉️ Lohnzettel-Versand")
    st.warning("Lohnzettel enthalten Gesundheits- und Steuerdaten. Nur an die private Adresse des Mitarbeiters senden, "
               "die er selbst angegeben hat. Die Mails landen zuerst als Entwurf im E-Mail-Bereich.")
    month = st.text_input("Monat (JJJJ-MM)", value=(date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m"))
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        st.error("Format JJJJ-MM.")
        return
    rows = payslip_candidates(df, month)
    if rows.empty:
        st.info("Für diesen Monat gibt es keine Lohnabrechnungen.")
        return
    st.dataframe(rows.drop(columns=["employee_id"]).astype(str), use_container_width=True, hide_index=True)
    missing = rows[rows["email"].fillna("").str.strip() == ""]
    if not missing.empty:
        st.caption("Ohne E-Mail (wird übersprungen): " + ", ".join(missing["name"]))
    if not st.button(f"{len(rows) - len(missing)} Lohnzettel als E-Mail-Entwurf anlegen"):
        return
    from extensions_v2_new4 import generate_payroll_pdf
    out = Path(BASE_DIR) / "generated" / "payroll"
    out.mkdir(parents=True, exist_ok=True)
    done = 0
    for r in rows.itertuples():
        if not (r.email or "").strip():
            continue
        path = generate_payroll_pdf(int(r.employee_id), month, df, get_setting, out)
        if path:
            queue_email(r.email.strip(), f"Lohnabrechnung {month}", PAYSLIP_TEXT.format(name=r.name, month=month), str(path))
            done += 1
    st.success(f"{done} Entwurf/Entwürfe angelegt. Versand im E-Mail-Bereich nach Prüfung.")


# ── Rechnungsnummern-Check ───────────────────────────────────────────────

_NO = re.compile(r"^(.*?)(\d+)$")


def invoice_number_issues(numbers):
    """Doppelte Nummern, Lücken je Präfix und Nummern ohne Zahl am Ende (GoBD: lückenlos, eindeutig)."""
    numbers = [str(n).strip() for n in numbers if n is not None and str(n).strip()]
    from collections import Counter
    duplicates = sorted(n for n, count in Counter(numbers).items() if count > 1)
    by_prefix, odd = {}, []
    for n in set(numbers):
        m = _NO.match(n)
        if not m:
            odd.append(n)
            continue
        by_prefix.setdefault(m.group(1), set()).add(int(m.group(2)))
    gaps = {}
    for prefix, nums in by_prefix.items():
        missing = sorted(set(range(min(nums), max(nums) + 1)) - nums)
        if missing:
            gaps[prefix] = missing
    return {"duplicates": duplicates, "gaps": gaps, "odd": sorted(odd)}


def page_invoice_number_check(df):
    st.header("🔢 Rechnungsnummern-Check")
    nums = df("SELECT invoice_no FROM invoices")["invoice_no"].tolist()
    issues = invoice_number_issues(nums)
    c1, c2, c3 = st.columns(3)
    c1.metric("Rechnungen", len(nums))
    c2.metric("Doppelt", len(issues["duplicates"]))
    c3.metric("Lücken", sum(len(v) for v in issues["gaps"].values()))
    if not (issues["duplicates"] or issues["gaps"] or issues["odd"]):
        st.success("Alle Nummern eindeutig und lückenlos.")
        return
    if issues["duplicates"]:
        st.error("Doppelt vergeben: " + ", ".join(issues["duplicates"]))
    for prefix, missing in issues["gaps"].items():
        shown = ", ".join(f"{prefix}{m}" for m in missing[:30]) + (" …" if len(missing) > 30 else "")
        st.warning(f"Lücken bei „{prefix}“: {shown}")
    if issues["odd"]:
        st.info("Ohne laufende Nummer: " + ", ".join(issues["odd"]))
    st.caption("Lücken sind erlaubt, wenn sie begründet sind (z. B. Storno). Begründung für den Steuerberater dokumentieren.")


# ── Projekt-zu-Rechnung ──────────────────────────────────────────────────

def ensure_project_billing(run):
    run("""CREATE TABLE IF NOT EXISTS project_billing (
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL, invoice_id INTEGER NOT NULL,
        period_from TEXT NOT NULL, period_to TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")


def billable_hours(df, project_id, start, end):
    return df("""SELECT t.employee_id, COALESCE(e.name,'ohne Mitarbeiter') AS name, SUM(t.hours) AS hours,
                        COALESCE(e.hourly_rate,0) AS rate
                 FROM project_time t LEFT JOIN employees e ON e.id=t.employee_id
                 WHERE t.project_id=? AND COALESCE(t.billable,1)=1 AND t.log_date BETWEEN ? AND ?
                 GROUP BY t.employee_id ORDER BY name""", (int(project_id), start, end))


def already_billed(df, project_id, start, end):
    """Abrechnungen dieses Projekts, deren Zeitraum sich mit [start, end] überschneidet."""
    return df("SELECT * FROM project_billing WHERE project_id=? AND period_from<=? AND period_to>=?",
              (int(project_id), end, start))


def create_project_invoice(run, df, next_number, refresh_invoice_totals, project_id, start, end, rate_override=None):
    hours = billable_hours(df, project_id, start, end)
    if hours.empty or float(hours["hours"].sum()) <= 0:
        return None, "Keine abrechenbaren Stunden im Zeitraum."
    if not already_billed(df, project_id, start, end).empty:
        return None, "Zeitraum ist (teilweise) schon abgerechnet."
    proj = df("SELECT project_no, project_name, customer_id FROM projects WHERE id=?", (int(project_id),)).iloc[0]
    if not proj["customer_id"]:
        return None, "Projekt hat keinen Kunden."
    no = next_number("invoices", "invoice_no", "RE-")
    today = date.today()
    run("""INSERT INTO invoices(invoice_no, customer_id, invoice_date, service_date, due_date, description, vat_rate, status)
           VALUES(?,?,?,?,?,?,19,'offen')""",
        (no, int(proj["customer_id"]), today.isoformat(), f"{start} – {end}", (today + timedelta(days=14)).isoformat(),
         f"Projekt {proj['project_no']} {proj['project_name']}"))
    iid = int(df("SELECT id FROM invoices WHERE invoice_no=?", (no,)).iloc[0]["id"])
    net = 0.0
    for pos, r in enumerate(hours.itertuples(), 1):
        rate = float(rate_override if rate_override else r.rate)
        total = round(float(r.hours) * rate, 2)
        net += total
        run("""INSERT INTO invoice_items(invoice_id, position, description, quantity, unit, unit_price, total)
               VALUES(?,?,?,?,?,?,?)""", (iid, pos, f"Einsatzstunden {r.name}", float(r.hours), "Std.", rate, total))
    refresh_invoice_totals(iid)
    run("INSERT INTO project_billing(project_id, invoice_id, period_from, period_to) VALUES(?,?,?,?)", (int(project_id), iid, start, end))
    run("UPDATE projects SET billed_eur=COALESCE(billed_eur,0)+? WHERE id=?", (round(net, 2), int(project_id)))
    return no, None


def page_project_to_invoice(run, df, next_number, log_action, refresh_invoice_totals):
    st.header("📁 Projekt-zu-Rechnung")
    ensure_project_billing(run)
    projects = df("""SELECT p.id, p.project_no, p.project_name, COALESCE(c.company,'–') AS company
                     FROM projects p LEFT JOIN customers c ON c.id=p.customer_id ORDER BY p.id DESC""")
    if projects.empty:
        st.info("Noch keine Projekte.")
        return
    labels = {int(r.id): f"{r.project_no} · {r.project_name} · {r.company}" for r in projects.itertuples()}
    pid = st.selectbox("Projekt", list(labels), format_func=labels.get)
    first = date.today().replace(day=1)
    c1, c2, c3 = st.columns(3)
    start = c1.date_input("Von", value=(first - timedelta(days=1)).replace(day=1))
    end = c2.date_input("Bis", value=first - timedelta(days=1))
    override = c3.number_input("Stundensatz (0 = je Mitarbeiter)", min_value=0.0, value=0.0, step=1.0)
    hours = billable_hours(df, pid, start.isoformat(), end.isoformat())
    if hours.empty:
        st.info("Keine abrechenbaren Stunden im Zeitraum.")
        return
    view = hours.assign(Satz=hours["rate"].where(override == 0, override))
    view["Betrag"] = (view["hours"] * view["Satz"]).round(2)
    st.dataframe(view[["name", "hours", "Satz", "Betrag"]].astype(str), use_container_width=True, hide_index=True)
    st.metric("Netto", _eur(view["Betrag"].sum()))
    if (view["Satz"] == 0).any():
        st.warning("Mindestens ein Mitarbeiter hat keinen Stundensatz – Satz eingeben oder beim Mitarbeiter hinterlegen.")
    if st.button("Rechnung erstellen"):
        no, problem = create_project_invoice(run, df, next_number, refresh_invoice_totals, pid,
                                             start.isoformat(), end.isoformat(), override or None)
        if problem:
            st.error(problem)
        else:
            log_action("project_invoice", f"{labels[pid]} -> {no}")
            st.success(f"Rechnung {no} erstellt (Status offen).")
