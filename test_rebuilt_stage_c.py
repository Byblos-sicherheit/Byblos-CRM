"""Nachgebaute Module Stufe C: ultra, xtra, security, remote_access."""
import sqlite3
from datetime import date, timedelta

import pandas as pd
import pytest

import crm_stage8
import extensions_v2_remote_access as remote
import extensions_v2_security as sec
import extensions_v2_ultra as ultra
import extensions_v2_xtra as xtra
from pagetest import make_db, render

STAGE_C_PAGES = {
    "GPS-Stempeluhr": "from extensions_v2_ultra import page_gps_checkin; page_gps_checkin(run, df, log_action, current_user)",
    "Mahngebühren": "from extensions_v2_ultra import page_late_fees; page_late_fees(run, df, log_action, refresh_invoice_totals)",
    "KI-Chatbot": "from extensions_v2_ultra import page_ai_chatbot; page_ai_chatbot(df)",
    "Executive Summary": "from extensions_v2_ultra import page_executive_summary; page_executive_summary(df, get_setting, BASE_DIR)",
    "Onboarding-Assistent": "from extensions_v2_ultra import page_onboarding; page_onboarding(run, df, get_setting)",
    "Sprache": "from extensions_v2_xtra import page_language_settings; page_language_settings(get_setting, set_setting)",
    "OCR-Belegerfassung": "from extensions_v2_xtra import page_ocr_import; page_ocr_import(run, df, BASE_DIR)",
    "Zahlungslinks": "from extensions_v2_xtra import page_payment_links; page_payment_links(run, df, get_setting, set_setting)",
    "Mobile-Modus": "from extensions_v2_xtra import page_mobile_mode; page_mobile_mode(get_setting, set_setting)",
    "FastAPI-Server": "from extensions_v2_xtra import page_api_server_info; page_api_server_info(run, df, get_setting)",
    "ZUGFeRD E-Rechnung": "from extensions_v2_security import page_zugferd_export; page_zugferd_export(df, get_setting, BASE_DIR)",
    "Signaturen": ("from extensions_v2_security import page_document_signatures; "
                   "page_document_signatures(run, df, get_setting, queue_email, log_action)"),
    "DB-Migrationen": "from extensions_v2_security import page_schema_migrations; page_schema_migrations(df)",
    "Rate-Limiting": "from extensions_v2_security import page_rate_limit_monitor; page_rate_limit_monitor(df, run)",
    "WhatsApp": "from extensions_v2_security import page_whatsapp_integration; page_whatsapp_integration(run, df, get_setting, set_setting)",
    "Kunden v2": ("from extensions_v2_security import page_customers_with_scoring; "
                  "page_customers_with_scoring(df, run, next_number, log_action)"),
    "Remote-Zugang": "from extensions_v2_remote_access import page_network_access; page_network_access(run, df, get_setting, set_setting)",
}
TODAY = date.today()


@pytest.fixture
def db(tmp_path):
    path = make_db(tmp_path)
    with sqlite3.connect(path) as c:
        for t in ("shifts", "invoice_items", "invoices", "customers", "employees", "objects"):
            c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM sqlite_sequence WHERE name=?", (t,))
        c.execute("INSERT INTO customers(customer_no, company, phone, contact_person) VALUES('K-1','Alpha GmbH','0176 1234567','Frau A')")
        c.execute("INSERT INTO customers(customer_no, company) VALUES('K-2','Beta KG')")
        c.execute("INSERT INTO invoices(invoice_no, customer_id, invoice_date, due_date, gross_total, net_total, vat_rate, vat_total, status) "
                  "VALUES('RE-0001',1,?,?,1190,1000,19,190,'ueberfaellig')",
                  ((TODAY - timedelta(days=40)).isoformat(), (TODAY - timedelta(days=30)).isoformat()))
        c.execute("INSERT INTO invoice_items(invoice_id, position, description, quantity, unit, unit_price, total) "
                  "VALUES(1,1,'Wachdienst',40,'Std.',25,1000)")
        c.execute("INSERT INTO objects(object_no, name, active) VALUES('O-1','Lager Nord',1)")
    return path


def _sql(db):
    def run(sql, params=()):
        with sqlite3.connect(db) as c:
            c.execute(sql, params)

    def df(sql, params=()):
        with sqlite3.connect(db) as c:
            return pd.read_sql_query(sql, c, params=params)
    return run, df


@pytest.mark.parametrize("page", list(STAGE_C_PAGES))
def test_page_renders_without_error(db, page):
    at = render(db, STAGE_C_PAGES[page])
    assert not at.exception, [e.message for e in at.exception]
    assert not at.error, [e.value for e in at.error]


def test_no_page_hidden_anymore():
    crm_stage8.page_available.cache_clear()
    assert [p for p in crm_stage8.PAGE_SOURCES if not crm_stage8.page_available(p)] == []


def test_stamp_sequence_and_hours(db):
    run, df = _sql(db)
    ultra.ensure_checkins(run)
    assert ultra.stamp(run, df, "erika", None, 1, "gehen") is not None
    assert ultra.stamp(run, df, "erika", None, 1, "kommen") is None
    assert ultra.stamp(run, df, "erika", None, 1, "kommen") is not None
    run("UPDATE gps_checkins SET checkin_time=? WHERE id=1", (f"{TODAY} 08:00:00",))
    run("INSERT INTO gps_checkins(username, kind, checkin_time) VALUES('erika','gehen',?)", (f"{TODAY} 12:30:00",))
    assert ultra.worked_today(df, "erika") == 4.5


def test_late_fee_b2b_b2c():
    due, today = date(2026, 1, 1), date(2026, 1, 31)
    fee = ultra.late_fee(1000, due, today, 2.0)
    assert fee["days"] == 30 and fee["interest"] == round(1000 * 0.11 * 30 / 365, 2) and fee["flat"] == 40
    assert ultra.late_fee(1000, due, today, 2.0, b2b=False)["flat"] == 0
    assert ultra.late_fee(1000, today, due, 2.0)["total"] == 0


@pytest.mark.parametrize("question,expected", [("Welche Rechnungen sind überfällig?", "1 überfällige"),
                                               ("offene Posten?", "1 offene"), ("Wie viele Kunden?", "2 Kunden"),
                                               ("Wetter morgen?", "kann ich noch nicht")])
def test_assistant_answers_from_db(db, question, expected):
    _, df = _sql(db)
    assert expected in ultra.answer(df, question)


def test_setup_status_reflects_data(db):
    _, df = _sql(db)
    steps = dict((label, ok) for label, ok, _ in ultra.setup_status(df, lambda k, d="": "", lambda: True))
    assert steps["Mindestens ein Kunde angelegt"] is True
    assert steps["Standard-Passwort geändert"] is False


def test_iban_and_girocode():
    assert xtra.iban_valid("DE89 3704 0044 0532 0130 00")
    assert not xtra.iban_valid("DE89370400440532013001")
    payload = xtra.epc_payload("Byblos", "DE89370400440532013000", 119.5, "RE-0001")
    assert payload.split("\n")[:3] == ["BCD", "002", "1"] and "EUR119.50" in payload and payload.endswith("RE-0001")
    assert xtra.qr_png(payload).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        xtra.epc_payload("x", "DE00", 1, "r")


def test_api_key_stored_hashed_and_accepted(db, monkeypatch):
    run, df = _sql(db)
    key = xtra.create_api_key(run, "Test")
    stored = df("SELECT api_key FROM api_keys WHERE key_name='Test'").iloc[0, 0]
    assert stored.startswith("sha256:") and key not in stored
    import api_server
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    assert api_server.verify_api_key(key, conn)["key_name"] == "Test"
    with pytest.raises(Exception):
        api_server.verify_api_key("falsch", conn)


def test_ocr_expense_saved(db):
    run, df = _sql(db)
    no = xtra.save_expense(run, df, {"date": "2026-03-01", "description": "Tanken", "gross": 119, "vat_rate": 19,
                                     "category": "4900 Sonstige betriebliche Aufwendungen"})
    row = df("SELECT net_amount, vat_amount, bwa_month FROM expenses WHERE expense_no=?", (no,)).iloc[0]
    assert (row.net_amount, row.vat_amount, row.bwa_month) == (100, 19, "2026-03")


def test_zugferd_xml_for_invoice(db):
    _, df = _sql(db)
    xml = sec.zugferd_for_invoice(df, lambda k, d="": d, 1)
    assert "RE-0001" in xml and "HUR" in xml


def test_signature_request_validates_email(db):
    run, df = _sql(db)
    assert sec.create_signature_request(run, "Rechnung", 1, "kein-mail", "x")[1] is not None
    token, problem = sec.create_signature_request(run, "Rechnung", 1, "a@example.com", "A")
    assert problem is None and len(token) >= 16


def test_lockout_overview(db):
    run, df = _sql(db)
    for _ in range(5):
        run("INSERT INTO login_attempts(username, success, attempt_time) VALUES('max', 0, datetime('now'))")
    fails, day = sec.login_overview(df)
    assert fails.set_index("username").loc["max", "gesperrt"] and day >= 5


@pytest.mark.parametrize("phone,expected", [("0176 1234567", "491761234567"), ("+49 (0) 176 1234567", "491761234567"),
                                            ("0049 176 1234567", "491761234567"), ("123", None)])
def test_phone_normalize(phone, expected):
    assert sec.normalize_phone(phone) == expected


def test_whatsapp_link_encodes_text():
    assert sec.whatsapp_link("0176 1234567", "Hallo & tschüss") == "https://wa.me/491761234567?text=Hallo%20%26%20tsch%C3%BCss"


def test_customer_scores(db):
    _, df = _sql(db)
    scores = sec.customer_scores(df).set_index("Nr")
    assert scores.loc["K-1", "ueberfaellig"] == 1 and scores.loc["K-2", "Klasse"] in ("A", "B", "C")


@pytest.mark.parametrize("addr,kind", [("192.168.178.20", "lokales Netz"), ("100.101.1.2", "VPN (z. B. Tailscale)"),
                                       ("8.8.8.8", "öffentlich – prüfen!"), ("127.0.0.1", "nur dieser Rechner")])
def test_address_classification(addr, kind):
    assert remote.classify(addr) == kind
