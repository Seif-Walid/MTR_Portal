from datetime import date, datetime, timezone
from enum import StrEnum

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class EventStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class EventKind(Base):
    """A kind of event — Event, Training, R&D, or any the admin adds.
    Every kind shares the exact same structure (a top entity -> categories ->
    teams -> members, all stored in the events tables); a kind only
    changes the *labels* shown for each level and namespaces automatic roles.
    So a "Training" is a Event row whose kind labels its top level
    "Training Season", its teams "Group", etc. Fully data-driven — no event
    kind is hardcoded in Python (Event/Training/R&D just ship as the
    starting rows)."""

    __tablename__ = "event_kinds"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)  # stable id for routing
    name: Mapped[str] = mapped_column(String(100))  # the tab / kind name, e.g. "Training"
    # what one level is called for this kind — the "different names" per kind
    event_label: Mapped[str] = mapped_column(String(100), default="Event")  # e.g. "Training Season"
    category_label: Mapped[str] = mapped_column(String(100), default="Category")
    team_label: Mapped[str] = mapped_column(String(100), default="Team")  # e.g. "Group"
    member_label: Mapped[str] = mapped_column(String(100), default="Member")
    sort_order: Mapped[int] = mapped_column(Integer, unique=True)


class Event(Base):
    """An event: name, dates, a kind (see EventKind), and a tree of categories
    -> teams -> members. Historically called "Event" — it is now the
    generic event entity, its display identity (Event vs Training vs
    R&D vs …) coming from `kind`. Who manages it is entirely a matter of who
    occupies the role-template positions the admin configured for its kind
    (see app/domains/positions/role_engine.py)."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    # The official long-form title, e.g. "MATE ROV Competition" for the event
    # named "MATE ROV 2026". `name` stays the short internal handle everyone
    # types; this is what the public Hall of Fame heads each record with when
    # present. NULL means the short name is the only name.
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kind_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_kinds.id", ondelete="SET NULL"), nullable=True, index=True
    )
    description: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=EventStatus.ACTIVE, index=True)
    # Competition-wide placements/awards shown in the public Hall of Fame, e.g.
    # ["🥇 1st Place — Sumo 1", "🏆 Best Documentation Award"]. A JSON list so
    # one event can carry several placements across its sub-challenges. NULL/[]
    # for events that have no overall award (or per-team awards instead, see
    # EventTeam.award). Public API surfaces this verbatim.
    awards: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # Recruiting from the public website: while open, the site's join form
    # offers "Join <this event>" and applications are filed against it.
    # `public_summary` is the short pitch the site prints with it — kept apart
    # from `description`, which is internal.
    applications_open: Mapped[bool] = mapped_column(Boolean, default=False)
    public_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    # --- the event record (the member database's Events sheet) ---------------
    # A short stable code the roster and the finance books key events by,
    # e.g. "ROV26", "GT-S3". Unique when set.
    code: Mapped[str | None] = mapped_column(String(30), unique=True, index=True, nullable=True)
    level: Mapped[str | None] = mapped_column(String(100), nullable=True)  # National / International …
    organizer: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tracks: Mapped[str | None] = mapped_column(Text, nullable=True)  # categories / tracks entered
    result: Mapped[str | None] = mapped_column(Text, nullable=True)  # placement summary
    registered_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    participants_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    teams_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mentors: Mapped[str | None] = mapped_column(Text, nullable=True)
    captains: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact: Mapped[str | None] = mapped_column(String(255), nullable=True)  # MTR contact
    # Recorded totals for events whose books predate the portal's finance
    # module. Events with budget lines / spendings in the finance books show
    # those live figures instead (see finance.service.event_money).
    budget_total: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False), nullable=True)
    actual_spend: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    funding_source: Mapped[str | None] = mapped_column(String(255), nullable=True)
    registration_form: Mapped[str | None] = mapped_column(Text, nullable=True)
    roster_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    prep_date: Mapped[str | None] = mapped_column(String(100), nullable=True)
    competition_days: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The season fee preset (dues tier) this event's fee was copied from.
    dues_tier_id: Mapped[int | None] = mapped_column(
        ForeignKey("dues_tiers.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # First month this event's dues installments fall due; NULL = the season's
    # start month.
    dues_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The finance season the event's money counts in (budget, dues, funding).
    # Picked from the start date when left empty (finance/seasons.py); a
    # finance admin can move it.
    season_id: Mapped[int | None] = mapped_column(
        ForeignKey("finance_seasons.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # What each person on the event's teams owes: `dues_monthly_fee` for
    # `dues_months` months, plus a one-time fee with the first month. All zero:
    # the event collects nothing. `dues_tier_id` above is the season preset the
    # fee was last copied from (a label only; these columns are the fee).
    dues_monthly_fee: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False), default=0)
    dues_months: Mapped[int] = mapped_column(Integer, default=0)
    dues_one_time_fee: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False), default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    kind: Mapped["EventKind | None"] = relationship(lazy="joined")
    categories: Mapped[list["EventCategory"]] = relationship(
        back_populates="event", cascade="all, delete-orphan", lazy="selectin"
    )


class EventCategory(Base):
    """A division within a event (e.g. Senior, Junior). Categories hold teams."""

    __tablename__ = "event_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))

    event: Mapped[Event] = relationship(back_populates="categories")
    teams: Mapped[list["EventTeam"]] = relationship(
        back_populates="category", cascade="all, delete-orphan", lazy="selectin"
    )


class EventTeam(Base):
    """A team within a category. Who leads/coaches it is, like a event's
    PM, entirely a matter of role-position occupancy — no dedicated fields
    here for that."""

    __tablename__ = "event_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("event_categories.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    # Optional sub-team nesting: the team (same category) this one sits inside.
    # NULL = a top-level team. People roll *up* (a sub-team's people are on its
    # parent team too) and management flows *down* (whoever manages a team
    # manages its sub-teams) — see events/service.py.
    parent_team_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Per-team placement shown in the public Hall of Fame, e.g. "🥇 1st Place".
    # NULL when the event records its results at the event level instead
    # (Event.awards). Only one of the two levels is typically populated.
    award: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Soft delete: a team is historical context (who competed, allocation
    # linkage, task history) — removing the row would lose that. A genuine
    # hard delete is a separate admin-only escape hatch.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    category: Mapped[EventCategory] = relationship(back_populates="teams")
    parent: Mapped["EventTeam | None"] = relationship(remote_side="EventTeam.id", lazy="select")
    members: Mapped[list["EventTeamMember"]] = relationship(
        back_populates="team", cascade="all, delete-orphan", lazy="selectin"
    )

    def ancestors(self) -> list["EventTeam"]:
        """Parent first, then its parent, … up to the top-level team."""
        out: list[EventTeam] = []
        seen = {self.id}
        node = self.parent
        while node is not None and node.id not in seen:
            out.append(node)
            seen.add(node.id)
            node = node.parent
        return out

    @property
    def path_name(self) -> str:
        """The team's name qualified by its parents, e.g. "Line1 › Software" —
        how a sub-team reads anywhere it's shown out of its tree."""
        return " › ".join([t.name for t in reversed(self.ancestors())] + [self.name])


def tree_order(teams: list[EventTeam]) -> list[EventTeam]:
    """Teams depth-first: each parent immediately followed by its sub-teams
    (siblings by creation). Parents always precede their sub-teams, which is
    also the order their role seats must be created in."""
    return sorted(teams, key=lambda t: [a.id for a in reversed(t.ancestors())] + [t.id])


class EventTeamMember(Base):
    __tablename__ = "event_team_members"
    __table_args__ = (UniqueConstraint("team_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(
        ForeignKey("event_teams.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # The member's role *in this competition*, shown verbatim in the public Hall
    # of Fame — free-form and specific to the event ("Electrical", "CEO", "Pilot
    # · CTO", "GUI"). Distinct from User.department (the fixed org discipline):
    # a person's competition credit is not their department. NULL means no role
    # is shown for them on that team, matching how the roster records it.
    role: Mapped[str | None] = mapped_column(String(100), nullable=True)

    team: Mapped[EventTeam] = relationship(back_populates="members")
    user = relationship("User", foreign_keys=[user_id], lazy="joined")


class EventParticipation(Base):
    """One member's part in one event — the member database's Participations
    sheet: who registered for / took part in what, in which role and team,
    under which mentor, and how they were rated. This is the full participation
    record (trainings and recruitment included); the curated team rosters above
    (EventTeamMember) remain what the public Hall of Fame shows."""

    __tablename__ = "event_participations"
    __table_args__ = (UniqueConstraint("event_id", "member_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)  # role / field
    team: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mentor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rating: Mapped[str | None] = mapped_column(String(50), nullable=True)  # free-form score
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    event: Mapped[Event] = relationship(lazy="joined")
    member = relationship("User", foreign_keys=[member_id], lazy="joined")


class EventSeatRecord(Base):
    """Who held which automatic-role seat in an event, frozen when the event
    was archived.

    Role seats (a "{event} PM", a "{team} coach", a "{team} member" roster …)
    are live org-chart positions, and archiving takes them off the chart — the
    org chart only shows active work. Without this record their occupants would
    go with them, and the archive would forget who coached, led and managed the
    event. So archiving copies every seat's occupants here first; reactivating
    puts them back into the rebuilt seats (see events/lifecycle.py).

    Managers can also add and remove rows by hand from the Archive — the only
    way to restore staff an event lost before this record existed.

    Seats on a team's *memberships* are not copied: their occupant is the
    member, whose EventTeamMember row already survives archiving."""

    __tablename__ = "event_seat_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    # The team the seat belonged to; NULL for an event-wide seat (e.g. a PM).
    team_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_teams.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Which seat this was — the (template, entity) pair that identifies a role
    # position — so reactivating can seat the person back into the same one.
    # NULL for rows added by hand, and once the template itself is gone.
    role_template_id: Mapped[int | None] = mapped_column(
        ForeignKey("role_templates.id", ondelete="SET NULL"), nullable=True
    )
    entity_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The role with the event/team names taken out ("coach", "PM"), so the
    # record still reads right after a rename.
    role: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The person's name as it was — survives their account being removed, and
    # lets a manager record someone who never had an account.
    user_name: Mapped[str] = mapped_column(String(255))
    # The template's chain position when it was copied: PM before coach before
    # lead, the same order the org chart nests them in.
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
