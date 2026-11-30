"""Finance by event: an event sits in a season (picked from its start date),
owns its dues fee, budget and funding; the season's books are the sum of its
events plus the team-wide bucket; an event's managers edit its budget (and
only its budget) through the same grid."""

import json
from datetime import date

import pytest

from app.domains.access.models import AccessLevel
from app.domains.events import service as events_service
from app.domains.events.models import Event, EventCategory, EventTeam, EventTeamMember
from app.domains.finance.models import BudgetLine, DuesTier, FinanceSeason, FundingLine, FundingStatus, Spending


def _grant(db, org, who, *privs):
    level = db.get(AccessLevel, org[who].access_level_id)
    level.privileges = json.dumps(sorted(set(json.loads(level.privileges)) | set(privs)))
    db.commit()


@pytest.fixture()
def books(db_session, org):
    db = db_session
    s3 = FinanceSeason(name="S3", status="closed", start_date=date(2025, 9, 1), end_date=date(2026, 8, 31))
    s4 = FinanceSeason(name="S4", status="active", start_date=date(2026, 9, 1))
    db.add_all([s3, s4])
    db.flush()
    preset = DuesTier(season_id=s4.id, name="Active", monthly_fee=600, months=7)
    db.add(preset)
    rov = Event(name="ROV27", start_date=date(2026, 10, 1))  # season picked from the date
    gt = Event(name="GT S4", start_date=date(2026, 9, 15))
    db.add_all([rov, gt])
    db.flush()
    cat = EventCategory(event_id=rov.id, name="Main")
    db.add(cat)
    db.flush()
    team = EventTeam(category_id=cat.id, name="ROV team")
    db.add(team)
    db.flush()
    db.add(EventTeamMember(team_id=team.id, user_id=org["student"].id))
    db.commit()
    _grant(db, org, "cfo", "finance.view")
    return {"s3": s3, "s4": s4, "preset": preset, "rov": rov, "gt": gt}


def test_new_event_lands_in_the_season_of_its_start_date(db_session, books):
    assert books["rov"].season_id == books["s4"].id
    old = Event(name="ROV26", start_date=date(2026, 3, 1))
    db_session.add(old)
    db_session.commit()
    assert old.season_id == books["s3"].id
    # dates move: the season follows (it was the dates' own pick)
    old.start_date = date(2026, 11, 1)
    db_session.commit()
    assert old.season_id == books["s4"].id


def test_a_hand_picked_season_stays_when_dates_move(db_session, books):
    ev = books["gt"]
    ev.season_id = books["s3"].id
    db_session.commit()
    ev.start_date = date(2026, 12, 1)
    db_session.commit()
    assert ev.season_id == books["s3"].id


def test_budget_lines_follow_their_event_between_seasons(db_session, books):
    line = BudgetLine(season_id=books["s3"].id, event_id=books["rov"].id, item="Thruster", unit_price=100,
                      required_qty=2)
    db_session.add(line)
    db_session.commit()
    assert line.season_id == books["s4"].id  # put in the event's season
    books["rov"].season_id = books["s3"].id
    db_session.commit()
    db_session.refresh(line)
    assert line.season_id == books["s3"].id


def test_event_fee_from_a_preset_then_edited(login, db_session, org, books):
    admin = login("admin")
    r = admin.put(f"/api/finance/events/{books['rov'].id}/finance", json={"preset_id": books["preset"].id})
    assert r.status_code == 200, r.text
    assert (r.json()["monthly_fee"], r.json()["months"]) == (600, 7)
    lines = admin.get("/api/finance/dues").json()["rows"][0]["lines"]
    assert lines[0]["tier"] == "Active" and lines[0]["total"] == 4200
    r = admin.put(f"/api/finance/events/{books['rov'].id}/finance", json={"monthly_fee": 500, "one_time_fee": 250})
    assert r.json()["monthly_fee"] == 500
    line = admin.get("/api/finance/dues").json()["rows"][0]["lines"][0]
    assert line["tier"] == "Event fee" and line["total"] == 500 * 7 + 250
    assert login("cfo").put(f"/api/finance/events/{books['rov'].id}/finance", json={"months": 1}).status_code == 403


def test_season_is_the_sum_of_its_events_and_team_wide(login, db_session, books):
    db = db_session
    s4, rov, gt = books["s4"], books["rov"], books["gt"]
    rov.dues_monthly_fee, rov.dues_months = 600, 7
    db.add_all([
        BudgetLine(season_id=s4.id, event_id=rov.id, item="Thruster", unit_price=1000, required_qty=2),
        BudgetLine(season_id=s4.id, event_id=gt.id, item="Kits", unit_price=300, required_qty=1),
        BudgetLine(season_id=s4.id, item="Workshop rent", unit_price=500, required_qty=1),  # team-wide
        Spending(season_id=s4.id, event_id=rov.id, item="Thruster", count=1, unit_cost=900),
        FundingLine(season_id=s4.id, event_id=rov.id, source="ROV sponsor", amount=1500,
                    status=FundingStatus.SECURED),
        FundingLine(season_id=s4.id, source="Grant", amount=400, status=FundingStatus.EXPECTED),
    ])
    db.commit()
    body = login("cfo").get(f"/api/finance/seasons/{s4.id}/events").json()
    rows = {r["name"]: r for r in body["rows"]}
    assert set(rows) == {"ROV27", "GT S4", "Team-wide"}
    assert rows["ROV27"]["needed"] == 2000 and rows["ROV27"]["spent"] == 900
    assert rows["ROV27"]["funding_secured"] == 1500 and rows["ROV27"]["dues_projected"] == 4200
    assert rows["ROV27"]["gap"] == 2000 - 1500 - 4200
    assert rows["Team-wide"]["needed"] == 500 and rows["Team-wide"]["funding_expected"] == 400
    assert body["totals"]["needed"] == 2000 + 300 + 500
    assert body["totals"]["spent"] == 900


def test_event_managers_edit_only_their_events_budget(login, db_session, org, books, monkeypatch):
    rov, gt = books["rov"], books["gt"]
    lead = org["student"]
    monkeypatch.setattr(events_service, "can_manage_event",
                        lambda db, user, eid: user.id == lead.id and eid == rov.id)
    db_session.add(BudgetLine(season_id=books["s4"].id, event_id=gt.id, item="Kits", unit_price=300,
                              required_qty=1))
    db_session.commit()
    me = login("student")
    assert me.get("/api/bulk/budget_lines").status_code == 403  # the whole sheet: finance only
    assert me.get(f"/api/bulk/budget_lines?event_id={gt.id}").status_code == 403
    sheet = me.get(f"/api/bulk/budget_lines?event_id={rov.id}")
    assert sheet.status_code == 200 and sheet.json()["rows"] == []  # GT's line is not in its slice
    r = me.post(f"/api/bulk/budget_lines?event_id={rov.id}", json={"rows": [
        {"id": "", "item": "Camera", "unit_price": "800", "required_qty": "1",
         "event_id": str(gt.id), "season_id": str(books["s3"].id)}]}).json()
    assert r["ok"], r
    line = db_session.query(BudgetLine).filter_by(item="Camera").one()
    assert line.event_id == rov.id and line.season_id == books["s4"].id  # can't be pointed elsewhere
    gt_line = db_session.query(BudgetLine).filter_by(item="Kits").one()
    bad = me.post(f"/api/bulk/budget_lines?event_id={rov.id}", json={"rows": [], "deletes": [gt_line.id]}).json()
    assert not bad["ok"]
    # its money: the manager sees it without finance.view, can edit the budget but not the fee
    money = me.get(f"/api/finance/events/{rov.id}").json()
    assert money["needed"] == 800 and money["can_edit_budget"] and not money["can_edit_fee"]
    assert "dues_roster" not in money
    assert me.get(f"/api/finance/events/{gt.id}").status_code == 403
