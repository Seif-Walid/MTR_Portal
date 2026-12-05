"""The team's books: what the season plans to spend (budget), what it actually
spent, the member dues it expects and collects, the funding it secured, what it
owes, and where its cash physically sits.

Everything a value is *derived* from (needed quantity, FMV, net cost, dues
maturity and fee, cash balances) is computed in `service.py` from the stored
facts — never stored — so the books can't drift out of step with themselves.

The pick-lists (payment methods, categories, sub-categories, subsystems, funding
types, party types) are data: one `FinanceOption` table the treasurer edits in
the portal. Only states the math depends on (a funding line being Secured, a
payable being Paid, a dues enrolment being Withdrawn, a price's currency) are
fixed in code."""

from datetime import date, datetime, timezone
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

# Money and quantities: exact NUMERIC in the database, floats in Python.
Money = Numeric(14, 2, asdecimal=False)
Qty = Numeric(12, 3, asdecimal=False)


class OptionList(StrEnum):
    PAYMENT_METHOD = "payment_method"
    CATEGORY = "category"
    SUBCATEGORY = "subcategory"
    SUBSYSTEM = "subsystem"
    FUNDING_TYPE = "funding_type"
    PARTY_TYPE = "party_type"


class SeasonStatus(StrEnum):
    PLANNING = "planning"
    ACTIVE = "active"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class Currency(StrEnum):
    EGP = "EGP"
    USD = "USD"


class FundingStatus(StrEnum):
    EXPECTED = "expected"
    SECURED = "secured"


class PayableStatus(StrEnum):
    OWED = "owed"
    PAID = "paid"


class EnrollmentStatus(StrEnum):
    ACTIVE = "active"
    WITHDRAWN = "withdrawn"


class ProofMixin:
    """A photo/PDF of the receipt, or the logger's word that there was none.
    New money entries must carry one or the other (see proofs.py); rows from
    before this rule have neither and read as "no receipt recorded"."""

    proof: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    proof_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    proof_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    no_receipt: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class FinanceOption(Base):
    """One value of one admin-editable pick-list (see OptionList)."""

    __tablename__ = "finance_options"
    __table_args__ = (UniqueConstraint("list_key", "value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    list_key: Mapped[str] = mapped_column(String(30), index=True)
    value: Mapped[str] = mapped_column(String(100))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class FinanceSeason(Base):
    """A season of the books, e.g. "Season 2026/2027 (S4)", plus team-wide
    buckets like "General (team)". Carries the season's USD→EGP rate (budget
    prices entered in USD convert at it) and its start date (dues maturity is
    counted up to it)."""

    __tablename__ = "finance_seasons"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    status: Mapped[str] = mapped_column(String(20), default=SeasonStatus.ACTIVE)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    usd_rate: Mapped[float] = mapped_column(Money, default=50)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # Dues collection: each monthly installment falls due on `collect_day`;
    # it is late `grace_days` after that, and a late member is reminded every
    # `remind_every_days`. Nobody is mailed until `dues_mail_enabled` is on.
    collect_day: Mapped[int] = mapped_column(Integer, default=1)
    grace_days: Mapped[int] = mapped_column(Integer, default=7)
    remind_every_days: Mapped[int] = mapped_column(Integer, default=7)
    dues_mail_enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class FinanceParty(Base):
    """An outside contact money moves to or from: suppliers, sponsors,
    organizers. Cash holders are portal accounts (see `holder_id` on the money
    rows); parties that used to stand for a holder keep `user_id` so old rows
    still resolve, and are shown as "legacy holder" when they have none."""

    __tablename__ = "finance_parties"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    type_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_options.id", ondelete="SET NULL"), nullable=True
    )
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    payment_handle: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    type = relationship(FinanceOption, lazy="joined")


class BudgetLine(Base):
    """One planned purchase. FMV is the full worth of what the season needs;
    the needed cost is only what still has to be bought after what's in stock."""

    __tablename__ = "budget_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id"), index=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), index=True, nullable=True
    )
    subsystem_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    item: Mapped[str] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(String(3), default=Currency.EGP)
    unit_price: Mapped[float] = mapped_column(Money, default=0)
    required_qty: Mapped[float] = mapped_column(Qty, default=0)
    spare_qty: Mapped[float] = mapped_column(Qty, default=0)
    in_stock_qty: Mapped[float] = mapped_column(Qty, default=0)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    link_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    season = relationship(FinanceSeason, lazy="joined")

    @property
    def unit_price_egp(self) -> float:
        rate = self.season.usd_rate if self.season is not None else 1
        return (self.unit_price or 0) * (rate if self.currency == Currency.USD else 1)

    @property
    def total_qty(self) -> float:
        return (self.required_qty or 0) + (self.spare_qty or 0)

    @property
    def needed_qty(self) -> float:
        return max(self.total_qty - (self.in_stock_qty or 0), 0)

    @property
    def fmv(self) -> float:
        return self.total_qty * self.unit_price_egp

    @property
    def needed_cost(self) -> float:
        return self.needed_qty * self.unit_price_egp


class Spending(ProofMixin, Base):
    """Money actually spent. Net = count × unit cost (EGP)."""

    __tablename__ = "spendings"

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id"), index=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), index=True, nullable=True
    )
    event_team_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_teams.id", ondelete="SET NULL"), index=True, nullable=True
    )
    spent_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    item: Mapped[str] = mapped_column(String(255))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    subcategory_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    count: Mapped[float] = mapped_column(Qty, default=1)
    unit_cost: Mapped[float] = mapped_column(Money, default=0)
    method_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    # legacy: the party that paid, from the spreadsheet era — read-only now
    paid_by_id: Mapped[int | None] = mapped_column(ForeignKey("finance_parties.id"), nullable=True)
    # the account that paid it — always whoever logged it
    holder_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # optional supplier paid
    payee_party_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_parties.id", ondelete="SET NULL"), index=True, nullable=True
    )
    receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def net(self) -> float:
        return (self.count or 0) * (self.unit_cost or 0)


class DuesTier(Base):
    """A fee preset for one season: e.g. Active (600/mo × 7), Member (200/mo ×
    7), Mini-robots (one-time fee). Events copy a preset into their own fee;
    a dues exception can put one person on a preset instead."""

    __tablename__ = "dues_tiers"
    __table_args__ = (UniqueConstraint("season_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    monthly_fee: Mapped[float] = mapped_column(Money, default=0)
    months: Mapped[int] = mapped_column(Integer, default=0)
    one_time_fee: Mapped[float] = mapped_column(Money, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class DuesDiscount(Base):
    """Loyalty discount by maturity: members with at least `min_years` with the
    team get `discount` (a fraction, 0.5 = 50% off) on their monthly fee."""

    __tablename__ = "dues_discounts"
    __table_args__ = (UniqueConstraint("season_id", "min_years"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id", ondelete="CASCADE"), index=True)
    min_years: Mapped[int] = mapped_column(Integer, default=0)
    discount: Mapped[float] = mapped_column(Numeric(5, 4, asdecimal=False), default=0)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)


class DuesEnrollment(Base):
    """An *exception* to the derived dues roster. Who owes dues comes from the
    season's event teams (each event carries its `dues_tier_id`); a row here
    adds someone who isn't on a team, overrides their tier (`tier_id`, NULL =
    keep the derived one) or maturity, or marks them withdrawn (owes nothing
    more)."""

    __tablename__ = "dues_enrollments"
    __table_args__ = (UniqueConstraint("season_id", "member_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id", ondelete="CASCADE"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tier_id: Mapped[int | None] = mapped_column(ForeignKey("dues_tiers.id"), nullable=True)
    event_team_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_teams.id", ondelete="SET NULL"), index=True, nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default=EnrollmentStatus.ACTIVE)
    maturity_override: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    member = relationship("User", foreign_keys=[member_id], lazy="joined")
    tier = relationship(DuesTier, lazy="joined")


class ReceiptStatus(StrEnum):
    PENDING = "pending"  # a member says they paid; finance hasn't confirmed it
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class DuesReceipt(Base):
    """One payment a member made, as the member sees it: a numbered receipt
    covering one or more events (its `DuesPayment` lines). A finance holder
    logging money creates it confirmed; a member reporting an online payment
    creates it `pending` with the requested split in `requested_lines` and a
    proof screenshot — its payment lines only exist once it is confirmed, so a
    pending report never counts as paid or as cash on hand."""

    __tablename__ = "dues_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str | None] = mapped_column(String(30), unique=True, nullable=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    paid_on: Mapped[date] = mapped_column(Date)
    total: Mapped[float] = mapped_column(Money, default=0)
    method_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_options.id", ondelete="SET NULL"), nullable=True
    )
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=ReceiptStatus.CONFIRMED, index=True)
    # JSON [{"event_id": int|null, "amount": float}] — what a pending report asks for
    requested_lines: Mapped[str | None] = mapped_column(Text, nullable=True)
    proof: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    proof_mime: Mapped[str | None] = mapped_column(String(100), nullable=True)
    proof_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # the holder who logged it said there was no receipt to photograph
    no_receipt: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    submitted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    member = relationship("User", foreign_keys=[member_id], lazy="joined")


class BillStatus(StrEnum):
    OPEN = "open"  # owed (may be partly paid)
    SETTLED = "settled"  # paid in full — happens exactly once per bill
    VOID = "void"  # no longer owed (left the team, fee removed); revived if it comes back


class SettledHow(StrEnum):
    RECORDED = "recorded"  # a holder said it is paid (cash in hand, transfer seen)
    APPROVED = "approved"  # a holder approved the member's proof
    PAID_EARLIER = "paid_earlier"  # covered by amount-only payments (spreadsheet era, partials)


class DuesBill(Base):
    """One bill, stored: what one member owes for one event in one month (the
    installment the billing engine schedules), written out as text so it reads
    on its own.

    Settling is a one-way gate: `bills.settle` flips `status` from open to
    settled with a conditional UPDATE, so of two holders (or a holder and a
    member's approved proof) acting at once only one wins; the loser gets a
    409. The settlement's payment line carries `bill_id`, and `dues_payments`
    has a unique index on it — the database itself refuses a second one."""

    __tablename__ = "dues_bills"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "s{season}-m{member}-e{event or 0}-{YYYY-MM}" — one row per installment
    bill_key: Mapped[str] = mapped_column(String(80), unique=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id", ondelete="CASCADE"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), index=True, nullable=True
    )
    month: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    due_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[float] = mapped_column(Money, default=0)
    text: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default=BillStatus.OPEN, index=True)
    settled_how: Mapped[str | None] = mapped_column(String(20), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    settled_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    receipt_id: Mapped[int | None] = mapped_column(
        ForeignKey("dues_receipts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class DuesMailLog(Base):
    """Every dues mail sent: the daily job checks it so a member gets each
    collection notice once per month and an overdue reminder at most every
    `remind_every_days`, however often the job runs."""

    __tablename__ = "dues_mail_log"
    __table_args__ = (UniqueConstraint("season_id", "member_id", "kind", "period_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id", ondelete="CASCADE"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # notice | overdue | receipt | rejected
    period_key: Mapped[str] = mapped_column(String(40))
    sent_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[float] = mapped_column(Money, default=0)
    delivered: Mapped[bool] = mapped_column(Boolean, default=False)


class DuesPayment(Base):
    """One dues payment (positive) or refund (negative) toward one event's dues
    (`event_id`; NULL on spreadsheet-era rows, which are spread over the
    member's events oldest installment first). Payments made together share a
    `receipt_id`."""

    __tablename__ = "dues_payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    paid_on: Mapped[date] = mapped_column(Date)
    amount: Mapped[float] = mapped_column(Money)
    method_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    # legacy: the party that received it, from the spreadsheet era
    received_by_id: Mapped[int | None] = mapped_column(ForeignKey("finance_parties.id"), nullable=True)
    # the account that took the money — always whoever logged it
    holder_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), index=True, nullable=True
    )
    receipt_id: Mapped[int | None] = mapped_column(
        ForeignKey("dues_receipts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # the bill this line settles — unique: a bill is settled by one payment, ever
    bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("dues_bills.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    member = relationship("User", foreign_keys=[member_id], lazy="joined")
    holder = relationship("User", foreign_keys=[holder_id], lazy="joined")


class FundingLine(ProofMixin, Base):
    """Money coming in besides dues: grants, sponsors, in-kind, carry-overs.
    A line is a plan until it is *received* (`received_on` + `holder_id`): then
    the money sits with that holder and counts in the cash balances. A line
    for one event (`event_id`) counts toward that event; none = team-wide."""

    __tablename__ = "funding_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("finance_seasons.id"), index=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), index=True, nullable=True
    )
    source: Mapped[str] = mapped_column(String(255))
    type_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    amount: Mapped[float] = mapped_column(Money, default=0)
    status: Mapped[str] = mapped_column(String(20), default=FundingStatus.EXPECTED)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    party_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_parties.id", ondelete="SET NULL"), index=True, nullable=True
    )
    received_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    method_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_options.id", ondelete="SET NULL"), index=True, nullable=True
    )
    holder_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )


class Payable(Base):
    """Money the team owes a supplier or organizer."""

    __tablename__ = "payables"

    id: Mapped[int] = mapped_column(primary_key=True)
    owed_to_id: Mapped[int | None] = mapped_column(ForeignKey("finance_parties.id"), nullable=True)
    description: Mapped[str] = mapped_column(String(255))
    season_id: Mapped[int | None] = mapped_column(ForeignKey("finance_seasons.id"), nullable=True)
    amount: Mapped[float] = mapped_column(Money, default=0)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=PayableStatus.OWED)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class CashTransfer(ProofMixin, Base):
    """Money handed from one holder to another (`from_user_id` → `to_user_id`).
    A transfer with no sender is an opening balance. The `*_party_id` columns
    are the spreadsheet era's holders, kept read-only for old rows."""

    __tablename__ = "cash_transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    transferred_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    from_party_id: Mapped[int | None] = mapped_column(ForeignKey("finance_parties.id"), nullable=True)
    from_method_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    amount: Mapped[float] = mapped_column(Money, default=0)
    fees: Mapped[float] = mapped_column(Money, default=0)
    to_party_id: Mapped[int | None] = mapped_column(ForeignKey("finance_parties.id"), nullable=True)
    to_method_id: Mapped[int | None] = mapped_column(ForeignKey("finance_options.id"), nullable=True)
    from_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    to_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
