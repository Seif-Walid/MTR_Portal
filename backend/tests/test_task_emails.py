"""Assigning a task emails the assignee, once the assignment is committed."""

import pytest

from app.domains.notifications import service as notifications
from tests.conftest import make_task


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[tuple[str, str, str, str]] = []
    # deliver inline so the test can see what went out
    monkeypatch.setattr(notifications, "_start_delivery", lambda batch: sent.extend(batch))
    return sent


def test_assigning_a_task_emails_the_assignee(login, org, outbox):
    r = login("mech_lead").post(
        "/api/tasks",
        json={
            "title": "Wire the arm",
            "description": "Use the new harness",
            "assignee_ids": [org["mech_emp"].id],
            "due_date": "2026-12-01",
        },
    )
    assert r.status_code == 201, r.text
    task_id = r.json()[0]["id"]
    assert len(outbox) == 1
    to, subject, text, html = outbox[0]
    assert to == org["mech_emp"].email
    assert subject == "New task: Wire the arm"
    assert org["mech_lead"].full_name in text
    assert "Use the new harness" in text
    assert "Due: Tue 01 Dec 2026" in text
    assert f"/tasks?task={task_id}" in text and f"/tasks?task={task_id}" in html


def test_multi_assignee_task_emails_each_person(login, org, outbox):
    r = login("mech_lead").post(
        "/api/tasks", json={"title": "Team job", "assignee_ids": [org["mech_emp"].id]}
    )
    assert r.status_code == 201
    make_task(login, "cto", org, "sw_emp")
    assert {to for to, *_ in outbox} == {org["mech_emp"].email, org["sw_emp"].email}


def test_failed_assignment_sends_nothing(login, org, outbox):
    # cfo is not above mech_emp, so the assignment is refused
    r = login("cfo").post(
        "/api/tasks", json={"title": "nope", "assignee_ids": [org["mech_emp"].id]}
    )
    assert r.status_code in (403, 404)
    assert outbox == []


def test_assignee_without_email_is_skipped(login, org, outbox, db_session):
    org["mech_emp"].email = None
    db_session.commit()
    make_task(login, "mech_lead", org, "mech_emp")
    assert outbox == []


def test_self_assigned_task_still_emails(org, outbox, db_session):
    from app.domains.notifications.models import NotificationType
    from app.domains.tasks.models import Task

    me = org["mech_lead"]
    task = Task(title="Note to self", assigner_id=me.id, assignee_id=me.id)
    db_session.add(task)
    db_session.flush()
    notifications.notify(db_session, me.id, NotificationType.TASK_ASSIGNED, "x", task_id=task.id)
    db_session.commit()
    assert len(outbox) == 1
    assert outbox[0][0] == me.email
    assert "You assigned yourself a task" in outbox[0][2]


# --- changes to an existing task are emailed too -----------------------------

def _assigned(login, org, outbox, **extra) -> int:
    r = login("mech_lead").post(
        "/api/tasks",
        json={"title": "Wire the arm", "assignee_ids": [org["mech_emp"].id], **extra},
    )
    assert r.status_code == 201, r.text
    outbox.clear()  # drop the assignment mail
    return r.json()[0]["id"]


def test_moving_the_due_date_earlier_emails_the_assignee(login, org, outbox):
    task_id = _assigned(login, org, outbox, due_date="2026-12-10")
    r = login("mech_lead").patch(f"/api/tasks/{task_id}", json={"due_date": "2026-12-03"})
    assert r.status_code == 200, r.text
    assert len(outbox) == 1
    to, subject, text, html = outbox[0]
    assert to == org["mech_emp"].email
    assert "due date moved earlier" in subject
    assert "Thu 10 Dec 2026 → Thu 03 Dec 2026" in text
    assert f"/tasks?task={task_id}" in html


def test_moving_the_due_date_later_and_clearing_it(login, org, outbox):
    task_id = _assigned(login, org, outbox, due_date="2026-12-10")
    lead = login("mech_lead")
    lead.patch(f"/api/tasks/{task_id}", json={"due_date": "2026-12-20"})
    lead.patch(f"/api/tasks/{task_id}", json={"clear_due_date": True})
    assert "due date moved later" in outbox[0][1]
    assert "due date removed" in outbox[1][1]


def test_changing_the_description_emails_the_new_text(login, org, outbox):
    task_id = _assigned(login, org, outbox)
    r = login("mech_lead").patch(
        f"/api/tasks/{task_id}", json={"description": "Use the blue harness instead"}
    )
    assert r.status_code == 200
    assert len(outbox) == 1
    assert "description updated" in outbox[0][1]
    assert "Use the blue harness instead" in outbox[0][2]


def test_an_edit_that_changes_nothing_sends_nothing(login, org, outbox):
    task_id = _assigned(login, org, outbox, due_date="2026-12-10")
    login("mech_lead").patch(f"/api/tasks/{task_id}", json={"due_date": "2026-12-10"})
    assert outbox == []


def test_deleting_a_task_emails_the_assignee(login, org, outbox):
    task_id = _assigned(login, org, outbox)
    r = login("admin").delete(f"/api/tasks/{task_id}")
    assert r.status_code == 204
    recipients = {to for to, *_ in outbox}
    assert org["mech_emp"].email in recipients and org["mech_lead"].email in recipients
    to, subject, text, html = outbox[0]
    assert "deleted the task 'Wire the arm'" in subject
    assert "/tasks?task=" not in text


def test_status_change_emails_the_assigner(login, org, outbox):
    task_id = _assigned(login, org, outbox)
    r = login("mech_emp").patch(f"/api/tasks/{task_id}/status", json={"status": "in_progress"})
    assert r.status_code == 200, r.text
    assert [to for to, *_ in outbox] == [org["mech_lead"].email]


def test_blocking_emails_the_reason(login, org, outbox):
    task_id = _assigned(login, org, outbox)
    r = login("mech_emp").patch(
        f"/api/tasks/{task_id}/blocked", json={"is_blocked": True, "reason": "Waiting on motors"}
    )
    assert r.status_code == 200, r.text
    assert [to for to, *_ in outbox] == [org["mech_lead"].email]
    assert "Reason: Waiting on motors" in outbox[0][2]
