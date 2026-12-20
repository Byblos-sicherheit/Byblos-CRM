"""Erweitert-Seiten (nachgebaut, Stufe C): Sprache, OCR-Belegerfassung, Zahlungslinks (GiroCode), Mobile-Modus,
FastAPI-Server (API-Schlüssel)."""
import hashlib
import io
import re
import secrets
from datetime import date

import streamlit as st

from numbering import next_number_from

# ── Sprache ──────────────────────────────────────────────────────────────

LANGUAGES = {"de": "Deutsch", "en": "English", "ar": "العربية"}


def page_language_settings(get_setting, set_setting):
    st.header("🌐 Sprache")
    current = get_setting("ui_language", "de") or "de"
    choice = st.selectbox("Bevorzugte Sprache", list(LANGUAGES), index=list(LANGUAGES).index(current) if current in LANGUAGES else 0,
                          format_func=LANGUAGES.get)
    st.info("Die Oberfläche ist derzeit nur auf Deutsch. Die Einstellung wird gespeichert und für Kunden-Texte "
            "(z. B. E-Mail-Vorlagen) vorgemerkt.")
    if choice != current and st.button("Speichern"):
        set_setting("ui_language", choice)
        st.success("Gespeichert.")


# ── OCR-Belegerfassung ───────────────────────────────────────────────────

def text_from_upload(name, data):
    """Text aus PDF (pdfplumber) oder Bild (pytesseract, falls installiert). (text, hinweis)"""
    if name.lower().endswith(".pdf"):
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        return text, None if text.strip() else "PDF enthält keinen Text (Scan) – Bild-OCR nötig."
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return "", "Bild-OCR nicht installiert: pip install byblos-crm[ocr] und Tesseract (Sprache deu)."
    try:
        return pytesseract.image_to_string(Image.open(io.BytesIO(data)), lang="deu"), None
    except Exception as e:  # Tesseract-Programm fehlt o. Ä.
        return "", f"OCR fehlgeschlagen: {e.__class__.__name__}"


def save_expense(run, df, values):
    gross = float(values["gross"])
    vat_rate = float(values["vat_rate"])
    net = round(gross / (1 + vat_rate / 100), 2)
    no = next_number_from(df("SELECT expense_no FROM expenses")["expense_no"].tolist(), "AU-")
    run("""INSERT INTO expenses(expense_no, receipt_no, expense_date, description, category, net_amount, vat_rate,
                                vat_amount, gross_amount, paid_amount, status, bwa_month, notes)
           VALUES(?,?,?,?,?,?,?,?,?,0,'offen',?,'OCR-Belegerfassung')""",
        (no, values.get("receipt_no", ""), values["date"], values["description"], values["category"], net, vat_rate,
         round(gross - net, 2), gross, values["date"][:7]))
    return no


def page_ocr_import(run, df, BASE_DIR):
    from extensions_v2_prod1 import extract_invoice_data_from_text
    st.header("🧾 OCR-Belegerfassung")
    up = st.file_uploader("Beleg (PDF oder Foto)", type=["pdf", "png", "jpg", "jpeg"])
    found = {}
    if up:
        text, hint = text_from_upload(up.name, up.getvalue())
        if hint:
            st.warning(hint)
        if text.strip():
            found = extract_invoice_data_from_text(text)
            with st.expander("Erkannter Text"):
                st.text(text[:5000])
    cats = df("SELECT category FROM expense_categories ORDER BY category")["category"].tolist() or ["4900 Sonstige betriebliche Aufwendungen"]
    with st.form("ocr_expense"):
        receipt_no = st.text_input("Belegnummer", value=found.get("invoice_no", ""))
        when = st.text_input("Datum (JJJJ-MM-TT)", value=found.get("invoice_date", date.today().isoformat()))
        description = st.text_input("Beschreibung", value=up.name if up else "")
        gross = st.number_input("Betrag brutto (€)", min_value=0.0, value=float(found.get("gross_total") or 0), step=1.0)
        vat_rate = st.selectbox("USt-Satz", [19.0, 7.0, 0.0], index=[19.0, 7.0, 0.0].index(found.get("vat_rate", 19.0))
                                if found.get("vat_rate", 19.0) in (19.0, 7.0, 0.0) else 0)
        category = st.selectbox("Kostenart", cats)
        if st.form_submit_button("Als Ausgabe speichern"):
            if gross <= 0 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", when or ""):
                st.error("Betrag und Datum (JJJJ-MM-TT) prüfen.")
            else:
                no = save_expense(run, df, {"receipt_no": receipt_no, "date": when, "description": description or "Beleg",
                                            "gross": gross, "vat_rate": vat_rate, "category": category})
                st.success(f"Ausgabe {no} gespeichert – Beträge bitte mit dem Beleg vergleichen.")


# ── Zahlungslinks: GiroCode (EPC-QR) ─────────────────────────────────────

IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")


def iban_valid(iban):
    iban = (iban or "").replace(" ", "").upper()
    if not IBAN_RE.match(iban):
        return False
    digits = "".join(str(int(ch, 36)) for ch in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


def epc_payload(name, iban, amount, reference, bic=""):
    """EPC-QR (GiroCode) Version 002, UTF-8 – Banking-Apps lesen das ohne Internet."""
    if not iban_valid(iban):
        raise ValueError("IBAN ungültig.")
    if not 0.01 <= amount <= 999_999_999.99:
        raise ValueError("Betrag außerhalb des Bereichs.")
    return "\n".join(["BCD", "002", "1", "SCT", bic.strip(), name.strip()[:70], iban.replace(" ", "").upper(),
                      f"EUR{amount:.2f}", "", "", reference.strip()[:140]])


def qr_png(payload):
    import qrcode
    img = qrcode.make(payload, error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def page_payment_links(run, df, get_setting, set_setting):
    st.header("💳 Zahlungslinks (GiroCode)")
    st.caption("QR-Code für Überweisungen nach EPC-Standard – Kunde scannt ihn mit der Banking-App. Kein Zahlungsdienst, "
               "keine Gebühren, keine Daten an Dritte.")
    c1, c2 = st.columns(2)
    name = c1.text_input("Kontoinhaber", value=get_setting("payment_name", "") or "")
    iban = c2.text_input("IBAN", value=get_setting("payment_iban", "") or "")
    if st.button("Bankdaten speichern"):
        if not iban_valid(iban) or not name.strip():
            st.error("Name und gültige IBAN angeben.")
        else:
            set_setting("payment_name", name.strip())
            set_setting("payment_iban", iban.replace(" ", "").upper())
            st.success("Gespeichert.")
    inv = df("""SELECT id, invoice_no, gross_total-COALESCE(paid_amount,0) AS open_amount FROM invoices
                WHERE status IN ('offen','ueberfaellig') ORDER BY invoice_date DESC""")
    if inv.empty or not iban_valid(iban):
        st.info("Offene Rechnung und gültige IBAN nötig.")
        return
    labels = {int(r.id): f"{r.invoice_no} · {float(r.open_amount):.2f} €" for r in inv.itertuples()}
    iid = st.selectbox("Rechnung", list(labels), format_func=labels.get)
    row = inv[inv["id"] == iid].iloc[0]
    try:
        payload = epc_payload(name or "Byblos", iban, float(row["open_amount"]), str(row["invoice_no"]))
    except ValueError as e:
        st.error(str(e))
        return
    png = qr_png(payload)
    st.image(png, width=220)
    st.download_button("⬇️ QR-Code (PNG)", png, file_name=f"girocode_{row['invoice_no']}.png", mime="image/png")


# ── Mobile-Modus ─────────────────────────────────────────────────────────

def page_mobile_mode(get_setting, set_setting):
    st.header("📱 Mobile-Modus")
    on = (get_setting("mobile_mode", "0") or "0") == "1"
    new = st.toggle("Kompakte Darstellung fürs Handy", value=on)
    if new != on:
        set_setting("mobile_mode", "1" if new else "0")
        st.success("Gespeichert.")
    st.markdown("**Am Handy nutzen:** CRM-Adresse im Browser öffnen und „Zum Startbildschirm hinzufügen“. "
                "Außerhalb des Büros nur über VPN (siehe Remote-Zugang), nie über eine offene Portfreigabe.")


# ── FastAPI-Server / API-Schlüssel ───────────────────────────────────────

def hash_api_key(key):
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def create_api_key(run, name, permissions="read"):
    """Neuer Schlüssel; gespeichert wird nur der Hash. Der Klartext wird einmal zurückgegeben."""
    key = "byb_" + secrets.token_urlsafe(32)
    run("INSERT INTO api_keys(key_name, api_key, permissions, active) VALUES(?,?,?,1)", (name, hash_api_key(key), permissions))
    return key


def page_api_server_info(run, df, get_setting):
    st.header("🔌 FastAPI-Server")
    st.markdown("REST-API für eigene Auswertungen. Start im Programmordner:\n\n"
                "```\nuvicorn api_server:app --host 127.0.0.1 --port 8000\n```\n"
                "Nur `127.0.0.1` (dieser Rechner). Von außen nur über VPN. Doku danach unter `http://127.0.0.1:8000/docs`.")
    keys = df("SELECT id, key_name, permissions, active, last_used, created_at, api_key FROM api_keys ORDER BY id")
    if not keys.empty:
        legacy = int((~keys["api_key"].astype(str).str.startswith("sha256:")).sum())
        if legacy:
            st.warning(f"{legacy} alte(r) Schlüssel im Klartext gespeichert – bitte deaktivieren und neu erstellen.")
        st.dataframe(keys.drop(columns=["api_key"]).astype(str), use_container_width=True, hide_index=True)
    with st.form("api_new"):
        name = st.text_input("Name des Schlüssels (wofür?)")
        if st.form_submit_button("Schlüssel erstellen"):
            if not name.strip():
                st.error("Name fehlt.")
            else:
                st.session_state["new_api_key"] = create_api_key(run, name.strip())
    if st.session_state.get("new_api_key"):
        st.success("Nur jetzt sichtbar – sicher speichern:")
        st.code(st.session_state["new_api_key"], language=None)
    if not keys.empty:
        kid = st.selectbox("Schlüssel deaktivieren", keys["id"].tolist(),
                           format_func=lambda i: keys.loc[keys["id"] == i, "key_name"].iloc[0])
        if st.button("Deaktivieren"):
            run("UPDATE api_keys SET active=0 WHERE id=?", (int(kid),))
            st.success("Deaktiviert.")
