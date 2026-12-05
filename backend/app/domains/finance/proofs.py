"""Receipts as proof: every money entry carries a photo/PDF of its receipt, or
the logger's explicit word that there was none ("no receipt" ticked by hand).

The check runs where entries are logged from the money forms; editing an old
entry can attach a receipt (or declare there was none) afterwards. Dues keep
their proof on the dues receipt, so a payment line points there.

Reviewers see one of three states per entry:
- `attached`  — a file is on it;
- `declared`  — the person who logged it said there was no receipt;
- `missing`   — neither (entries from before this rule, or a reference only)."""

from __future__ import annotations

import base64
import binascii

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from app.domains.finance.models import CashTransfer, DuesPayment, DuesReceipt, FundingLine, Spending

MAX_PROOF = 8 * 1024 * 1024
PROOF_TYPES = {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif", "application/pdf"}
NEED_PROOF = ("Attach a photo of the receipt, or tick “There was no receipt”.")


class ProofFileIn(BaseModel):
    """A receipt file sent inline (base64), so the money forms stay JSON."""

    name: str | None = Field(default=None, max_length=255)
    mime: str = Field(max_length=100)
    data: str = Field(description="The file's bytes, base64-encoded (a data: URL is accepted too).")


def _bad(msg: str, code: int = 422):
    raise HTTPException(code, msg)


def decode(f: ProofFileIn | None) -> tuple[bytes, str, str | None] | None:
    if f is None:
        return None
    raw = f.data.split(",", 1)[1] if f.data.startswith("data:") else f.data
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        _bad("The receipt file couldn't be read.")
    return check(data, f.mime, f.name)


def check(data: bytes | None, mime: str | None, name: str | None) -> tuple[bytes, str, str | None] | None:
    if not data:
        return None
    if len(data) > MAX_PROOF:
        _bad("The receipt is too big (8 MB at most).")
    mime = (mime or "").lower()
    if mime not in PROOF_TYPES:
        _bad("Upload the receipt as a photo (PNG, JPG, WebP, HEIC) or a PDF.")
    return data, mime, (name or None)


def require(file: tuple | None, no_receipt: bool) -> None:
    """New entries: a receipt, or the box ticked — not neither, not both."""
    if file is None and not no_receipt:
        _bad(NEED_PROOF)


def put(obj, file: tuple | None, no_receipt: bool) -> None:
    """Attach a file (which clears any "no receipt" word) or record that there
    was none (which removes a file only when the caller asked to)."""
    if file is not None:
        obj.proof, obj.proof_mime, obj.proof_name = file
        obj.no_receipt = False
    elif no_receipt:
        obj.proof, obj.proof_mime, obj.proof_name = None, None, None
        obj.no_receipt = True


def holder_of(db: Session, kind: str, obj):
    """The row that keeps the proof for a ledger entry."""
    if kind == "dues":
        if obj.receipt_id is None:
            _bad("This dues payment has no receipt to attach proof to (it predates receipts).", 409)
        return db.get(DuesReceipt, obj.receipt_id)
    return obj


def state(obj) -> str:
    if obj is None:
        return "missing"
    if obj.proof_mime:  # the bytes are deferred; the mime says a file is there
        return "attached"
    return "declared" if obj.no_receipt else "missing"


def info(obj) -> dict:
    return {"state": state(obj), "name": getattr(obj, "proof_name", None),
            "mime": getattr(obj, "proof_mime", None)}


def load_bytes(db: Session, model, oid: int):
    return db.scalar(select(model).options(undefer(model.proof)).where(model.id == oid))


MODELS = {"funding": FundingLine, "spending": Spending, "handover": CashTransfer, "dues": DuesPayment}
