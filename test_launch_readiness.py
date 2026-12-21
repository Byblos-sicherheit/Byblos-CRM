"""launch-readiness auf das CRM angewendet: Sitzungen widerrufen (B) und Indizes (C, Day 1)."""
import sqlite3

import pytest

import crm_stage8 as s8
from pagetest import make_db, render


@pytest.fixture
def conn(tmp_path):
    c = sqlite3.connect(make_db(tmp_path))
    c.execute("INSERT INTO users(username, password_hash, role, active) VALUES('erika', 'h1', 'Mitarbeiter', 1)")
    c.commit()
    yield c
    c.close()


def test_fingerprint_stable_until_something_changes(conn):
    fp = s8.session_fingerprint(conn, "erika")
    assert fp and fp == s8.session_fingerprint(conn, "erika")


@pytest.mark.parametrize("change", [
    "UPDATE users SET password_hash='h2' WHERE username='erika'",
    "UPDATE users SET role='Admin' WHERE username='erika'",
])
def test_fingerprint_changes_on_password_or_role(conn, change):
    fp = s8.session_fingerprint(conn, "erika")
    conn.execute(change)
    assert s8.session_fingerprint(conn, "erika") != fp


def test_deactivated_or_deleted_user_has_no_session(conn):
    conn.execute("UPDATE users SET active=0 WHERE username='erika'")
    assert s8.session_fingerprint(conn, "erika") is None
    assert s8.session_fingerprint(conn, "gibt-es-nicht") is None


def test_logout_one_user_everywhere(conn):
    fp_e, fp_a = s8.session_fingerprint(conn, "erika"), s8.session_fingerprint(conn, "admin")
    s8.logout_user_everywhere(conn, "erika")
    assert s8.session_fingerprint(conn, "erika") != fp_e
    assert s8.session_fingerprint(conn, "admin") == fp_a


def test_logout_everyone(conn):
    before = [s8.session_fingerprint(conn, u) for u in ("erika", "admin")]
    s8.logout_everyone(conn)
    assert [s8.session_fingerprint(conn, u) for u in ("erika", "admin")] != before
    assert all(a != b for a, b in zip(before, [s8.session_fingerprint(conn, u) for u in ("erika", "admin")]))


@pytest.mark.parametrize("query", [
    "SELECT * FROM invoices WHERE customer_id=1",
    "SELECT * FROM invoices WHERE status='offen'",
    "SELECT * FROM invoice_items WHERE invoice_id=1",
    "SELECT * FROM shifts WHERE shift_date='2026-01-01'",
    "SELECT * FROM field_shifts WHERE shift_date='2026-01-01'",
    "SELECT * FROM audit_log WHERE username='a'",
    "SELECT * FROM login_attempts WHERE username='a' AND success=0",
    "SELECT * FROM expenses WHERE bwa_month='2026-01'",
    "SELECT * FROM offers WHERE customer_id=1",
])
def test_hot_queries_use_an_index(conn, query):
    plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + query))
    assert "USING INDEX" in plan or "USING COVERING INDEX" in plan, plan


def test_ensure_indexes_is_idempotent(conn):
    s8.ensure_indexes(conn)
    s8.ensure_indexes(conn)


def test_session_page_renders(tmp_path):
    db = make_db(tmp_path)
    at = render(db, "from extensions_v2_security import page_rate_limit_monitor; page_rate_limit_monitor(df, run)")
    assert not at.exception, [e.message for e in at.exception]
    assert any("Sitzungen" in s.value for s in at.subheader)


@pytest.mark.parametrize("change", [
    "UPDATE users SET active=0 WHERE username='erika'",
    "UPDATE users SET role='Admin' WHERE username='erika'",
    "UPDATE users SET session_version=session_version+1 WHERE username='erika'",
    "INSERT INTO settings(key, value) VALUES('session_global_version', '7')",
])
def test_open_session_ends_after_account_change(tmp_path, change):
    db = make_db(tmp_path)
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO users(username, password_hash, role, active) VALUES('erika', 'h1', 'Mitarbeiter', 1)")
    at = render(db, "app.main()", username="erika", role="Mitarbeiter")
    assert not at.exception, [e.message for e in at.exception]
    assert not any("Sitzung wurde beendet" in w.value for w in at.warning)
    with sqlite3.connect(db) as c:
        c.execute(change)
    at.run()
    assert any("Sitzung wurde beendet" in w.value for w in at.warning)
    assert "user" not in at.session_state


def test_unchanged_session_survives_reruns(tmp_path):
    db = make_db(tmp_path)
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO users(username, password_hash, role, active) VALUES('erika', 'h1', 'Mitarbeiter', 1)")
    at = render(db, "app.main()", username="erika", role="Mitarbeiter")
    at.run()
    assert "user" in at.session_state
    assert not any("Sitzung wurde beendet" in w.value for w in at.warning)
