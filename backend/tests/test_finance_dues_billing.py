"""Dues billed per event: the monthly installment schedule, paying off the
oldest first, lateness, numbered receipts (logged by a holder or reported by
the member and confirmed), the receipt PDF and mail, and the daily notice /
late-reminder job."""

import io
import json
import types
from datetime import date

import pytest

from app.domains.access.models import AccessLevel
from app.domains.events.models import Event, EventCategory, EventTeam, EventTeamMember
from app.domains.finance import billing, dues_jobs, mails
from app.domains.finance.models import (
    DuesMailLog,
    DuesPayment,
    DuesReceipt,
    DuesTier,
    FinanceOption,
    FinanceSeason,
)
from app.domains.notifications.models import Notification


def _grant(db, org, who, *privs):
    level = db.get(AccessLevel, org[who].access_level_id)
    level.privileges = json.dumps(sorted(set(json.loads(level.privileges)) | set(privs)))
    db.commit()


@pytest.fixture()
def sent(monkeypatch):
    """Every dues mail, delivered synchronously instead of on a thread."""
    out = []

    def fake_send(to, subject, text, html=None, **kw):
        out.append({"to": to, "subject": subject, "text": text, "html": html,
                    "attachments": kw.get("attachments"), "from": kw.get("from_address")})
        return True

    class SyncThread:
        def __init__(self, target, args=(), **_kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(mails, "send_email", fake_send)
    monkeypatch.setattr(mails, "threading", types.SimpleNamespace(Thread=SyncThread))
    return out


@pytest.fixture()
def dues(db_session, org):
    db = db_session
    season = FinanceSeason(name="S4", status="active", start_date=date(2026, 9, 1),
                           collect_day=1, grace_days=7, remind_every_days=7)
    db.add(season)
    db.flush()
    cash = FinanceOption(list_key="payment_method", value="Cash", sort_order=0)
    insta = FinanceOption(list_key="payment_method", value="InstaPay", sort_order=1)
    active = DuesTier(season_id=season.id, name="Active", monthly_fee=600, months=7)
    member = DuesTier(season_id=season.id, name="Member", monthly_fee=200, months=3, one_time_fee=100)
    db.add_all([cash, insta, active, member])
    db.flush()
    rov = Event(name="ROV27", season_id=season.id, dues_tier_id=active.id, dues_monthly_fee=600, dues_months=7)
    gt = Event(name="GT S4", season_id=season.id, dues_tier_id=member.id, dues_monthly_fee=200, dues_months=3,
               dues_one_time_fee=100, dues_start=date(2026, 10, 1))
    db.add_all([rov, gt])
    db.flush()
    teams = {}
    for ev in (rov, gt):
        cat = EventCategory(event_id=ev.id, name="Main")
        db.add(cat)
        db.flush()
        t = EventTeam(category_id=cat.id, name=f"{ev.name} team")
        db.add(t)
        db.flush()
        teams[ev.name] = t
    db.add_all([
        EventTeamMember(team_id=teams["ROV27"].id, user_id=org["student"].id),
        EventTeamMember(team_id=teams["GT S4"].id, user_id=org["student"].id),
        EventTeamMember(team_id=teams["GT S4"].id, user_id=org["comp_member"].id),
    ])
    db.commit()
    _grant(db, org, "cfo", "finance.view", "finance.handle_cash")
    return {"season": season, "cash": cash, "insta": insta, "rov": rov, "gt": gt}


def _st(db, dues, who, on):
    return billing.member_statement(db, dues["season"], who.id, on)


def test_each_event_bills_its_own_installments(db_session, org, dues):
    st = _st(db_session, dues, org["student"], date(2026, 9, 1))
    lines = {ln["event"]: ln for ln in st["lines"]}
    rov, gt = lines["ROV27"], lines["GT S4"]
    assert [i["month"] for i in rov["installments"]][:2] == ["2026-09", "2026-10"] and rov["total"] == 4200
    # GT starts in October; its one-time fee rides on the first installment
    assert gt["installments"][0] == {"month": "2026-10", "due_on": "2026-10-01", "amount": 300.0,
                                     "paid": 0.0, "status": "upcoming"}
    assert gt["total"] == 700
    assert st["totals"]["total"] == 4900 and st["totals"]["due_this_month"] == 600
    assert st["totals"]["owed_now"] == 600 and st["totals"]["overdue"] == 0


def test_late_after_the_grace_days(db_session, org, dues):
    six = _st(db_session, dues, org["student"], date(2026, 9, 7))
    assert six["lines"][0]["installments"][0]["status"] == "due" and six["totals"]["overdue"] == 0
    seven = _st(db_session, dues, org["student"], date(2026, 9, 8))
    assert seven["lines"][0]["installments"][0]["status"] == "overdue"
    assert seven["totals"]["overdue"] == 600 and seven["totals"]["days_late"] == 7


def test_collect_day_moves_the_due_date(db_session, org, dues):
    dues["season"].collect_day = 10
    db_session.commit()
    st = _st(db_session, dues, org["student"], date(2026, 9, 5))
    assert st["lines"][0]["installments"][0]["due_on"] == "2026-09-10"
    assert st["totals"]["owed_now"] == 0


def test_payments_pay_the_oldest_first_and_old_rows_spread(db_session, org, dues):
    db = db_session
    db.add_all([
        DuesPayment(season_id=dues["season"].id, member_id=org["student"].id, paid_on=date(2026, 9, 2),
                    amount=200, event_id=dues["gt"].id),
        # spreadsheet-era: no event — goes to the oldest unpaid installments of any event
        DuesPayment(season_id=dues["season"].id, member_id=org["student"].id, paid_on=date(2026, 9, 3),
                    amount=1000),
    ])
    db.commit()
    st = _st(db, dues, org["student"], date(2026, 10, 1))
    rov = next(ln for ln in st["lines"] if ln["event"] == "ROV27")
    gt = next(ln for ln in st["lines"] if ln["event"] == "GT S4")
    assert rov["installments"][0]["status"] == "paid"  # Sep 600 from the no-event payment
    assert gt["installments"][0]["paid"] == 200  # the GT payment, its own event
    assert rov["installments"][1]["paid"] == 400  # the rest of the no-event money
    assert st["totals"]["paid"] == 1200


def test_holder_logs_a_payment_and_the_member_gets_a_receipt(login, db_session, org, dues, sent):
    r = login("cfo").post("/api/finance/money-in/dues", json={"no_receipt": True, 
        "member_id": org["student"].id, "amount": 800, "method_id": dues["cash"].id,
        "paid_on": "2026-09-02"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["number"] == "MTR-R-2026-0001"
    rec = db_session.get(DuesReceipt, body["receipt_id"])
    pays = db_session.query(DuesPayment).filter_by(receipt_id=rec.id).all()
    assert sum(p.amount for p in pays) == 800 and all(p.event_id is not None for p in pays)
    assert len(sent) == 1
    mail = sent[0]
    assert mail["to"] == org["student"].email and "MTR-R-2026-0001" in mail["subject"]
    assert "ROV27" in mail["text"] and mail["from"] == "finance@mindtechrobotics.com"
    (name, pdf, mime), = mail["attachments"]
    assert name == "MTR-R-2026-0001.pdf" and mime == "application/pdf" and pdf[:4] == b"%PDF"
    assert db_session.query(Notification).filter_by(user_id=org["student"].id, type="dues_receipt").count() == 1
    # the member sees it, with the months it paid
    me = login("student").get("/api/finance/me/dues").json()
    (receipt,) = me["receipts"]
    assert receipt["number"] == "MTR-R-2026-0001"
    assert receipt["lines"][0]["months"] == ["2026-09"] or "2026-09" in receipt["lines"][0]["months"]
    assert login("student").get(f"/api/finance/receipts/{rec.id}/pdf").content[:4] == b"%PDF"


def test_explicit_split_must_be_events_the_member_owes(login, org, dues):
    other = Event(name="Elsewhere")
    cfo = login("cfo")
    r = cfo.post("/api/finance/money-in/dues", json={"no_receipt": True, 
        "member_id": org["comp_member"].id, "method_id": dues["cash"].id,
        "lines": [{"event_id": dues["rov"].id, "amount": 600}]})
    assert r.status_code == 422 and "ROV27" in r.text
    assert other.name  # keep linters quiet


def test_member_reports_online_payment_then_holder_confirms(login, db_session, org, dues, sent):
    student = login("student")
    r = student.post("/api/finance/me/report-payment", data={
        "method_id": str(dues["insta"].id), "paid_on": "2026-09-03", "amount": "600",
        "reference": "IPN-123"}, files={"proof": ("shot.png", io.BytesIO(b"\x89PNG fake"), "image/png")})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    # pending: not paid yet, not anyone's cash
    assert db_session.query(DuesPayment).count() == 0
    me = student.get("/api/finance/me/dues").json()
    assert me["receipts"][0]["status"] == "pending" and me["statement"]["totals"]["paid"] == 0
    assert db_session.query(Notification).filter_by(user_id=org["cfo"].id, type="dues_reported").count() == 1
    cfo = login("cfo")
    pending = cfo.get("/api/finance/pending-receipts").json()["receipts"]
    assert [p["id"] for p in pending] == [rid] and pending[0]["has_proof"]
    assert cfo.get(f"/api/finance/receipts/{rid}/proof").content == b"\x89PNG fake"
    assert login("comp_member").get(f"/api/finance/receipts/{rid}/proof").status_code == 404
    ok = cfo.post(f"/api/finance/receipts/{rid}/confirm", json={})
    assert ok.status_code == 200, ok.text
    assert ok.json()["number"] == "MTR-R-2026-0001"
    p = db_session.query(DuesPayment).one()
    assert p.holder_id == org["cfo"].id and p.amount == 600 and p.event_id == dues["rov"].id
    assert len(sent) == 1 and sent[0]["attachments"]
    assert cfo.post(f"/api/finance/receipts/{rid}/confirm", json={}).status_code == 409


def test_report_needs_proof_or_reference_and_rejection_tells_the_member(login, db_session, org, dues, sent):
    student = login("student")
    bad = student.post("/api/finance/me/report-payment", data={
        "method_id": str(dues["insta"].id), "paid_on": "2026-09-03", "amount": "600"})
    assert bad.status_code == 422
    rid = student.post("/api/finance/me/report-payment", data={
        "method_id": str(dues["insta"].id), "paid_on": "2026-09-03", "amount": "600",
        "reference": "x"}).json()["id"]
    assert login("cfo").post(f"/api/finance/receipts/{rid}/reject",
                             json={"reason": "no transfer with that reference"}).status_code == 200
    assert db_session.get(DuesReceipt, rid).status == "rejected"
    assert len(sent) == 1 and "no transfer with that reference" in sent[0]["text"]


def test_dues_are_private(login, org, dues):
    rid = login("cfo").post("/api/finance/money-in/dues", json={"no_receipt": True, 
        "member_id": org["student"].id, "amount": 600, "method_id": dues["cash"].id}).json()["receipt_id"]
    assert login("comp_member").get(f"/api/finance/receipts/{rid}/pdf").status_code == 404
    assert login("comp_member").get(f"/api/finance/members/{org['student'].id}/dues").status_code == 403
    assert login("comp_member").get("/api/finance/me/dues").json()["receipts"] == []
    assert login("cfo").get(f"/api/finance/members/{org['student'].id}/dues").status_code == 200


def test_daily_job_notices_then_weekly_late_reminders(db_session, org, dues, sent):
    db = db_session
    season = dues["season"]
    # mail off: the job sends nothing
    assert dues_jobs.run_daily(db, date(2026, 9, 1)) == []
    season.dues_mail_enabled = True
    db.commit()
    first = dues_jobs.run_daily(db, date(2026, 9, 1))
    # only the student owes for September (GT starts in October)
    assert [(s["member_id"], s["kind"], s["amount"]) for s in first] == [(org["student"].id, "notice", 600)]
    assert "ROV27" in sent[0]["text"] and sent[0]["to"] == org["student"].email
    assert dues_jobs.run_daily(db, date(2026, 9, 1)) == []  # once per month
    assert dues_jobs.run_daily(db, date(2026, 9, 7)) == []  # 6 days: not late yet
    late = dues_jobs.run_daily(db, date(2026, 9, 8))
    assert [(s["kind"], s["amount"]) for s in late] == [("overdue", 600)]
    assert "7 days late" in sent[-1]["subject"]
    assert dues_jobs.run_daily(db, date(2026, 9, 9)) == []
    assert dues_jobs.run_daily(db, date(2026, 9, 14)) == []
    assert [s["kind"] for s in dues_jobs.run_daily(db, date(2026, 9, 15))] == ["overdue"]
    assert db.query(DuesMailLog).count() == 3
    # paid up: no more reminders
    db.add(DuesPayment(season_id=season.id, member_id=org["student"].id, paid_on=date(2026, 9, 16),
                       amount=600, event_id=dues["rov"].id))
    db.commit()
    assert dues_jobs.run_daily(db, date(2026, 9, 22)) == []


def test_preview_and_send_now(login, db_session, org, dues, sent, monkeypatch):
    monkeypatch.setattr(dues_jobs, "cairo_now", lambda: __import__("datetime").datetime(2026, 10, 1, 10))
    prev = login("cfo").get("/api/finance/dues-mail/preview?on=2026-10-01").json()["mails"]
    assert {(m["member_id"], m["kind"]) for m in prev} == {(org["student"].id, "notice"),
                                                           (org["comp_member"].id, "notice")}
    student = next(m for m in prev if m["member_id"] == org["student"].id)
    assert student["amount"] == 600 + 600 + 300 and not student["mail_enabled"]
    assert sent == []
    assert login("cfo").post("/api/finance/dues-mail/send-now",
                             json={"season_id": dues["season"].id}).status_code == 403
    r = login("admin").post("/api/finance/dues-mail/send-now", json={
        "season_id": dues["season"].id, "member_ids": [org["comp_member"].id]})
    assert r.status_code == 200, r.text
    assert [m["member_id"] for m in r.json()["sent"]] == [org["comp_member"].id]
    assert len(sent) == 1 and "GT S4" in sent[0]["text"]


def test_event_dues_start_is_set_with_the_tier(login, db_session, dues):
    r = login("admin").put(f"/api/finance/events/{dues['rov'].id}/dues-tier",
                           json={"dues_start": "2026-11-15"})
    assert r.status_code == 200
    db_session.refresh(dues["rov"])
    assert dues["rov"].dues_start == date(2026, 11, 1) and dues["rov"].dues_tier_id is not None
