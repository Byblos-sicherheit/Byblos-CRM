"""Nachgebaute Module Stufe A: prod2, polish, sysutils."""
import sqlite3
from datetime import date

import pandas as pd
import pytest

import crm_stage8
import extensions_v2_polish as polish
import extensions_v2_prod2 as prod2
import extensions_v2_sysutils as sysutils
from pagetest import make_db, render

STAGE_A_PAGES = {
    "Druckansicht Dienstplan": "from extensions_v2_prod2 import page_print_schedule; page_print_schedule(df)",
    "Interne Nachrichten": "from extensions_v2_prod2 import page_internal_chat; page_internal_chat(run, df, current_user)",
    "Globale Suche": "from extensions_v2_polish import page_global_search; page_global_search(df)",
    "Massenaktionen": ("from extensions_v2_polish import page_bulk_actions; page_bulk_actions(run, df, log_action, "
                       "refresh_invoice_totals, generate_invoice_pdf, queue_email)"),
    "PDF-Berichte": "from extensions_v2_polish import page_pdf_report; page_pdf_report(df, BASE_DIR)",
    "Protokoll-Export": "from extensions_v2_sysutils import page_protocol_export; page_protocol_export(df, BASE_DIR)",
    "Passwort-Generator": "from extensions_v2_sysutils import page_password_generator; page_password_generator(run, df, hash_password)",
    "Updates": "from extensions_v2_sysutils import page_update_checker; page_update_checker(get_setting, set_setting)",
}


@pytest.fixture
def db(tmp_path):
    path = make_db(tmp_path)
    with sqlite3.connect(path) as c:
        for table in ("shifts", "field_shifts", "invoice_items", "invoices", "offers", "objects", "projects",
                      "customers", "employees"):
            c.execute(f"DELETE FROM {table}")
            c.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        c.execute("INSERT INTO customers(customer_no, company, email) VALUES('K-1', 'Muster O''Brien GmbH', 'kunde@example.com')")
        c.execute("INSERT INTO employees(employee_no, name, active) VALUES('M-1', 'Erika Test', 1)")
        c.execute("INSERT INTO invoices(invoice_no, customer_id, invoice_date, due_date, gross_total, net_total, status) "
                  "VALUES('RE-1', 1, ?, '2020-01-01', 119, 100, 'ueberfaellig')", (date.today().isoformat(),))
        c.execute("INSERT INTO shifts(shift_date, start_time, end_time, employee_id, customer_id) VALUES(?, '06:00', '14:00', 1, 1)",
                  (date.today().isoformat(),))
    return path


def _sql(db):
    def run(sql, params=()):
        with sqlite3.connect(db) as c:
            c.execute(sql, params)

    def df(sql, params=()):
        with sqlite3.connect(db) as c:
            return pd.read_sql_query(sql, c, params=params)
    return run, df


@pytest.mark.parametrize("page", list(STAGE_A_PAGES))
def test_page_renders_without_error(db, page):
    at = render(db, STAGE_A_PAGES[page])
    assert not at.exception, [e.message for e in at.exception]
    assert not at.error, [e.value for e in at.error]


def test_pages_are_now_available():
    crm_stage8.page_available.cache_clear()
    assert all(crm_stage8.page_available(p) for p in STAGE_A_PAGES)


def test_schedule_html_escapes_and_lists_shift(db):
    _, df = _sql(db)
    start = prod2.week_start(date.today())
    rows = prod2.load_schedule(df, start)
    html = prod2.schedule_html(rows, start)
    assert "Erika Test" in html and "06:00" in html
    assert "O&#x27;Brien" in html


def test_chat_send_inbox_and_read(db):
    run, df = _sql(db)
    prod2.ensure_chat_table(run)
    assert prod2.send_message(run, "chef", "erika", "  ") == "Nachricht ist leer."
    assert prod2.send_message(run, "chef", "erika", "Bitte Schlüssel abholen") is None
    assert prod2.send_message(run, "chef", "", "Alle: Teamtreffen") is None
    assert len(prod2.inbox(df, "erika")) == 2
    assert len(prod2.inbox(df, "andere")) == 1
    prod2.mark_read(run, "erika")
    assert df("SELECT COUNT(*) n FROM internal_messages WHERE recipient='erika' AND read_at IS NULL").n[0] == 0


def test_global_search_finds_and_is_injection_safe(db):
    _, df = _sql(db)
    assert set(polish.global_search(df, "Muster")) == {"Kunden"}
    assert polish.global_search(df, "O'Brien")["Kunden"].iloc[0]["Firma"] == "Muster O'Brien GmbH"
    assert polish.global_search(df, "x' OR '1'='1") == {}
    assert polish.global_search(df, "M") == {}


def test_mark_paid_sets_status(db):
    run, df = _sql(db)
    refreshed = []
    polish.mark_paid(run, refreshed.append, [1], "2026-01-02")
    row = df("SELECT paid_amount, paid_date FROM invoices WHERE id=1").iloc[0]
    assert row.paid_amount == 119 and row.paid_date == "2026-01-02" and refreshed == [1]


def test_month_report_and_pdf(db):
    _, df = _sql(db)
    month = date.today().strftime("%Y-%m")
    figures = polish.month_report(df, month)
    assert figures["Umsatz brutto (Rechnungen)"] == 119
    assert figures["Schichten"] == 1
    assert polish.report_pdf(month, figures).startswith(b"%PDF")


def test_generated_passwords_pass_rules():
    for length in (10, 16, 32):
        pw = sysutils.generate_password(length)
        assert len(pw) == length and crm_stage8.password_problem(pw, pw) is None
    assert len({sysutils.generate_password() for _ in range(20)}) == 20


def test_set_user_password_rejects_weak(db):
    run, df = _sql(db)
    assert sysutils.set_user_password(run, lambda p: "h:" + p, 1, "aaaaaaaaaa") is not None
    assert sysutils.set_user_password(run, lambda p: "h:" + p, 1, "Gut-Byblos-2026!") is None
    assert df("SELECT password_hash FROM users WHERE id=1").iloc[0, 0] == "h:Gut-Byblos-2026!"


def test_protocol_filter(db):
    run, df = _sql(db)
    run("INSERT INTO audit_log(username, action, details) VALUES('a', 'x', '1')")
    run("INSERT INTO audit_log(username, action, details) VALUES('b', 'y', '2')")
    today = date.today()
    assert len(sysutils.load_protocol(df, today, today, "a")) == 1
    assert sysutils.to_excel(sysutils.load_protocol(df, today, today))[:2] == b"PK"


def test_version_and_commit_read_locally(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "9.9.9"\n')
    assert sysutils.installed_version(tmp_path) == "9.9.9"
    assert sysutils.git_commit(tmp_path) is None
    (tmp_path / ".git" / "refs" / "heads").mkdir(parents=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (tmp_path / ".git" / "refs" / "heads" / "main").write_text("abcdef1234567\n")
    assert sysutils.git_commit(tmp_path) == "abcdef1"
