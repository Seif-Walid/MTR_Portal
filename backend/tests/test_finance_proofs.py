"""Receipts as proof: every money entry carries a photo/PDF of its receipt, or
the logger's own word (ticked by hand) that there was none."""

import base64

from tests.test_finance_entries import fin  # noqa: F401  (fixture)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
FILE = {"name": "bill.png", "mime": "image/png", "data": "data:image/png;base64," + base64.b64encode(PNG).decode()}


def _spend(cfo, fin, **extra):
    return cfo.post("/api/finance/money-out", json={
        "item": "Thruster", "amount": 300, "method_id": fin["cash"].id, **extra})


def _entry(client, kind, eid):
    return next(e for e in client.get("/api/finance/ledger").json()["entries"] if e["kind"] == kind and e["id"] == eid)


def test_money_needs_a_receipt_or_the_box_ticked(login, fin):
    cfo = login("cfo")
    r = _spend(cfo, fin)
    assert r.status_code == 422 and "no receipt" in r.text
    assert cfo.post("/api/finance/money-in/funding", json={"amount": 100, "party_name": "X"}).status_code == 422
    assert cfo.post("/api/finance/handover", json={"to_user_id": 1, "amount": 1}).status_code == 422


def test_attached_receipt_is_kept_and_served(login, fin):
    cfo = login("cfo")
    r = _spend(cfo, fin, proof=FILE)
    assert r.status_code == 200, r.text
    e = _entry(cfo, "spending", r.json()["id"])
    assert e["proof"] == {"state": "attached", "name": "bill.png", "mime": "image/png"}
    got = cfo.get(f"/api/finance/entries/spending/{e['id']}/proof")
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"


def test_no_receipt_is_recorded_as_the_loggers_word(login, fin):
    cfo = login("cfo")
    eid = _spend(cfo, fin, no_receipt=True).json()["id"]
    assert _entry(cfo, "spending", eid)["proof"]["state"] == "declared"
    assert cfo.get(f"/api/finance/entries/spending/{eid}/proof").status_code == 404
    # a receipt found later replaces the "no receipt" word
    r = cfo.put(f"/api/finance/entries/spending/{eid}/proof", json={"proof": FILE})
    assert r.status_code == 200 and r.json()["state"] == "attached"
    assert _entry(cfo, "spending", eid)["proof"]["state"] == "attached"


def test_bad_receipt_files_are_refused(login, fin):
    cfo = login("cfo")
    exe = {"name": "x.exe", "mime": "application/x-msdownload", "data": base64.b64encode(b"MZ").decode()}
    assert _spend(cfo, fin, proof=exe).status_code == 422
    assert _spend(cfo, fin, proof={**FILE, "data": "not base64!!"}).status_code == 422
