export interface UserBrief {
  id: number;
  email: string | null; // null for members the roster has no email for yet
  full_name: string;
  department: string | null;
  mtr_id?: string | null;
}

export interface MemberProfile {
  mtr_id: string | null;
  guardian_kinship?: string | null;
  joined_at?: string | null;
  data_confidence?: string | null;
  national_id: string | null;
  birthday: string | null; // ISO date
  university: string | null;
  college: string | null;
  major: string | null;
  graduating_year: number | null;
  phone: string | null;
  guardian_phone: string | null; // comma-separated; one or more numbers
  uni_id: string | null;
  location: string | null;
}

export interface LevelBrief {
  id: number;
  rank: number;
  name: string;
}

export interface Privilege {
  key: string;
  label: string;
}

export interface AccessLevel extends LevelBrief {
  privileges: string[];
  is_top: boolean;
}

export interface Me extends UserBrief {
  manager_id: number | null;
  level: LevelBrief | null; // strongest held level — a label; privileges add up
  levels: string[]; // every level held (seats + override)
  privileges: string[];
  has_team: boolean;
  google_linked: boolean;
  created_at: string;
  seats: string[];
  profile: MemberProfile;
}

export interface AdminUser extends UserBrief {
  manager_id: number | null;
  is_active: boolean;
  google_linked: boolean;
  created_at: string;
  access_level_id: number | null; // the personal override
  effective_level: string | null; // computed from seats + override
  levels: string[]; // every level held — their privileges add up
  effective_rank: number | null;
  seats: string[]; // org positions occupied — the org's reflection
  claimed: boolean; // has a password or a linked Google identity; false = waiting for its owner
  profile: MemberProfile; // the person's roster fields
}

export type TaskStatus =
  | 'todo'
  | 'in_progress'
  | 'submitted'
  | 'approved'
  | 'revision_requested';

export type Priority = 'low' | 'medium' | 'high' | 'urgent';

export interface Attachment {
  id: number;
  kind: 'file' | 'drive' | 'link';
  filename: string; // a link's label
  url: string | null; // links only
  content_type: string;
  size: number;
  uploaded_by_id: number;
  created_at: string;
}

export interface TaskComment {
  id: number;
  author: UserBrief;
  body: string;
  created_at: string;
}

export interface TaskHistoryEntry {
  actor: string;
  action: string;
  detail: string; // JSON string
  created_at: string;
}

export interface Task {
  id: number;
  title: string;
  description: string;
  assigner: UserBrief;
  assignee: UserBrief;
  due_date: string | null;
  priority: Priority;
  category: string | null;
  status: TaskStatus;
  origin_request_id: number | null;
  is_blocked: boolean;
  blocked_reason: string;
  batch_id: string | null;
  event_team_id: number | null;
  event_team_name: string | null;
  team_visible: boolean;
  course_material_id: number | null; // hands out a course task sheet
  course_id: number | null;
  board_rank: number | null; // place in its board column; null = not arranged yet
  allowed_moves: TaskStatus[]; // statuses the viewer may move it to right now (server-decided)
  created_at: string;
  updated_at: string;
  attachments: Attachment[];
  comments: TaskComment[];
}

/** A team every selected assignee is on — the candidate context for a task. */
export interface TeamOption {
  team_id: number;
  name: string;
  event_name: string;
  category_name: string;
  shared_with_me: boolean;
}

/** One event the person's tasks fall under — a tab on the Tasks page. */
export interface TaskScopeTeam {
  team_id: number;
  name: string;
  path_name: string;
  parent_team_id: number | null;
  category_name: string;
  depth: number;
  task_count: number;
}

export interface TaskScope {
  event_id: number;
  name: string;
  kind_name: string | null;
  task_count: number;
  teams: TaskScopeTeam[];
}

export type RequestStatus = 'pending' | 'accepted' | 'declined';

export interface WorkRequest {
  id: number;
  requester: UserBrief;
  recipient: UserBrief;
  title: string;
  description: string;
  priority: Priority;
  due_date: string | null;
  item: ItemBrief | null;
  quantity: number | null;
  status: RequestStatus;
  decline_reason: string | null;
  created_task_id: number | null;
  created_task_status: TaskStatus | null;
  created_at: string;
  resolved_at: string | null;
}

export interface TeamMember {
  user: UserBrief;
  manager_id: number | null;
  is_direct_report: boolean;
  task_counts: Partial<Record<TaskStatus, number>>;
  total_tasks: number;
}

export interface TeamBlock {
  kind: 'org' | 'event';
  team_id: number | null; // event-team id; null for the org block
  name: string;
  event_name: string | null;
  event_id: number | null;
  members: TeamMember[];
  position_id: number | null; // org unit this block schedules (org kind only)
  can_schedule: boolean; // viewer may create/edit this team's time blocks
  event_start: string | null; // event span (event kind only) — blocks stay inside it
  event_end: string | null;
}

export interface TimeBlock {
  id: number;
  team_type: 'event' | 'org';
  event_team_id: number | null;
  position_id: number | null;
  title: string;
  start_date: string; // ISO date
  end_date: string; // ISO date
  weekday_mask: number; // 0 = whole span; else bit i (Mon=0..Sun=6)
  start_time: string | null; // "HH:MM:SS"; both null = all-day
  end_time: string | null;
}

export interface ArchivedEvent {
  id: number;
  name: string;
  full_name?: string | null; // official long-form title, e.g. "MATE ROV Competition"
  kind_id?: number | null;
  kind_slug?: string | null;
  kind_name: string | null;
  kind_label: string | null;
  team_label?: string | null; // what this kind calls a team ("Group" for Training)
  member_label?: string | null;
  start_date: string | null;
  end_date: string | null;
  awards?: string[] | null; // event-wide placements shown in the public Hall of Fame
  can_manage?: boolean; // may reactivate
  can_edit?: boolean; // may edit the record (archive.edit)
}

/** What the whole archived record adds up to — the headline the public site
 * prints above its Hall of Fame, counted from the same events. */
export interface ArchiveSummary {
  competitions: number;
  seasons: number;
  members_fielded: number;
  gold: number;
  silver: number;
  bronze: number;
  special: number; // judged awards that name no placement
}

/** One event kind as a section of the archive, with its archived-event count. */
export interface ArchiveKind {
  id: number;
  slug: string;
  name: string;
  event_label: string;
  count: number;
}

/** Someone who held one of an archived event's role seats (PM, coach, lead …),
 * recorded when it was archived — or added by hand from the archive. */
export interface ArchivedStaff {
  id: number; // the record row id
  role: string;
  name: string;
  user_id?: number | null;
  team?: string | null; // only for a seat whose team has since been deleted
}

export interface ArchivedTask {
  outcome: 'accomplished' | 'incomplete';
  team_name: string;
  task: Task;
}

export interface ArchivedMember {
  id: number; // membership row id
  name: string;
  role?: string | null;
}

/** One team of an archived event, in the same shape the public website reads. */
export interface ArchivedGroup {
  id: number; // team row id
  label: string;
  sublabel?: string | null;
  award?: string | null;
  members: ArchivedMember[];
  staff: ArchivedStaff[]; // the team's role seats: coach, lead, …
}

export interface ArchivedEventDetail {
  event: ArchivedEvent;
  staff: ArchivedStaff[]; // event-wide seats, e.g. the PMs
  mentors?: string | null; // the event record's free-text staff fields
  captains?: string | null;
  groups: ArchivedGroup[]; // the whole roster — what the public site publishes
  teams: string[]; // the viewer's teams within this event
  tasks: ArchivedTask[];
}

export type Condition = 'new' | 'good' | 'fair' | 'poor' | 'damaged';

export type AllocationPurpose =
  | 'training'
  | 'event'
  | 'research'
  | 'borrowed'
  | 'other';

export type EventStatus = 'active' | 'archived';

export interface EventKind {
  id: number;
  slug: string;
  name: string; // the tab / kind name, e.g. "Training"
  event_label: string; // one instance, e.g. "Training Season"
  category_label: string;
  team_label: string; // e.g. "Group"
  member_label: string;
  sort_order: number;
}

export interface EventBrief {
  id: number;
  name: string;
  status: EventStatus;
}

export interface EventMember {
  id: number; // membership row id
  user: UserBrief;
  role?: string | null; // competition role shown in the public Hall of Fame
}

export interface EntityRole {
  template_id: number;
  title: string;
  position_id: number | null;
  occupants: UserBrief[];
}

export interface EventTeam {
  id: number;
  name: string;
  parent_team_id: number | null; // the team (same category) this sub-team sits in; null = top level
  award?: string | null; // per-team placement shown in the public Hall of Fame
  roles: EntityRole[];
  members: EventMember[];
  can_manage_members: boolean; // also: may add sub-teams
  can_edit: boolean; // may rename / remove / set the placement
}

export interface EventCategory {
  id: number;
  name: string;
  teams: EventTeam[];
}

export interface Event extends EventBrief {
  full_name?: string | null; // official long-form title, e.g. "MATE ROV Competition"
  description: string;
  start_date: string | null;
  end_date: string | null;
  created_at: string;
  awards?: string[] | null; // competition-wide placements shown in the public Hall of Fame
  applications_open?: boolean; // the website's join form recruits for it
  public_summary?: string | null; // the pitch the website prints with it
  kind: EventKind | null;
  roles: EntityRole[];
  category_count: number;
  team_count: number;
  member_count: number;
  allocation_count: number;
  can_manage: boolean;
  code?: string | null;
  record?: Record<string, string | number>;
  participation_count?: number;
}

export interface EventDetail extends Event {
  categories: EventCategory[];
}

export interface Allocation {
  id: number;
  quantity: number;
  purpose: AllocationPurpose;
  label: string;
  event: EventBrief | null;
  display_label: string; // event name if linked, else the free-text label
  holder: UserBrief | null;
  notes: string;
  created_at: string;
}

export interface Location {
  id: number;
  name: string;
  kind: string;
  notes: string;
}

export interface PlaceOnHand {
  location: Location | null;
  holder: UserBrief | null;
  quantity: number;
}

export interface Whereabouts {
  owned: number;
  tracked: number;
  low_stock: boolean;
  by_location: PlaceOnHand[];
  by_holder: PlaceOnHand[];
}

export interface StockMovement {
  id: number;
  quantity: number;
  from_location: Location | null;
  to_location: Location | null;
  from_holder: UserBrief | null;
  to_holder: UserBrief | null;
  reason: string;
  created_at: string;
}

export type InventoryRequestStatus = 'submitted' | 'approved' | 'rejected' | 'issued' | 'returned';

export interface ItemBrief {
  id: number;
  name: string;
  unit: string;
}

export interface InventoryRequest {
  id: number;
  item: ItemBrief;
  requester: UserBrief;
  quantity: number;
  reason: string;
  needed_by: string | null;
  return_by: string | null;
  status: InventoryRequestStatus;
  approver: UserBrief | null;
  decision_reason: string;
  issued_at: string | null;
  returned_at: string | null;
  created_at: string;
  is_overdue: boolean;
}

export interface InventoryItem {
  id: number;
  name: string;
  category: string | null;
  asset_tag: string | null;
  sku: string | null;
  quantity: number; // total owned
  low_stock_threshold: number;
  unit: string;
  location: string | null;
  condition: Condition;
  notes: string;
  aliases?: string;
  team_lead: UserBrief | null;
  in_use: number;
  free: number;
  by_purpose: Partial<Record<AllocationPurpose, number>>;
  allocations: Allocation[];
  // market value per unit; value_source says where it came from
  unit_value: number | null;
  total_value: number | null;
  value_currency: string | null;
  value_source: ValueSource | null;
  value_ref: string | null;
  value_title: string | null;
  value_url: string | null;
  value_note: string;
  value_checked_at: string | null;
  value_error: string | null;
  created_at: string;
  updated_at: string;
}

export type ValueSource = 'makers' | 'future' | 'manual';

export interface PriceCandidate {
  source: 'makers' | 'future';
  ref: string;
  title: string;
  unit_price: number;
  currency: string;
  in_stock: boolean;
  url: string;
  score: number;
}

export interface PriceCandidates {
  query: Partial<Record<'makers' | 'future', string>>;
  makers: PriceCandidate[];
  future: PriceCandidate[];
  errors: Partial<Record<'makers' | 'future', string>>;
}

export interface ValueSummary {
  currency: string;
  total: number;
  by_source: Partial<Record<ValueSource, { items: number; units: number; total: number }>>;
  priced_items: number;
  unpriced_items: number;
  unpriced_units: number;
  stale_items: number;
  other_currencies: Record<string, number>;
}

export interface ImportResult {
  created: number;
  updated: number;
  skipped: number;
  errors: string[];
}

export interface FileImportPreview {
  sheets: string[] | null; // workbook tab names (xlsx); null for CSV
  sheet: string | null;
  headers: string[];
  rows: Record<string, string>[];
  total: number;
}

export interface OrgTreeNode {
  id: number;
  full_name: string;
  email: string | null; // hidden unless you administer people
  department: string | null;
  level: string | null; // effective access level name
  manager_id: number | null;
  is_active: boolean;
  can_manage: boolean;
  children: OrgTreeNode[];
}

export interface PositionNode {
  id: number;
  title: string;
  is_technical: boolean;
  on_website?: boolean; // listed on the public website's People page
  parent_id: number | null;
  access_level_id: number | null; // power this seat confers
  occupants: UserBrief[];
  role_template_id: number | null;
  children: PositionNode[];
}

export type RoleEvent = 'event_created' | 'team_created' | 'team_member_added';

export interface RoleTemplate {
  id: number;
  title_template: string;
  event: RoleEvent;
  sort_order: number;
  access_level_id: number | null; // power the produced seats confer
  event_kind_id: number | null; // which event kind fires it; null = all kinds
  parent_template_id: number | null;
}

export interface RoleRoot {
  root_position_id: number | null;
  has_templates: boolean;
}

export interface AuditEntry {
  id: number;
  actor: string;
  domain: string;
  action: string;
  entity_type: string;
  entity_id: number | null;
  detail: string; // JSON string
  created_at: string;
  // set when the AI made the change on the actor's account
  via: string | null; // "assistant" | "mcp" | "agent:<name>"
  approved_by: string | null; // null with via = a connected agent that ran it directly
  ai_action_id: number | null;
}

export interface AuditPage {
  items: AuditEntry[];
  total: number;
  domains: string[];
}

export interface AppNotification {
  id: number;
  type: string;
  message: string;
  task_id: number | null;
  request_id: number | null;
  is_read: boolean;
  created_at: string;
}

export interface DashboardItem {
  source: 'task' | 'request' | 'inventory' | 'event';
  id: number;
  title: string;
  detail: string | null;
  due: string | null; // ISO date
  overdue: boolean;
  blocked: boolean;
  status: string | null;
  priority: string | null;
  action: string;
}

export interface DashboardSection {
  key: string; // overdue | review | waiting | today | week
  label: string;
  tone: 'danger' | 'normal';
  count: number; // full bucket size (may exceed items.length)
  items: DashboardItem[];
}

export interface DashboardStat {
  key: string;
  label: string;
  count: number;
  tone: 'danger' | 'normal';
}

export interface Dashboard {
  as_of: string; // ISO date
  greeting_name: string;
  is_reviewer: boolean;
  all_clear: boolean;
  stats: DashboardStat[];
  sections: DashboardSection[];
}

export type CalendarSource = 'task' | 'event' | 'inventory' | 'request' | 'team';

export interface CalendarItem {
  source: CalendarSource;
  id: number;
  title: string;
  start: string; // ISO date
  end: string | null; // ISO date; set only for multi-day event spans
  kind: string | null;
  detail: string | null;
  overdue: boolean;
  start_time: string | null; // "HH:MM:SS"; both null = all-day
  end_time: string | null;
}

// --- finance books ----------------------------------------------------------
export interface FinanceSeasonBrief {
  id: number;
  name: string;
  status: string;
  start_date: string | null;
  end_date: string | null;
  usd_rate: number;
  collect_day?: number;
  grace_days?: number;
  remind_every_days?: number;
  dues_mail_enabled?: boolean;
}

export interface CashMatrix {
  methods: { id: number | null; key: string; name: string }[];
  rows: {
    holder: FinanceHolder | null;
    party_id: number | null;
    user_id: number | null;
    name: string;
    cells: Record<string, number>;
    total: number;
  }[];
  totals: Record<string, number>;
  total: number;
}

export interface FinanceDashboard {
  seasons: FinanceSeasonBrief[];
  season_id: number | null;
  kpis: {
    plan_needed: number;
    plan_fmv: number;
    spent: number;
    dues_collected: number;
    funding_secured: number;
    funding_expected: number;
    cash_on_hand: number;
    projected_dues: number;
    dues_coverage: number;
    gap: number;
    owed: number;
  };
  per_season: { season_id: number; season: string; fmv: number; needed: number; spent: number; left: number; status: string }[];
  by_subsystem: { name: string; fmv: number; needed: number }[];
  by_category: { name: string; needed: number; spent: number }[];
  by_event: { name: string; needed: number; spent: number }[];
  monthly: { month: string; collected: number; spent: number }[];
  funding: {
    id: number; received_on: string | null; source: string; type: string | null;
    amount: number; status: string; season_id: number;
  }[];
  cash: CashMatrix;
}

export interface DuesRow {
  enrollment_id: number | null; // set only when an exception row exists
  member_id: number;
  name: string;
  mtr_id: string | null;
  tier: string | null;
  tier_overridden: boolean;
  source: 'team' | 'manual';
  events: string[];
  joined_at: string | null;
  maturity: number;
  maturity_overridden: boolean;
  discount: number;
  monthly_fee: number;
  status: string;
  months_due: number;
  monthly: Record<string, number>;
  paid: number;
  expected: number;
  balance: number;
  owed_now: number;
  overdue: number;
  days_late: number;
  lines: DuesLine[];
  note: string | null;
}

// --- dues billed per event ----------------------------------------------------
export type InstallmentStatus = 'paid' | 'partial' | 'upcoming' | 'due' | 'overdue' | 'cancelled';

/** A stored bill: one event's dues for one month. Settled exactly once —
 *  by a holder recording it, approving the member's proof, or older
 *  amount-only payments covering it. */
export interface DuesBill {
  id: number;
  text: string;
  event_id: number | null;
  month: string;
  due_on: string;
  amount: number;
  status: 'open' | 'settled' | 'void';
  settled_how: 'recorded' | 'approved' | 'paid_earlier' | null;
  settled_at: string | null;
  receipt_id: number | null;
  receipt_number: string | null;
  pending_report_id: number | null;
}

export interface DuesInstallment {
  month: string; // YYYY-MM
  due_on: string;
  amount: number;
  paid: number;
  status: InstallmentStatus;
  bill?: DuesBill | null;
}

export interface DuesLine {
  event_id: number | null;
  event: string;
  tier: string;
  monthly_fee: number;
  discount: number;
  months: number;
  one_time_fee: number;
  total: number;
  paid: number;
  remaining: number;
  owed_now: number;
  overdue: number;
  due_this_month: number;
  oldest_overdue_due_on: string | null;
  days_late: number;
  installments: DuesInstallment[];
  active: boolean;
}

export interface DuesStatement {
  member_id: number;
  status: string;
  maturity: number;
  discount: number;
  lines: DuesLine[];
  credit: number;
  totals: {
    total: number; paid: number; remaining: number; owed_now: number; overdue: number;
    due_this_month: number; days_late: number;
  };
}

export interface DuesReceipt {
  id: number;
  number: string | null;
  status: 'pending' | 'confirmed' | 'rejected';
  member_id: number;
  member: string | null;
  mtr_id: string | null;
  season_id: number;
  paid_on: string;
  total: number;
  method: string | null;
  method_id: number | null;
  reference: string | null;
  note: string | null;
  lines: { event_id: number | null; event: string; amount: number; months: string[] }[];
  has_proof: boolean;
  confirmed_by: string | null;
  confirmed_at: string | null;
  reject_reason: string | null;
  created_at: string | null;
}

export interface MemberDues {
  seasons: { id: number; name: string; status: string }[];
  season: FinanceSeasonBrief | null;
  statement: DuesStatement | null;
  receipts: DuesReceipt[];
  other_payments: { id: number; paid_on: string; amount: number; event: string; method: string | null; months: string[] }[];
  methods?: { id: number; name: string }[];
  can_settle?: boolean;
}

export interface DuesMailPreview {
  member_id: number;
  name: string;
  email: string | null;
  season_id: number;
  season: string;
  kind: 'notice' | 'overdue';
  period_key: string;
  amount: number;
  days_late: number;
  mail_enabled: boolean;
  lines: { event: string; owed_now: number; due_this_month: number; days_late: number }[];
}

export interface DuesLedger {
  season: FinanceSeasonBrief;
  months: string[];
  rows: DuesRow[];
  projection: {
    tier: string; fee: string; discount: number; base: number; monthly_fee: number; months: number;
    one_time_fee: number; members: number; projected: number;
  }[];
  totals: {
    members: number; active: number; projected: number; collected: number; expected: number;
    balance: number; unenrolled_paid: number; by_month: Record<string, number>;
    owed_now: number; overdue: number; late_members: number;
  };
  unlisted_payers: { member_id: number; name: string; paid: number }[];
  events: EventFee[];
}

/** An event's own dues fee (copied from a season preset, then editable). */
export interface EventFee {
  id: number;
  name: string;
  status: string | null;
  season_id: number | null;
  start_date: string | null;
  tier_id: number | null;
  monthly_fee: number;
  months: number;
  one_time_fee: number;
  dues_start: string | null;
}

/** One event's (or the team-wide bucket's) money in a season. */
export interface MoneyBlock {
  budget_lines: number;
  fmv: number;
  needed: number;
  spent: number;
  funding_secured: number;
  funding_expected: number;
  funding_received: number;
  dues_projected: number;
  dues_collected: number;
  dues_owed_now: number;
  dues_members: number;
  dues_late: number;
  gap: number;
}

export interface SeasonEventRow extends MoneyBlock {
  event_id: number | null; // null = team-wide
  name: string;
  status: string | null;
  start_date: string | null;
  fee: EventFee | null;
}

export interface SeasonEventsMoney {
  season: FinanceSeasonBrief;
  rows: SeasonEventRow[];
  totals: MoneyBlock;
}

export interface EventFinance extends MoneyBlock {
  event_id: number;
  name: string;
  season: FinanceSeasonBrief | null;
  fee: EventFee;
  can_edit_budget: boolean;
  can_edit_fee: boolean;
  dues_roster?: {
    member_id: number; name: string; mtr_id: string | null; total: number; paid: number;
    owed_now: number; days_late: number; active: boolean;
  }[];
}

/** Who holds a money row: an account, or (spreadsheet era) a legacy party. */
export interface FinanceHolder {
  kind: 'user' | 'party';
  id: number;
  name: string;
  legacy: boolean;
}

export type LedgerKind = 'dues' | 'funding' | 'spending' | 'handover';

export interface EntryProof {
  /** attached = a file is on it; declared = the logger said there was none; missing = neither (older entries) */
  state: 'attached' | 'declared' | 'missing';
  name: string | null;
  mime: string | null;
}

export interface LedgerEntry {
  kind: LedgerKind;
  id: number;
  date: string | null;
  amount: number;
  direction: 'in' | 'out' | 'move';
  title: string;
  holder: FinanceHolder | null;
  mine: boolean;
  can_edit: boolean;
  note: string | null;
  proof?: EntryProof;
  season_id: number | null;
  method: string | null;
  method_id: number | null;
  // per kind
  member_id?: number;
  party_id?: number | null;
  type?: string | null;
  event_id?: number | null;
  event?: string | null;
  event_team_id?: number | null;
  team?: string | null;
  category?: string | null;
  category_id?: number | null;
  subcategory_id?: number | null;
  count?: number;
  unit_cost?: number;
  receipt?: string | null;
  payee_party_id?: number | null;
  payee?: string | null;
  fees?: number;
  to?: FinanceHolder | null;
  to_method?: string | null;
}

export interface MyCash {
  methods: { id: number | null; name: string; amount: number }[];
  total: number;
}

type Named = { id: number; name: string };

export interface FinanceFormOptions {
  methods: Named[];
  categories: Named[];
  subcategories: Named[];
  funding_types: Named[];
  contacts: Named[];
  events: { id: number; name: string; teams: Named[] }[];
  holders: { id: number; name: string; me: boolean }[];
  owing: {
    member_id: number; name: string; mtr_id: string | null; tier: string | null;
    monthly_fee: number; balance: number; status: string;
  }[];
  expected_funding: { id: number; source: string; amount: number; season_id: number }[];
  season: FinanceSeasonBrief | null;
  can_handle_cash: boolean;
  can_edit: boolean;
}

export interface EventMoney {
  has_books: boolean;
  planned_fmv: number;
  planned_needed: number;
  spent: number;
  budget_lines: number;
}

// --- member roster ----------------------------------------------------------
export interface RosterMember {
  id: number;
  mtr_id: string | null;
  name: string;
  email: string | null;
  phone: string | null;
  university: string | null;
  college: string | null;
  major: string | null;
  graduating_year: number | null;
  location: string | null;
  joined_at: string | null;
  data_confidence: string | null;
  claimed: boolean; // account set up (password or Google linked)?
  is_active: boolean;
  events: string[];
}

export interface Participation {
  id: number | null; // the imported record's id; null when known only from teams
  team_id: number | null;
  source: 'team' | 'seat' | 'record';
  event_id: number;
  event_name: string;
  event_code: string | null;
  event_kind: string | null;
  event_start: string | null;
  role: string | null;
  team: string | null;
  mentor: string | null;
  rating: string | null;
  registered_at: string | null;
}

export interface RosterMemberDetail extends RosterMember {
  full_name: string | null;
  national_id: string | null;
  birthday: string | null;
  guardian_phone: string | null;
  guardian_kinship: string | null;
  uni_id: string | null;
  source_records: number | null;
  review_note: string | null;
  participations: Participation[];
}

export interface DuplicateHit {
  id: number;
  mtr_id: string | null;
  name: string;
  matched_on: string[];
}

export interface RosterStats {
  totals: {
    members: number; unnumbered: number; claimed: number; unclaimed: number; needs_review: number;
    participations: number; active_members: number; graduating_soon: number;
  };
  by_university: { name: string; count: number }[];
  by_major: { name: string; count: number }[];
  by_location: { name: string; count: number }[];
  by_graduating_year: { name: string; count: number }[];
  by_confidence: { name: string; count: number }[];
  joins_by_month: { month: string; count: number }[];
  activity: { events: number; members: number }[];
  events: {
    id: number; name: string; code: string | null; kind: string | null; start_date: string | null;
    status: string; participants: number; result: string | null;
  }[];
}

export interface EventParticipant {
  id: number | null;
  team_id: number | null;
  source: 'team' | 'seat' | 'record';
  member_id: number;
  mtr_id: string | null;
  name: string;
  role: string | null;
  team: string | null;
  mentor: string | null;
  rating: string | null;
  registered_at: string | null;
}

export type MaterialKind = 'slides' | 'book' | 'tasks' | 'answers' | 'tools';

export interface Course {
  id: number;
  title: string;
  description: string | null;
  cover_label: string | null;
  accent: string;
  cover_url: string | null;
  cover_path: string | null;
  is_published: boolean;
  sort_order: number;
  counts: Record<MaterialKind, number>;
  total: number;
  completed: number;
  percent: number;
  updated_at: string;
}

export interface CourseMaterial {
  id: number;
  kind: MaterialKind;
  title: string;
  path: string | null; // managers only
  is_link: boolean;
  media_type: string | null; // files only
  preview_url: string | null; // PDF rendition of an office file, shown inline
  unit: number | null;
  unit_label: string | null;
  sort_order: number;
  is_released: boolean;
  url: string | null; // null = held back from this viewer
  completed: boolean; // task sheets: the viewer's Task for it is submitted
  task: { id: number; status: TaskStatus } | null; // the viewer's own Task for this sheet
  handout: { assigned: number; submitted: number } | null; // managers, task sheets
}

export interface CourseDetail extends Course {
  materials: CourseMaterial[];
  can_manage: boolean;
  file_count: number | null;
}

export type ApplicationStatus = 'new' | 'contacted' | 'accepted' | 'waitlisted' | 'declined';

export interface Application {
  id: number;
  full_name: string;
  email: string;
  phone: string;
  school: string;
  year: string;
  subteam: string | null;
  motivation: string;
  event_id: number | null; // the event they applied to join; null = the team in general
  event_name: string | null;
  source: 'website' | 'portal'; // portal = "Request entry" on the sign-in page
  status: ApplicationStatus;
  notes: string | null;
  member_id: number | null;
  member_mtr_id: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
  roster_matches: { id: number; mtr_id: string | null; name: string; matched_on: string[] }[];
}

// --- AI assistant -----------------------------------------------------------
export type AiMode = 'assistant' | 'planner';

export interface AiConversation {
  id: number;
  title: string;
  mode: AiMode;
  created_at: string;
  updated_at: string;
}

export interface AiToolUse {
  name: string;
  input: Record<string, unknown>;
  result?: unknown;
}

export interface AiMessage {
  id: number;
  role: 'user' | 'assistant' | 'note';
  text: string;
  tools: AiToolUse[];
  created_at: string;
}

export interface AiAction {
  id: number;
  conversation_id: number | null;
  tool: string;
  summary: string;
  status: 'pending' | 'done' | 'rejected' | 'failed';
  input: Record<string, unknown>;
  result: Record<string, unknown> | null;
  created_at: string;
}

export interface AiConversationDetail extends AiConversation {
  messages: AiMessage[];
  actions: AiAction[];
}

export interface AiStatus {
  provider: string;
  available: boolean;
  models: { assistant: string; planner: string };
  embedder: string;
  /** provider "chain": the free-tier models in order, and which are cooling down */
  chain?: { link: string; ready: boolean; retry_in_s: number }[];
}

export interface AiConnection {
  id: number;
  agent: string;
  created_at: string;
  last_used_at: string | null;
}

export interface SearchHit {
  type: 'inventory' | 'event' | 'team' | 'person' | 'budget_line';
  id: number;
  score: number;
  semantic: number;
  lexical: number;
  text: string;
  name?: string;
  [key: string]: unknown;
}
