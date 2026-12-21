"""Teilweise Wiederherstellung von extensions_v2_security: ZUGFeRD-/CII-XML (Profil EN 16931).

Seiten (Stufe C): ZUGFeRD-Export, Signaturen, DB-Migrationen, Rate-Limiting, WhatsApp (nur Klick-Links), Kunden v2.
shortcut: XML ist nicht gegen einen EN-16931-/ZUGFeRD-Validator geprüft – vor Versand an Kunden validieren.
"""
import xml.etree.ElementTree as ET

NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}
for _prefix, _uri in NS.items():
    ET.register_namespace(_prefix, _uri)


def _el(parent, tag, text=None, **attrs):
    prefix, name = tag.split(":")
    node = ET.SubElement(parent, f"{{{NS[prefix]}}}{name}", attrs)
    if text is not None:
        node.text = str(text)
    return node


def _money(value):
    return f"{float(value or 0):.2f}"


def _date(parent, tag, iso):
    if iso:
        wrapper = _el(parent, tag)
        _el(wrapper, "udt:DateTimeString", str(iso)[:10].replace("-", ""), format="102")


def _party(parent, tag, name, street="", vat_id=""):
    party = _el(parent, tag)
    _el(party, "ram:Name", name or "")
    address = _el(party, "ram:PostalTradeAddress")
    if street:
        _el(address, "ram:LineOne", street)
    _el(address, "ram:CountryID", "DE")
    if vat_id:
        _el(_el(party, "ram:SpecifiedTaxRegistration"), "ram:ID", vat_id, schemeID="VA")


def generate_zugferd_xml(invoice, customer, items, seller):
    """CII-XML zu Rechnung (dict), Kunde, Positionen und Verkäufer; Beträge aus der Rechnung, nicht neu gerechnet."""
    root = ET.Element(f"{{{NS['rsm']}}}CrossIndustryInvoice")
    ctx = _el(root, "rsm:ExchangedDocumentContext")
    _el(_el(ctx, "ram:GuidelineSpecifiedDocumentContextParameter"), "ram:ID", "urn:cen.eu:en16931:2017")
    doc = _el(root, "rsm:ExchangedDocument")
    _el(doc, "ram:ID", invoice.get("invoice_no", ""))
    _el(doc, "ram:TypeCode", "380")
    _date(doc, "ram:IssueDateTime", invoice.get("invoice_date"))
    tx = _el(root, "rsm:SupplyChainTradeTransaction")
    for pos, item in enumerate(items or [], 1):
        line = _el(tx, "ram:IncludedSupplyChainTradeLineItem")
        _el(_el(line, "ram:AssociatedDocumentLineDocument"), "ram:LineID", pos)
        _el(_el(line, "ram:SpecifiedTradeProduct"), "ram:Name", item.get("description", ""))
        _el(_el(_el(line, "ram:SpecifiedLineTradeAgreement"), "ram:NetPriceProductTradePrice"), "ram:ChargeAmount",
            _money(item.get("unit_price")))
        _el(_el(line, "ram:SpecifiedLineTradeDelivery"), "ram:BilledQuantity", item.get("quantity", 1),
            unitCode=item.get("unit") or "C62")
        settle = _el(line, "ram:SpecifiedLineTradeSettlement")
        tax = _el(settle, "ram:ApplicableTradeTax")
        _el(tax, "ram:TypeCode", "VAT")
        _el(tax, "ram:CategoryCode", "S")
        _el(tax, "ram:RateApplicablePercent", _money(invoice.get("vat_rate")))
        _el(_el(settle, "ram:SpecifiedTradeSettlementLineMonetarySummation"), "ram:LineTotalAmount", _money(item.get("total")))
    agreement = _el(tx, "ram:ApplicableHeaderTradeAgreement")
    _party(agreement, "ram:SellerTradeParty", seller.get("name"), seller.get("street", ""), seller.get("ust_id", ""))
    _party(agreement, "ram:BuyerTradeParty", customer.get("company"), customer.get("street", ""), customer.get("vat_id", ""))
    _el(tx, "ram:ApplicableHeaderTradeDelivery")
    settlement = _el(tx, "ram:ApplicableHeaderTradeSettlement")
    _el(settlement, "ram:InvoiceCurrencyCode", "EUR")
    if seller.get("iban"):
        means = _el(settlement, "ram:SpecifiedTradeSettlementPaymentMeans")
        _el(means, "ram:TypeCode", "58")
        _el(_el(means, "ram:PayeePartyCreditorFinancialAccount"), "ram:IBANID", seller["iban"].replace(" ", ""))
    tax = _el(settlement, "ram:ApplicableTradeTax")
    _el(tax, "ram:CalculatedAmount", _money(invoice.get("vat_total")))
    _el(tax, "ram:TypeCode", "VAT")
    _el(tax, "ram:BasisAmount", _money(invoice.get("net_total")))
    _el(tax, "ram:CategoryCode", "S")
    _el(tax, "ram:RateApplicablePercent", _money(invoice.get("vat_rate")))
    if invoice.get("due_date"):
        _date(_el(settlement, "ram:SpecifiedTradePaymentTerms"), "ram:DueDateDateTime", invoice["due_date"])
    total = _el(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    _el(total, "ram:LineTotalAmount", _money(invoice.get("net_total")))
    _el(total, "ram:TaxBasisTotalAmount", _money(invoice.get("net_total")))
    _el(total, "ram:TaxTotalAmount", _money(invoice.get("vat_total")), currencyID="EUR")
    _el(total, "ram:GrandTotalAmount", _money(invoice.get("gross_total")))
    _el(total, "ram:DuePayableAmount", _money(invoice.get("gross_total")))
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


# ═════════════════════════════════════════════════════════════════════════
# Seiten (Stufe C)
# ═════════════════════════════════════════════════════════════════════════
import re  # noqa: E402
import secrets  # noqa: E402
import urllib.parse  # noqa: E402
from datetime import date  # noqa: E402

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402


def _invoice_options(df):
    inv = df("""SELECT i.id, i.invoice_no, i.gross_total, COALESCE(c.company,'–') AS company FROM invoices i
                LEFT JOIN customers c ON c.id=i.customer_id ORDER BY i.id DESC LIMIT 300""")
    return inv, {int(r.id): f"{r.invoice_no} · {r.company} · {float(r.gross_total or 0):.2f} €" for r in inv.itertuples()}


# ── ZUGFeRD / XRechnung-XML ──────────────────────────────────────────────

def zugferd_for_invoice(df, get_setting, invoice_id):
    inv = df("""SELECT i.*, c.company, c.street, c.zip_city FROM invoices i LEFT JOIN customers c ON c.id=i.customer_id
                WHERE i.id=?""", (int(invoice_id),)).iloc[0].to_dict()
    items = df("SELECT description, quantity, unit, unit_price, total FROM invoice_items WHERE invoice_id=? ORDER BY position",
               (int(invoice_id),)).to_dict("records")
    for it in items:
        it["unit"] = "HUR" if str(it.get("unit") or "").lower().startswith("std") else "C62"
    seller = {"name": get_setting("company_name", "Byblos Sicherheitsdienst & Service") or "Byblos Sicherheitsdienst & Service",
              "street": get_setting("company_street", "") or "", "ust_id": get_setting("company_ust_id", "") or "",
              "iban": get_setting("payment_iban", "") or ""}
    customer = {"company": str(inv.get("company") or ""), "street": str(inv.get("street") or "")}
    return generate_zugferd_xml(inv, customer, items, seller)


def page_zugferd_export(df, get_setting, BASE_DIR):
    st.header("🧾 ZUGFeRD / E-Rechnung (XML)")
    st.caption("CII-XML nach EN 16931. Vor dem ersten Versand an Kunden mit einem Validator prüfen "
               "(z. B. KoSIT-Validator). Seit 2025 müssen Firmen E-Rechnungen empfangen können.")
    inv, labels = _invoice_options(df)
    if inv.empty:
        st.info("Noch keine Rechnungen.")
        return
    iid = st.selectbox("Rechnung", list(labels), format_func=labels.get)
    xml = zugferd_for_invoice(df, get_setting, iid)
    no = inv.loc[inv["id"] == iid, "invoice_no"].iloc[0]
    st.download_button("⬇️ XML herunterladen", xml.encode("utf-8"), file_name=f"{no}_zugferd.xml", mime="application/xml")
    if not get_setting("company_ust_id", ""):
        st.warning("USt-IdNr. fehlt in den Einstellungen (company_ust_id) – Pflichtangabe.")


# ── Signaturen (Anfrage, Rücklauf manuell bestätigen) ────────────────────

def create_signature_request(run, doc_type, doc_id, email, name):
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""):
        return None, "E-Mail-Adresse ungültig."
    token = secrets.token_urlsafe(16)
    run("""INSERT INTO signature_requests(document_type, document_id, recipient_email, recipient_name, token, status)
           VALUES(?,?,?,?,?,'angefragt')""", (doc_type, int(doc_id), email.strip(), (name or "").strip(), token))
    return token, None


def page_document_signatures(run, df, get_setting, queue_email, log_action):
    st.header("✍️ Signaturen")
    st.caption("Ablauf: Anfrage anlegen → E-Mail-Entwurf an den Kunden → unterschriebenes Dokument kommt zurück → hier als "
               "unterschrieben bestätigen. Eine digitale Signatur (eIDAS) ist nicht eingebaut.")
    doc_type = st.selectbox("Dokument", ["Angebot", "Rechnung"])
    table, no_col = ("offers", "offer_no") if doc_type == "Angebot" else ("invoices", "invoice_no")
    docs = df(f"""SELECT d.id, d.{no_col} AS no, COALESCE(c.company,'–') AS company, c.email, c.contact_person
                  FROM {table} d LEFT JOIN customers c ON c.id=d.customer_id ORDER BY d.id DESC LIMIT 200""")
    if not docs.empty:
        labels = {int(r.id): f"{r.no} · {r.company}" for r in docs.itertuples()}
        did = st.selectbox("Auswahl", list(labels), format_func=labels.get)
        row = docs[docs["id"] == did].iloc[0]
        email = st.text_input("E-Mail des Unterzeichners", value=row["email"] or "")
        name = st.text_input("Name", value=row["contact_person"] or "")
        if st.button("Anfrage + E-Mail-Entwurf"):
            token, problem = create_signature_request(run, doc_type, did, email, name)
            if problem:
                st.error(problem)
            else:
                queue_email(email.strip(), f"Bitte um Unterschrift: {doc_type} {row['no']}",
                            f"Guten Tag {name},\n\nbitte senden Sie uns das {doc_type} {row['no']} unterschrieben zurück "
                            f"(Scan oder Foto genügt).\nReferenz: {token[:8]}\n\nMit freundlichen Grüßen\nByblos Sicherheit")
                log_action("signature_request", f"{doc_type} {row['no']}")
                st.success("Anfrage angelegt, E-Mail-Entwurf erstellt.")
    open_ = df("SELECT id, document_type, document_id, recipient_name, recipient_email, created_at FROM signature_requests "
               "WHERE status='angefragt' ORDER BY id")
    st.subheader(f"Offen ({len(open_)})")
    for r in open_.itertuples():
        c1, c2 = st.columns([4, 1])
        c1.write(f"{r.document_type} #{r.document_id} · {r.recipient_name} · {r.recipient_email} · {r.created_at}")
        if c2.button("Unterschrieben", key=f"sig{r.id}"):
            run("UPDATE signature_requests SET status='unterschrieben', signed_at=CURRENT_TIMESTAMP WHERE id=?", (int(r.id),))
            log_action("signature_done", f"{r.document_type} #{r.document_id}")
            st.rerun()


# ── DB-Migrationen (nur Anzeige) ─────────────────────────────────────────

def page_schema_migrations(df):
    st.header("🗄️ DB-Migrationen")
    versions = df("SELECT version, applied_at, description FROM schema_versions ORDER BY id DESC")
    tables = df("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").iloc[0, 0]
    c1, c2 = st.columns(2)
    c1.metric("Tabellen", int(tables))
    c2.metric("Schema-Version", str(versions.iloc[0]["version"]) if not versions.empty else "–")
    st.dataframe(versions.astype(str), use_container_width=True, hide_index=True)
    st.markdown("Migrationen laufen sicher über die Kommandozeile – erst Probelauf auf einer Kopie, dann Sicherung, "
                "dann echte Ausführung:\n\n```\npython crm_stage8.py migrate\n```")


# ── Rate-Limiting (Anmelde-Fehlversuche) ─────────────────────────────────

ACCOUNT_LIMIT, GLOBAL_LIMIT = 5, 50  # wie in app.py (15 Minuten)


def login_overview(df):
    fails = df("""SELECT username, COUNT(*) AS fehlversuche, MAX(attempt_time) AS zuletzt FROM login_attempts
                  WHERE success=0 AND attempt_time > datetime('now','-15 minutes') GROUP BY username ORDER BY fehlversuche DESC""")
    fails["gesperrt"] = fails["fehlversuche"] >= ACCOUNT_LIMIT
    day = df("""SELECT COUNT(*) AS n FROM login_attempts WHERE success=0 AND attempt_time > datetime('now','-1 day')""").iloc[0, 0]
    return fails, int(day)


def page_rate_limit_monitor(df, run):
    st.header("🚦 Rate-Limiting")
    st.caption(f"Sperre: {ACCOUNT_LIMIT} Fehlversuche je Konto oder {GLOBAL_LIMIT} insgesamt in 15 Minuten.")
    fails, day = login_overview(df)
    c1, c2 = st.columns(2)
    c1.metric("Fehlversuche (24 h)", day)
    c2.metric("Gesperrte Konten", int(fails["gesperrt"].sum()) if not fails.empty else 0)
    if fails.empty:
        st.success("Keine Fehlversuche in den letzten 15 Minuten.")
    else:
        st.dataframe(fails.astype(str), use_container_width=True, hide_index=True)
        locked = fails.loc[fails["gesperrt"], "username"].tolist()
        if locked:
            user = st.selectbox("Sperre aufheben für", locked)
            if st.button("Freigeben"):
                run("DELETE FROM login_attempts WHERE username=? AND success=0 AND attempt_time > datetime('now','-15 minutes')", (user,))
                st.success(f"{user} freigegeben.")
    _session_controls(df, run)


def _session_controls(df, run):
    import crm_stage8
    st.subheader("Sitzungen beenden")
    st.caption("Passwort-, Rollen- und Konto-Änderungen beenden offene Sitzungen automatisch. Hier zusätzlich von Hand: "
               "ein Konto auf allen Geräten abmelden oder – bei Verdacht auf fremden Zugriff – alle Konten.")
    users = df("SELECT username FROM users WHERE active=1 ORDER BY username")["username"].tolist()
    if users:
        who = st.selectbox("Konto", users, key="logout_user")
        if st.button("Auf allen Geräten abmelden"):
            run(crm_stage8.LOGOUT_USER_SQL, (who,))
            st.success(f"{who} wird beim nächsten Klick abgemeldet.")
    confirm = st.checkbox("Ich will wirklich alle Benutzer abmelden (auch mich).")
    if st.button("Alle abmelden", disabled=not confirm):
        run(crm_stage8.LOGOUT_ALL_SQL)
        st.success("Alle Sitzungen beendet. Bitte neu anmelden.")


# ── WhatsApp (nur Klick-zum-Chat-Links) ──────────────────────────────────

def normalize_phone(phone, default_country="49"):
    digits = re.sub(r"\D", "", phone or "")
    if (phone or "").strip().startswith("+") or digits.startswith("00"):
        digits = digits[2:] if digits.startswith("00") else digits
    elif digits.startswith("0"):
        digits = default_country + digits[1:]
    if digits.startswith(default_country + "0"):  # +49 (0) 176 …
        digits = default_country + digits[len(default_country) + 1:]
    return digits if 8 <= len(digits) <= 15 else None


def whatsapp_link(phone, text=""):
    number = normalize_phone(phone)
    if not number:
        return None
    return f"https://wa.me/{number}" + (f"?text={urllib.parse.quote(text)}" if text else "")


def page_whatsapp_integration(run, df, get_setting, set_setting):
    st.header("💬 WhatsApp")
    st.caption("Öffnet WhatsApp mit vorbereitetem Text. Das CRM sendet selbst nichts und gibt keine Daten an Meta weiter. "
               "Für Kundenkontakt per WhatsApp: Einwilligung des Kunden einholen (DSGVO).")
    customers = df("SELECT id, company, contact_person, phone FROM customers WHERE COALESCE(TRIM(phone),'')<>'' ORDER BY company")
    if customers.empty:
        st.info("Keine Kunden mit Telefonnummer.")
        return
    labels = {int(r.id): f"{r.company} · {r.phone}" for r in customers.itertuples()}
    cid = st.selectbox("Kunde", list(labels), format_func=labels.get)
    row = customers[customers["id"] == cid].iloc[0]
    text = st.text_area("Nachricht", value=f"Guten Tag {row['contact_person'] or ''}, ")
    link = whatsapp_link(row["phone"], text)
    if link:
        st.link_button("WhatsApp öffnen", link)
    else:
        st.error("Telefonnummer nicht erkannt.")


# ── Kunden v2 mit Scoring ────────────────────────────────────────────────

def customer_scores(df, today=None):
    today = today or date.today()
    data = df("""SELECT c.id, c.customer_no AS Nr, c.company AS Kunde,
                        COALESCE(SUM(CASE WHEN i.invoice_date >= date(?, '-365 day') THEN i.gross_total END),0) AS umsatz_12m,
                        COALESCE(SUM(CASE WHEN i.status IN ('offen','ueberfaellig') THEN i.gross_total-COALESCE(i.paid_amount,0) END),0) AS offen,
                        SUM(CASE WHEN i.status='ueberfaellig' THEN 1 ELSE 0 END) AS ueberfaellig,
                        AVG(CASE WHEN i.paid_date IS NOT NULL AND i.due_date IS NOT NULL
                                 THEN julianday(i.paid_date)-julianday(i.due_date) END) AS verzug_tage
                 FROM customers c LEFT JOIN invoices i ON i.customer_id=c.id GROUP BY c.id""", (today.isoformat(),))
    if data.empty:
        return data
    data["verzug_tage"] = pd.to_numeric(data["verzug_tage"], errors="coerce")
    top = data["umsatz_12m"].max() or 1
    late = data["verzug_tage"].fillna(0).clip(lower=0)
    score = (data["umsatz_12m"] / top * 60) + (40 - late.clip(upper=40)) - data["ueberfaellig"] * 10
    data["Score"] = score.clip(0, 100).round(0)
    data["Klasse"] = pd.cut(data["Score"], [-1, 40, 70, 101], labels=["C", "B", "A"]).astype(str)
    data["verzug_tage"] = data["verzug_tage"].round(1)
    return data.sort_values("Score", ascending=False)


def page_customers_with_scoring(df, run, next_number, log_action):
    st.header("👥 Kunden v2 (Scoring)")
    st.caption("Score 0–100: Umsatz 12 Monate (60), Zahlungspünktlichkeit (40), minus 10 je überfälliger Rechnung. "
               "A ≥ 70, B ≥ 40, sonst C.")
    data = customer_scores(df)
    if data.empty:
        st.info("Noch keine Kunden.")
    else:
        st.dataframe(data.drop(columns=["id"]).astype(str), use_container_width=True, hide_index=True)
    with st.form("cust_quick"):
        company = st.text_input("Neuer Kunde: Firma")
        email = st.text_input("E-Mail")
        if st.form_submit_button("Anlegen"):
            if not company.strip():
                st.error("Firma fehlt.")
            else:
                no = next_number("customers", "customer_no", "SD-")
                run("INSERT INTO customers(customer_no, company, email) VALUES(?,?,?)", (no, company.strip(), email.strip()))
                log_action("customer_create", f"{no} {company.strip()}")
                st.success(f"{no} angelegt.")
