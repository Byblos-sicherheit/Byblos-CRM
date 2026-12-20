"""Nachgebaute Module Stufe B: prod1 (4 Seiten) + systemplus (9 Seiten)."""
import sqlite3
from datetime import date, timedelta

import pandas as pd
import pytest

import crm_stage8
import extensions_v2_prod1 as prod1
import extensions_v2_systemplus as sp
from pagetest import make_db, render

STAGE_B_PAGES = {
    "Angebots-PDF": "from extensions_v2_prod1 import page_offer_pdf; page_offer_pdf(run, df, get_setting, BASE_DIR)",
    "Lohnzettel-Versand": ("from extensions_v2_prod1 import page_payroll_email; "
                           "page_payroll_email(run, df, queue_email, send_email_smtp, get_setting, BASE_DIR)"),
    "Rechnungsnummern-Check": "from extensions_v2_prod1 import page_invoice_number_check; page_invoice_number_check(df)",
    "Projekt-zu-Rechnung": ("from extensions_v2_prod1 import page_project_to_invoice; "
                            "page_project_to_invoice(run, df, next_number, log_action, refresh_invoice_totals)"),
    "Liquiditätsplanung": "from extensions_v2_systemplus import page_liquidity_planning; page_liquidity_planning(df)",
    "Validierungs-Center": "from extensions_v2_systemplus import page_validation_center; page_validation_center(run, df)",
    "Genehmigungs-Workflow": ("from extensions_v2_systemplus import page_approval_workflow; "
                              "page_approval_workflow(run, df, log_action, current_user, get_setting, set_setting)"),
    "Lieferscheine": ("from extensions_v2_systemplus import page_delivery_notes; "
                      "page_delivery_notes(run, df, next_number, log_action, get_setting, BASE_DIR)"),
    "Schicht-Vorlagen": "from extensions_v2_systemplus import page_shift_templates; page_shift_templates(run, df, log_action)",
    "Backup-Verschlüsselung": "from extensions_v2_systemplus import page_backup_encryption; page_backup_encryption(run, df, BASE_DIR)",
    "Personalkosten": "from extensions_v2_systemplus import page_personnel_costs; page_personnel_costs(df)",
    "Hinweis-Center": "from extensions_v2_systemplus import page_notifications_bell; page_notifications_bell(run, df, current_user)",
    "Webhooks": "from extensions_v2_systemplus import page_webhooks; page_webhooks(run, df, log_action)",
}
TODAY = date.today()


@pytest.fixture
def db(tmp_path):
    path = make_db(tmp_path)
    with sqlite3.connect(path) as c:
        for t in ("shifts", "field_shifts", "invoice_items", "invoices", "offer_items", "offers", "projects",
                  "project_time", "payroll_records", "customers", "employees", "expenses"):
            c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM sqlite_sequence WHERE name=?", (t,))
        c.execute("INSERT INTO customers(customer_no, company, street, zip_city, sparte) VALUES('K-1','Test & Co <b>','Weg 1','12345 Ort','Sicherheit')")
        c.execute("INSERT INTO employees(employee_no, name, email, hourly_rate, active) VALUES('M-1','Erika Test','erika@example.com',20,1)")
        c.execute("INSERT INTO offers(offer_no, customer_id, offer_date, valid_until, description, net_total, vat_rate, vat_total, gross_total, status) "
                  "VALUES('AN-1',1,?,?,'Objektschutz',100,19,19,119,'offen')", (TODAY.isoformat(), TODAY.isoformat()))
        c.execute("INSERT INTO offer_items(offer_id, position, description, quantity, unit, unit_price, total) VALUES(1,1,'Wachdienst',4,'Std.',25,100)")
        c.execute("INSERT INTO projects(project_no, customer_id, project_name, status) VALUES('P-1',1,'Messe','aktiv')")
        c.execute("INSERT INTO project_time(project_id, employee_id, log_date, hours, billable) VALUES(1,1,?,8,1)", (TODAY.isoformat(),))
        c.execute("INSERT INTO shifts(shift_date, start_time, end_time, employee_id) VALUES(?, '22:00', '06:00', 1)", (TODAY.isoformat(),))
        c.execute("INSERT INTO invoices(invoice_no, customer_id, invoice_date, due_date, gross_total, net_total, status) "
                  "VALUES('RE-0001',1,?,?,5000,4201.68,'ueberfaellig')", (TODAY.isoformat(), (TODAY - timedelta(days=3)).isoformat()))
    return path


def _sql(db):
    def run(sql, params=()):
        with sqlite3.connect(db) as c:
            c.execute(sql, params)

    def df(sql, params=()):
        with sqlite3.connect(db) as c:
            return pd.read_sql_query(sql, c, params=params)
    return run, df


@pytest.mark.parametrize("page", list(STAGE_B_PAGES))
def test_page_renders_without_error(db, page):
    at = render(db, STAGE_B_PAGES[page])
    assert not at.exception, [e.message for e in at.exception]
    assert not at.error, [e.value for e in at.error]


def test_all_stage_b_pages_available():
    crm_stage8.page_available.cache_clear()
    assert all(crm_stage8.page_available(p) for p in STAGE_B_PAGES)
    assert crm_stage8.page_available("Intelligenter Import")


def test_offer_pdf_escapes_markup(db):
    _, df = _sql(db)
    pdf = prod1.offer_pdf_bytes(df, 1)
    assert pdf.startswith(b"%PDF") and prod1.offer_pdf_bytes(df, 999) is None


def test_invoice_number_issues():
    res = prod1.invoice_number_issues(["RE-0001", "RE-0002", "RE-0002", "RE-0005", "AB-1", "frei"])
    assert res["duplicates"] == ["RE-0002"]
    assert res["gaps"] == {"RE-": [3, 4]}
    assert res["odd"] == ["frei"]


def test_project_invoice_once_per_period(db):
    run, df = _sql(db)
    prod1.ensure_project_billing(run)
    refreshed = []
    nn = lambda *a: "RE-0002"
    day = TODAY.isoformat()
    no, problem = prod1.create_project_invoice(run, df, nn, refreshed.append, 1, day, day)
    assert problem is None and no == "RE-0002"
    item = df("SELECT quantity, unit_price, total FROM invoice_items i JOIN invoices v ON v.id=i.invoice_id WHERE v.invoice_no='RE-0002'").iloc[0]
    assert (item.quantity, item.unit_price, item.total) == (8, 20, 160)
    assert df("SELECT billed_eur FROM projects WHERE id=1").iloc[0, 0] == 160
    assert prod1.create_project_invoice(run, df, lambda *a: "RE-0003", refreshed.append, 1, day, day)[1] is not None


def test_shift_hours_over_midnight():
    assert sp.shift_hours("22:00", "06:00") == 8
    assert sp.shift_hours("06:00", "14:30") == 8.5


def test_liquidity_counts_overdue_in_first_week(db):
    _, df = _sql(db)
    start = TODAY - timedelta(days=TODAY.weekday())
    plan, _ = sp.liquidity_plan(df, start, 4, 1000)
    assert plan.iloc[0]["Eingänge"] == 5000 and plan.iloc[-1]["Saldo"] == 6000


def test_validation_finds_missing_email(db):
    _, df = _sql(db)
    res = sp.run_checks(df)
    assert len(res["Kunden ohne E-Mail"]) == 1
    assert res["Aktive Mitarbeiter ohne Stundensatz"].empty


def test_four_eyes(db):
    run, df = _sql(db)
    assert sp.request_approval(run, df, 1, "anna") is None
    assert sp.request_approval(run, df, 1, "anna") is not None
    aid = int(df("SELECT id FROM invoice_approvals").iloc[0, 0])
    assert "Vier-Augen" in sp.decide(run, df, aid, "anna", True)
    assert sp.decide(run, df, aid, "chef", True) is None
    assert df("SELECT status FROM invoice_approvals").iloc[0, 0] == "freigegeben"


def test_template_creates_week_once(db):
    run, df = _sql(db)
    sp.ensure_shift_templates(run)
    run("INSERT INTO shift_templates(name, start_time, end_time, location, weekdays) VALUES('Früh','06:00','14:00','Tor 1','0,2')")
    monday = TODAY - timedelta(days=TODAY.weekday()) + timedelta(days=7)
    assert sp.apply_template(run, df, 1, monday) == 2
    assert sp.apply_template(run, df, 1, monday) == 0


def test_backup_encryption_roundtrip(db):
    data = sp.snapshot_db(db)
    blob = sp.encrypt_bytes(data, "sehr-geheimes-pw")
    assert data not in blob and sp.decrypt_bytes(blob, "sehr-geheimes-pw") == data
    with pytest.raises(ValueError):
        sp.decrypt_bytes(blob, "falsch-falsch-falsch")


def test_personnel_costs_from_shifts(db):
    _, df = _sql(db)
    table = sp.personnel_costs(df, TODAY.strftime("%Y-%m"))
    assert table.iloc[0]["Stunden"] == 8 and table.iloc[0]["Kosten gesamt"] == 160


def test_notifications_created_once(db):
    run, df = _sql(db)
    assert sp.refresh_notifications(run, df) == 1
    assert sp.refresh_notifications(run, df) == 0


@pytest.mark.parametrize("url,ok", [("https://hooks.example.com/x", True), ("http://hooks.example.com", False),
                                    ("https://localhost/x", False), ("https://192.168.0.1/x", False), ("ftp://x", False)])
def test_webhook_url_rules(url, ok):
    assert (sp.valid_webhook_url(url) is None) == ok


def test_webhook_send_fails_gracefully_offline():
    assert sp.send_webhook("https://hooks.example.com/x", "test", {}).startswith("Fehler")
