/** Finance by event: a season's books are the sum of its events' books plus a
 *  team-wide bucket. Each event owns its budget, funding and dues fee. */
import { Alert, Button, DatePicker, InputNumber, Segmented, Select, Skeleton, Space, Table, Tag, Tooltip, Typography, message } from 'antd';
import dayjs from 'dayjs';
import { useEffect, useMemo, useState } from 'react';

import { api, ApiError } from '../../api/client';
import type { EventFee, EventFinance, FinanceSeasonBrief, MoneyBlock, SeasonEventRow, SeasonEventsMoney } from '../../api/types';
import DataGrid from '../DataGrid';
import EmptyState from '../EmptyState';
import { Panel, StatRow, StatTile, egp } from '../charts';

const TEAM = 'team';
const keyOf = (r: SeasonEventRow) => (r.event_id == null ? TEAM : String(r.event_id));

export const feeTotal = (f: Pick<EventFee, 'monthly_fee' | 'months' | 'one_time_fee'>) =>
  (f.monthly_fee || 0) * (f.months || 0) + (f.one_time_fee || 0);

export function feeLabel(f: EventFee | null | undefined): string {
  if (!f || feeTotal(f) <= 0) return 'No dues';
  const parts = [];
  if (f.monthly_fee && f.months) parts.push(`${egp(f.monthly_fee)} × ${f.months} mo`);
  if (f.one_time_fee) parts.push(`${egp(f.one_time_fee)} once`);
  return parts.join(' + ');
}

/** An event's dues fee: start from a season preset, then adjust. */
export function EventFeeEditor({ fee, editable, seasons, onSaved }: {
  fee: EventFee;
  editable: boolean;
  /** Offer moving the event to another season (finance only). */
  seasons?: FinanceSeasonBrief[];
  onSaved: () => void;
}) {
  const [presets, setPresets] = useState<{ id: number; name: string; monthly_fee: number; months: number; one_time_fee: number }[]>([]);
  const [draft, setDraft] = useState({ monthly_fee: fee.monthly_fee, months: fee.months, one_time_fee: fee.one_time_fee });
  const [saving, setSaving] = useState(false);
  useEffect(() => setDraft({ monthly_fee: fee.monthly_fee, months: fee.months, one_time_fee: fee.one_time_fee }),
    [fee.monthly_fee, fee.months, fee.one_time_fee]);
  useEffect(() => {
    if (!editable || fee.season_id == null) return;
    api.get<{ rows: Record<string, string>[] }>(`/api/bulk/dues_tiers?season_id=${fee.season_id}`)
      .then((r) => setPresets(r.rows.filter((t) => t.season_id === String(fee.season_id)).map((t) => ({
        id: Number(t.id), name: t.name, monthly_fee: Number(t.monthly_fee) || 0,
        months: Number(t.months) || 0, one_time_fee: Number(t.one_time_fee) || 0,
      }))))
      .catch(() => setPresets([]));
  }, [editable, fee.season_id]);

  const put = async (body: Record<string, unknown>, ok?: string) => {
    setSaving(true);
    try {
      await api.put(`/api/finance/events/${fee.id}/finance`, body);
      if (ok) message.success(ok);
      onSaved();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not save the fee');
    } finally {
      setSaving(false);
    }
  };
  const dirty = draft.monthly_fee !== fee.monthly_fee || draft.months !== fee.months || draft.one_time_fee !== fee.one_time_fee;
  const total = feeTotal(draft);

  if (!editable) {
    return (
      <div className="fin-fee">
        <div><span className="u-label">Dues per member</span><strong>{feeLabel(fee)}</strong></div>
        {feeTotal(fee) > 0 && <div><span className="u-label">Total</span><strong>{egp(feeTotal(fee))} EGP</strong></div>}
        <div><span className="u-label">First month</span><strong>{fee.dues_start ? dayjs(fee.dues_start).format('MMM YYYY') : 'Season start'}</strong></div>
      </div>
    );
  }
  return (
    <div className="fin-fee">
      {seasons && (
        <label>
          <span className="u-label">Season</span>
          <Select
            size="small"
            style={{ minWidth: 150 }}
            value={fee.season_id ?? 0}
            onChange={(v: number) => void put({ season_id: v || null }, 'Moved — its budget and funding moved with it')}
            options={[{ value: 0, label: 'No season' }, ...seasons.map((s) => ({ value: s.id, label: s.name }))]}
          />
        </label>
      )}
      <label>
        <span className="u-label">Start from preset</span>
        <Select
          size="small"
          style={{ minWidth: 140 }}
          placeholder={presets.length ? 'Pick a preset' : 'No presets'}
          disabled={!presets.length}
          value={fee.tier_id != null && presets.some((p) => p.id === fee.tier_id) ? fee.tier_id : undefined}
          onChange={(v: number) => void put({ preset_id: v })}
          options={presets.map((p) => ({ value: p.id, label: `${p.name} — ${feeLabel({ ...fee, ...p })}` }))}
        />
      </label>
      <label>
        <span className="u-label">Monthly fee</span>
        <InputNumber size="small" min={0} value={draft.monthly_fee} style={{ width: 100 }}
          onChange={(v) => setDraft((d) => ({ ...d, monthly_fee: Number(v) || 0 }))} />
      </label>
      <label>
        <span className="u-label">Months</span>
        <InputNumber size="small" min={0} max={24} value={draft.months} style={{ width: 70 }}
          onChange={(v) => setDraft((d) => ({ ...d, months: Number(v) || 0 }))} />
      </label>
      <label>
        <span className="u-label">One-time fee</span>
        <InputNumber size="small" min={0} value={draft.one_time_fee} style={{ width: 100 }}
          onChange={(v) => setDraft((d) => ({ ...d, one_time_fee: Number(v) || 0 }))} />
      </label>
      <label>
        <Tooltip title="First month its dues fall due (empty = season start)">
          <span className="u-label">First month</span>
        </Tooltip>
        <DatePicker size="small" picker="month" style={{ width: 120 }} placeholder="Season start"
          value={fee.dues_start ? dayjs(fee.dues_start) : null}
          onChange={(d) => void put({ dues_start: d ? d.startOf('month').format('YYYY-MM-DD') : null })} />
      </label>
      <div className="fin-fee__total">
        <span className="u-label">Per member</span>
        <strong>{total > 0 ? `${egp(total)} EGP` : 'No dues'}</strong>
      </div>
      {dirty && (
        <Button size="small" type="primary" loading={saving} onClick={() => void put(draft, 'Fee saved')}>
          Save fee
        </Button>
      )}
    </div>
  );
}

function MoneyStats({ m }: { m: MoneyBlock }) {
  return (
    <StatRow min={150}>
      <StatTile label="Still to buy" value={egp(m.needed)} unit="EGP" sub={`${m.budget_lines} budget lines`} />
      <StatTile label="Spent" value={egp(m.spent)} unit="EGP" />
      <StatTile label="Funding" value={egp(m.funding_secured + m.funding_expected)} unit="EGP"
        sub={`${egp(m.funding_secured)} secured · ${egp(m.funding_expected)} expected`} />
      <StatTile label="Dues" value={egp(m.dues_projected)} unit="EGP"
        sub={`${egp(m.dues_collected)} collected · ${m.dues_members} members${m.dues_late ? ` · ${m.dues_late} late` : ''}`} />
      <StatTile label={m.gap > 0 ? 'Short by' : 'Covered, with'} value={egp(Math.abs(m.gap))} unit="EGP"
        sub="Still to buy − funding − dues" tone={m.gap > 0 ? 'danger' : 'good'} />
    </StatRow>
  );
}

/** One slice of the books (an event, or team-wide): its budget and funding grids. */
function SliceSheets({ eventId, seasonId, canEditBudget, canEditFunding, onChanged }: {
  eventId: number | null; seasonId: number; canEditBudget: boolean; canEditFunding: boolean; onChanged: () => void;
}) {
  const [view, setView] = useState<'budget' | 'funding'>('budget');
  const fixed = { event_id: eventId == null ? '' : String(eventId), season_id: String(seasonId) };
  const sheet = view === 'budget' ? 'budget_lines' : 'funding_lines';
  const allowed = view === 'budget' ? canEditBudget : canEditFunding;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {canEditFunding && (
        <Segmented size="small" value={view} onChange={(v) => setView(v as typeof view)} style={{ alignSelf: 'flex-start' }}
          options={[{ value: 'budget', label: 'Budget' }, { value: 'funding', label: 'Funding' }]} />
      )}
      {allowed && (
        <DataGrid
          key={`${sheet}-${fixed.event_id}-${fixed.season_id}`}
          table={sheet}
          fixed={fixed}
          reloadOnSave
          allowUpload
          compact
          showDescription={false}
          height="48vh"
          onChanged={onChanged}
        />
      )}
    </div>
  );
}

/** Finance › Budget: the season, event by event. */
export function SeasonByEvent({ seasonId, seasons, canEdit, tick, onChanged }: {
  seasonId: string; seasons: FinanceSeasonBrief[]; canEdit: boolean; tick: number; onChanged: () => void;
}) {
  const [data, setData] = useState<SeasonEventsMoney | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    api.get<SeasonEventsMoney>(`/api/finance/seasons/${seasonId}/events`).then(setData).catch(() => setData(null));
  }, [seasonId, tick]);
  const rows = data?.rows ?? [];
  const selected = useMemo(() => rows.find((r) => keyOf(r) === open) ?? null, [rows, open]);
  useEffect(() => { // first event open by default
    if (rows.length && (open == null || !rows.some((r) => keyOf(r) === open))) setOpen(keyOf(rows[0]));
  }, [rows, open]);
  if (!data) return <Skeleton active />;
  const t = data.totals;
  const num = (k: keyof MoneyBlock) => ({
    dataIndex: k, align: 'right' as const,
    render: (v: number) => <span style={{ fontVariantNumeric: 'tabular-nums' }}>{egp(v)}</span>,
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <MoneyStats m={t} />
      <Panel title={`${data.season.name}, event by event`} extra="The season is the sum of these rows. Click one to open its books.">
        <Table<SeasonEventRow>
          size="small"
          pagination={false}
          rowKey={keyOf}
          dataSource={rows}
          rowClassName={(r) => `fin-evrow${keyOf(r) === open ? ' is-open' : ''}`}
          onRow={(r) => ({ onClick: () => setOpen(keyOf(r)) })}
          locale={{ emptyText: <EmptyState compact phrase="No events in this season yet." /> }}
          columns={[
            {
              title: 'Event', key: 'name',
              render: (_, r) => r.event_id == null
                ? <Tooltip title="Money tied to no event of this season"><Tag>{r.name}</Tag></Tooltip>
                : <strong>{r.name}</strong>,
            },
            { title: 'Dues fee', key: 'fee', render: (_, r) => (r.fee ? feeLabel(r.fee) : '—') },
            { title: 'Still to buy', ...num('needed') },
            { title: 'Spent', ...num('spent') },
            { title: 'Funding', key: 'f', align: 'right', render: (_, r) => egp(r.funding_secured + r.funding_expected) },
            { title: 'Dues projected', ...num('dues_projected') },
            { title: 'Collected', ...num('dues_collected') },
            {
              title: 'Gap', dataIndex: 'gap', align: 'right',
              render: (v: number) => <span style={{ color: v > 0 ? 'var(--ant-color-error)' : undefined }}>{egp(v)}</span>,
            },
          ]}
          summary={() => (
            <Table.Summary.Row>
              <Table.Summary.Cell index={0}><strong>Season</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={1} />
              <Table.Summary.Cell index={2} align="right"><strong>{egp(t.needed)}</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={3} align="right"><strong>{egp(t.spent)}</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={4} align="right"><strong>{egp(t.funding_secured + t.funding_expected)}</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={5} align="right"><strong>{egp(t.dues_projected)}</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={6} align="right"><strong>{egp(t.dues_collected)}</strong></Table.Summary.Cell>
              <Table.Summary.Cell index={7} align="right"><strong>{egp(t.gap)}</strong></Table.Summary.Cell>
            </Table.Summary.Row>
          )}
        />
      </Panel>
      {selected && (
        <Panel
          title={selected.event_id == null ? `Team-wide — ${data.season.name}` : selected.name}
          extra={selected.event_id == null ? 'Workshop, tools and anything no single event pays for' : undefined}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {selected.fee && (
              <EventFeeEditor fee={selected.fee} editable={canEdit} seasons={canEdit ? seasons : undefined} onSaved={onChanged} />
            )}
            {canEdit ? (
              <SliceSheets eventId={selected.event_id} seasonId={data.season.id} canEditBudget canEditFunding onChanged={onChanged} />
            ) : (
              <Typography.Text type="secondary">
                {egp(selected.needed)} EGP still to buy over {selected.budget_lines} lines.
              </Typography.Text>
            )}
          </div>
        </Panel>
      )}
    </div>
  );
}

/** An event page's money: for finance, and for that event's managers. */
export function EventMoneyPanel({ eventId }: { eventId: number }) {
  const [data, setData] = useState<EventFinance | null>(null);
  const [failed, setFailed] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    api.get<EventFinance>(`/api/finance/events/${eventId}`).then(setData).catch(() => setFailed(true));
  }, [eventId, tick]);
  if (failed) return null;
  if (!data) return <Skeleton active />;
  const refresh = () => setTick((t) => t + 1);
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {data.season ? (
        <Typography.Text type="secondary">Counts in <strong>{data.season.name}</strong>.</Typography.Text>
      ) : (
        <Alert type="info" showIcon message="This event is in no finance season yet — give it a start date, or set its season from Finance › Budget." />
      )}
      <MoneyStats m={data} />
      <Panel title="Dues" extra="Everyone on this event's teams owes this">
        <EventFeeEditor fee={data.fee} editable={data.can_edit_fee} onSaved={refresh} />
        {data.dues_roster && data.dues_roster.length > 0 && (
          <Table
            style={{ marginTop: 12 }}
            size="small"
            pagination={data.dues_roster.length > 10 ? { pageSize: 10, size: 'small' } : false}
            rowKey="member_id"
            dataSource={data.dues_roster}
            columns={[
              { title: 'Member', key: 'n', render: (_, r) => <>{r.name}{!r.active && <Tag style={{ marginLeft: 6 }}>withdrawn</Tag>}</> },
              { title: 'Total', dataIndex: 'total', align: 'right', render: egp },
              { title: 'Paid', dataIndex: 'paid', align: 'right', render: egp },
              {
                title: 'Owed now', key: 'o', align: 'right',
                render: (_, r) => r.owed_now
                  ? <span style={{ color: r.days_late ? 'var(--ant-color-error)' : undefined }}>{egp(r.owed_now)}{r.days_late ? ` · ${r.days_late}d late` : ''}</span>
                  : '—',
              },
            ]}
          />
        )}
      </Panel>
      {data.season && data.can_edit_budget && (
        <Panel title="Budget" extra="What this event needs to buy">
          <Space direction="vertical" style={{ width: '100%' }}>
            <SliceSheets eventId={data.event_id} seasonId={data.season.id} canEditBudget
              canEditFunding={data.can_edit_fee} onChanged={refresh} />
          </Space>
        </Panel>
      )}
    </div>
  );
}
