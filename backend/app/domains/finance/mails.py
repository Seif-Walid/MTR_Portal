"""Dues mail: the collection notice, the receipt, the late reminder, and a
turned-down payment report. Every mail lists each event the member owes for.

Receipt and rejection mails are queued on the session and only sent after it
commits (a rolled-back request mails nobody), off the request thread. The
daily job (dues_jobs.py) sends notices and reminders itself. Each mail also
lands as an in-app (and push) notification."""

from __future__ import annotations

import html as html_lib
import logging
import threading
from datetime import date

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mail import Attachment, send_email
from app.domains.notifications.models import NotificationType
from app.domains.notifications.service import notify

log = logging.getLogger(__name__)
_PENDING = "pending_finance_mail"
esc = html_lib.escape


def money(v: float) -> str:
    return f"EGP {v:,.0f}" if float(v).is_integer() else f"EGP {v:,.2f}"


def link(path: str = "/my-dues") -> str:
    return f"{settings.frontend_url.rstrip('/')}{path}"


def send(to: str, subject: str, text: str, html: str, attachments: list[Attachment] | None = None) -> bool:
    return send_email(
        to, subject, text, html,
        from_address=settings.mail_finance_address or None,
        from_name=settings.mail_finance_name or None,
        attachments=attachments,
    )


def _wrap(name: str, intro_html: str, rows: list[tuple[str, str]], outro_html: str,
          total: tuple[str, str] | None = None) -> str:
    table = "".join(
        f'<tr><td style="padding:6px 12px 6px 0;border-bottom:1px solid #eee">{esc(a)}</td>'
        f'<td style="padding:6px 0;border-bottom:1px solid #eee;text-align:right;white-space:nowrap">{esc(b)}</td></tr>'
        for a, b in rows
    )
    if total:
        table += (f'<tr><td style="padding:8px 12px 0 0"><strong>{esc(total[0])}</strong></td>'
                  f'<td style="padding:8px 0 0;text-align:right"><strong>{esc(total[1])}</strong></td></tr>')
    return (
        f'<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1a1a1a;max-width:520px">'
        f"<p>Hi {esc(name)},</p>{intro_html}"
        f'<table style="border-collapse:collapse;width:100%;margin:12px 0">{table}</table>'
        f"{outro_html}"
        f'<p style="color:#777;font-size:12px">MindTech Robotics finance · reply to this mail with any question.</p>'
        f"</div>"
    )


def _text(name: str, intro: str, rows: list[tuple[str, str]], outro: str,
          total: tuple[str, str] | None = None) -> str:
    body = "".join(f"  {a}: {b}\n" for a, b in rows)
    if total:
        body += f"  {total[0]}: {total[1]}\n"
    return f"Hi {name},\n\n{intro}\n\n{body}\n{outro}\n"


def _first(u) -> str:
    return (u.full_name or "").split(" ")[0] or "there"


# --- the three dues mails -----------------------------------------------------------
def notice(member, season, st: dict, today: date) -> tuple[str, str, str]:
    """Collection day: what to pay this month, per event, plus anything late."""
    rows, due = [], 0.0
    for ln in st["lines"]:
        amt = max(ln["due_this_month"], ln["owed_now"])
        if amt > 0:
            label = f"{ln['event']} — {today:%B}" + (" + earlier months" if ln["owed_now"] > ln["due_this_month"] else "")
            rows.append((label, money(amt)))
            due += amt
    subject = f"MTR dues for {today:%B %Y}: {money(due)}"
    intro = f"Your MindTech Robotics dues for {today:%B} are due today. Please pay {money(due)}:"
    outro = (f"Season total still to pay after this: {money(max(st['totals']['remaining'] - due, 0))}. "
             f"You can pay cash to a finance member or by InstaPay/online and report it here: {link()}")
    html = _wrap(_first(member), f"<p>{esc(intro)}</p>", rows,
                 f'<p>{esc(outro.split(" You can")[0])}</p>'
                 f'<p>Pay cash to a finance member, or pay online and <a href="{esc(link())}">report it in the portal</a> '
                 f"with a screenshot. We'll mail you a receipt once it's confirmed.</p>",
                 ("Total due now", money(due)))
    return subject, _text(_first(member), intro, rows, outro, ("Total due now", money(due))), html


def overdue(member, season, st: dict, today: date) -> tuple[str, str, str]:
    days = st["totals"]["days_late"]
    rows = [(f"{ln['event']} — {ln['days_late']} days late", money(ln["owed_now"]))
            for ln in st["lines"] if ln["overdue"] > 0]
    rows += [(f"{ln['event']} — due now", money(ln["owed_now"]))
             for ln in st["lines"] if ln["overdue"] <= 0 and ln["owed_now"] > 0]
    owed = st["totals"]["owed_now"]
    subject = f"Reminder: your MTR dues are {days} days late ({money(owed)})"
    intro = f"Your dues payment is {days} days late. You owe {money(owed)} right now:"
    outro = f"If you already paid, report it with a screenshot so we can confirm it: {link()}"
    html = _wrap(_first(member), f"<p>{esc(intro)}</p>", rows,
                 f'<p>If you already paid, <a href="{esc(link())}">report it in the portal</a> with a screenshot '
                 f"so we can confirm it. If something's wrong, just reply to this mail.</p>",
                 ("Owed now", money(owed)))
    return subject, _text(_first(member), intro, rows, outro, ("Owed now", money(owed))), html


def receipt(member, data: dict) -> tuple[str, str, str]:
    from app.domains.finance.receipts import months_label

    paid_on = date.fromisoformat(data["paid_on"])
    rows = [(f"{ln['event']} — {months_label(ln['months'])}", money(ln["amount"])) for ln in data["lines"]]
    subject = f"Receipt {data['number']}: we received {money(data['total'])}"
    method = f" by {data['method']}" if data["method"] else ""
    intro = f"We received your payment of {money(data['total'])}{method} on {paid_on:%d %B %Y}. Thank you!"
    left = data["remaining_total"]
    outro = (f"Still to pay this season: {money(left)}." if left > 0 else "You're fully paid up for the season.")
    outro_full = outro + f" Your receipt {data['number']} is attached and always in the portal: {link()}"
    html = _wrap(_first(member), f"<p>{esc(intro)}</p>", rows,
                 f"<p>{esc(outro)}</p><p>Your receipt <strong>{esc(data['number'])}</strong> is attached, "
                 f'and always available on <a href="{esc(link())}">My Dues</a>.</p>',
                 ("Total", money(data["total"])))
    return subject, _text(_first(member), intro, rows, outro_full, ("Total", money(data["total"]))), html


def rejected(member, r) -> tuple[str, str, str]:
    reason = r.reject_reason or "we couldn't find it in our accounts"
    subject = f"We couldn't confirm your {money(r.total)} payment"
    intro = (f"You reported paying {money(r.total)} on {r.paid_on:%d %B %Y}, but finance couldn't confirm it: "
             f"{reason}.")
    outro = f"Please check and report it again, or reply to this mail: {link()}"
    html = _wrap(_first(member), f"<p>{esc(intro)}</p>", [], f'<p>Please check and <a href="{esc(link())}">'
                 f"report it again</a>, or reply to this mail.</p>")
    return subject, _text(_first(member), intro, [], outro), html


# --- queued (after-commit) mail -------------------------------------------------------
def _queue(db: Session, to: str, subject: str, text: str, html: str,
           attachments: list[Attachment] | None = None) -> None:
    db.info.setdefault(_PENDING, []).append((to, subject, text, html, attachments))


def queue_receipt(db: Session, r) -> None:
    from app.domains.finance import receipts

    member = r.member
    if member is None:
        return
    data = receipts.full(db, r)
    notify(db, member.id, NotificationType.DUES_RECEIPT,
           f"Payment of {money(r.total)} received — receipt {r.number}.")
    if not member.email or not member.is_active:
        return
    subject, text, html = receipt(member, data)
    try:
        pdf = receipts.pdf(db, r)
        att = [(f"{r.number}.pdf", pdf, "application/pdf")]
    except Exception:  # a broken PDF must not lose the mail
        log.exception("receipt pdf failed for %s", r.id)
        att = None
    _queue(db, member.email, subject, text, html, att)


def queue_rejected(db: Session, r) -> None:
    member = r.member
    if member is None:
        return
    notify(db, member.id, NotificationType.DUES_REJECTED,
           f"Your {money(r.total)} payment report couldn't be confirmed"
           + (f": {r.reject_reason}" if r.reject_reason else "."))
    if member.email and member.is_active:
        _queue(db, member.email, *rejected(member, r))


def notify_reported(db: Session, r) -> None:
    """Tell the people who can confirm payments that one is waiting."""
    from app.domains.access import service as access

    who = r.member.full_name if r.member else "A member"
    for uid in access.users_with_privilege(db, "finance.handle_cash"):
        if uid != r.member_id:
            notify(db, uid, NotificationType.DUES_REPORTED,
                   f"{who} reported paying {money(r.total)} — confirm it on the Finance page.")


def _deliver(batch) -> None:
    for to, subject, text, html, att in batch:
        send(to, subject, text, html, att)


@event.listens_for(Session, "after_commit")
def _send_pending(session: Session) -> None:
    batch = session.info.pop(_PENDING, None)
    if batch:
        try:
            threading.Thread(target=_deliver, args=(batch,), daemon=True, name="dues-mail").start()
        except Exception:
            log.exception("could not start dues mail delivery")


@event.listens_for(Session, "after_rollback")
def _drop_pending(session: Session) -> None:
    session.info.pop(_PENDING, None)
