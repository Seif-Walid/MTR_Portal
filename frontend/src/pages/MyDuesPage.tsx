/* My Dues — every member's own money page: what each event costs them this
   season, month by month, what they've paid (numbered receipts, PDF), what
   they owe right now and how late it is, and an "I paid" form for InstaPay /
   online transfers that finance confirms. */
import { CheckCircleFilled, ClockCircleOutlined, DownloadOutlined, UploadOutlined } from '@ant-design/icons';
import {
  Alert, Button, DatePicker, Empty, Form, Input, InputNumber, Modal, Popconfirm, Select,
  Skeleton, Tag, Tooltip, Typography, Upload, message,
} from 'antd';
import type { UploadFile } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { useCallback, useEffect, useState } from 'react';

import { api, ApiError } from '../api/client';
import type { DuesInstallment, DuesLine, DuesReceipt, MemberDues } from '../api/types';
import { egp } from '../components/charts';
import { MethodPicker } from '../components/finance/MoneyForms';
import './home.css';
import './finance.css';

const monthLabel = (m: string) => dayjs(`${m}-01`).format('MMM');
const monthsLabel = (ms: string[]) =>
  !ms.length ? 'ahead' : ms.length === 1 ? dayjs(`${ms[0]}-01`).format('MMM YYYY')
    : `${dayjs(`${ms[0]}-01`).format('MMM')} – ${dayjs(`${ms[ms.length - 1]}-01`).format('MMM YYYY')}`;

const STATUS_TEXT: Record<DuesInstallment['status'], string> = {
  paid: 'Paid', partial: 'Part paid', upcoming: 'Not due yet', due: 'Due now', overdue: 'Late', cancelled: 'Cancelled',
};

/** One chip per month of an event's installments. */
function MonthStrip({ line }: { line: DuesLine }) {
  return (
    <div className="dues-strip" role="list">
      {line.installments.map((i) => (
        <Tooltip
          key={i.month}
          title={`${dayjs(`${i.month}-01`).format('MMMM YYYY')} · ${egp(i.amount)} EGP · ${STATUS_TEXT[i.status]}${
            i.paid > 0 && i.status !== 'paid' ? ` (${egp(i.paid)} paid)` : ''}${
            i.status !== 'paid' ? ` · due ${dayjs(i.due_on).format('D MMM')}` : ''}`}
        >
          <span role="listitem" className={`dues-chip is-${i.status}`}>
            <span className="dues-chip__m">{monthLabel(i.month)}</span>
            <span className="dues-chip__v">{i.status === 'paid' ? <CheckCircleFilled /> : egp(i.amount - i.paid)}</span>
          </span>
        </Tooltip>
      ))}
    </div>
  );
}

function EventCard({ line }: { line: DuesLine }) {
  const pct = line.total ? Math.min(100, Math.round((line.paid / line.total) * 100)) : 0;
  return (
    <section className="dues-card">
      <header className="dues-card__head">
        <div>
          <h3>{line.event}</h3>
          <span className="dues-card__sub">
            {line.tier} · {egp(line.monthly_fee)} EGP × {line.months} months
            {line.discount > 0 && ` · ${Math.round(line.discount * 100)}% loyalty discount`}
            {line.one_time_fee > 0 && ` · ${egp(line.one_time_fee)} EGP one-time`}
          </span>
        </div>
        {line.overdue > 0 ? (
          <Tag color="error">{line.days_late} days late</Tag>
        ) : line.owed_now > 0 ? (
          <Tag color="warning">Due now</Tag>
        ) : line.remaining <= 0 && line.total > 0 ? (
          <Tag color="success">Paid up</Tag>
        ) : null}
      </header>
      <div className="dues-card__nums">
        <div><span>Event total</span><strong>{egp(line.total)}</strong></div>
        <div><span>Paid</span><strong>{egp(line.paid)}</strong></div>
        <div><span>Left</span><strong>{egp(line.remaining)}</strong></div>
        <div className={line.owed_now > 0 ? 'is-owed' : ''}><span>Owed now</span><strong>{egp(line.owed_now)}</strong></div>
      </div>
      <div className="dues-bar" aria-label={`${pct}% paid`}><span style={{ width: `${pct}%` }} /></div>
      <MonthStrip line={line} />
    </section>
  );
}

function ReceiptRow({ r, onWithdraw }: { r: DuesReceipt; onWithdraw: (id: number) => void }) {
  return (
    <div className="dues-receipt">
      <div className="dues-receipt__main">
        <div className="dues-receipt__title">
          {r.status === 'confirmed' ? (
            <span className="u-mono">{r.number}</span>
          ) : r.status === 'pending' ? (
            <Tag icon={<ClockCircleOutlined />} color="processing">Waiting for finance to confirm</Tag>
          ) : (
            <Tag color="error">Not confirmed</Tag>
          )}
          <span className="dues-receipt__date">{dayjs(r.paid_on).format('D MMM YYYY')}{r.method && ` · ${r.method}`}</span>
        </div>
        <div className="dues-receipt__lines">
          {r.lines.map((ln, i) => (
            <span key={i}>{ln.event}{ln.months.length ? ` · ${monthsLabel(ln.months)}` : ''} · {egp(ln.amount)} EGP</span>
          ))}
        </div>
        {r.status === 'rejected' && r.reject_reason && (
          <Typography.Text type="danger" style={{ fontSize: 12.5 }}>{r.reject_reason}</Typography.Text>
        )}
      </div>
      <div className="dues-receipt__side">
        <strong className="fin-amt">{egp(r.total)} EGP</strong>
        {r.status === 'confirmed' && (
          <Button size="small" icon={<DownloadOutlined />} href={`/api/finance/receipts/${r.id}/pdf`} target="_blank">
            Receipt
          </Button>
        )}
        {r.status === 'pending' && (
          <Popconfirm title="Withdraw this report?" onConfirm={() => onWithdraw(r.id)}>
            <Button size="small" type="text">Withdraw</Button>
          </Popconfirm>
        )}
      </div>
    </div>
  );
}

interface PayValues { method_id?: number; paid_on?: Dayjs; reference?: string; note?: string; amounts?: Record<string, number> }

function ReportPaymentModal({ open, data, onClose, onDone }: {
  open: boolean; data: MemberDues; onClose: () => void; onDone: () => void;
}) {
  const [form] = Form.useForm<PayValues>();
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [busy, setBusy] = useState(false);
  const lines = (data.statement?.lines ?? []).filter((l) => l.active);
  const keyOf = (l: DuesLine) => String(l.event_id ?? 'none');
  const amounts = Form.useWatch('amounts', form) ?? {};
  const total = Object.values(amounts).reduce((a, b) => a + (Number(b) || 0), 0);

  useEffect(() => {
    if (!open) return;
    form.resetFields();
    setFiles([]);
    const online = data.methods?.find((m) => !/cash/i.test(m.name)) ?? data.methods?.[0];
    form.setFieldsValue({
      method_id: online?.id, paid_on: dayjs(),
      amounts: Object.fromEntries(lines.map((l) => [keyOf(l), l.owed_now || 0])),
    });
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (v: PayValues) => {
    const picked = lines
      .map((l) => ({ event_id: l.event_id, amount: Number(v.amounts?.[keyOf(l)] || 0) }))
      .filter((l) => l.amount > 0);
    if (!picked.length) { message.error('Enter how much you paid.'); return; }
    const fd = new FormData();
    fd.append('method_id', String(v.method_id));
    fd.append('paid_on', (v.paid_on ?? dayjs()).format('YYYY-MM-DD'));
    fd.append('lines', JSON.stringify(picked));
    if (data.season) fd.append('season_id', String(data.season.id));
    if (v.reference) fd.append('reference', v.reference);
    if (v.note) fd.append('note', v.note);
    const f = files[0]?.originFileObj;
    if (f) fd.append('proof', f);
    setBusy(true);
    try {
      await api.upload('/api/finance/me/report-payment', fd);
      message.success("Sent to finance. You'll get the receipt by mail once they confirm it.");
      onDone();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not send it');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} title="I paid" okText={`Send ${egp(total)} EGP to finance`} onOk={() => form.submit()}
      okButtonProps={{ loading: busy, disabled: total <= 0 }} onCancel={onClose} destroyOnHidden>
      <Typography.Paragraph type="secondary" style={{ marginTop: -4 }}>
        Paid by InstaPay, bank transfer or another online method? Tell finance here with a screenshot. Paid in
        cash? The person you handed it to logs it — you'll get the receipt by mail.
      </Typography.Paragraph>
      <Form form={form} layout="vertical" onFinish={(v) => void submit(v)} requiredMark={false}>
        <Form.Item name="method_id" label="How you paid" rules={[{ required: true, message: 'Pick a method' }]}>
          <MethodPicker options={data.methods ?? []} />
        </Form.Item>
        <div className="dues-pay-lines">
          {lines.map((l) => (
            <Form.Item key={keyOf(l)} name={['amounts', keyOf(l)]} label={
              <span>{l.event} <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                · owed now {egp(l.owed_now)} · left {egp(l.remaining)}</Typography.Text></span>}>
              <InputNumber min={0} style={{ width: '100%' }} addonAfter="EGP" />
            </Form.Item>
          ))}
        </div>
        <Form.Item name="paid_on" label="When">
          <DatePicker style={{ width: '100%' }} allowClear={false} disabledDate={(d) => d.isAfter(dayjs(), 'day')} />
        </Form.Item>
        <Form.Item label="Screenshot of the transfer" extra="Image or PDF, up to 5 MB. Or give the reference number below.">
          <Upload beforeUpload={() => false} maxCount={1} accept="image/*,application/pdf" fileList={files}
            onChange={({ fileList }) => setFiles(fileList.slice(-1))}>
            <Button icon={<UploadOutlined />}>Choose file</Button>
          </Upload>
        </Form.Item>
        <Form.Item name="reference" label="Reference number"
          rules={[{ validator: (_, v) => (v || files.length ? Promise.resolve() : Promise.reject(new Error('Add a screenshot or the reference'))) }]}>
          <Input placeholder="e.g. the InstaPay transaction reference" maxLength={255} />
        </Form.Item>
        <Form.Item name="note" label="Note">
          <Input placeholder="Optional" maxLength={2000} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

/** The whole dues picture for one member. Used by My Dues and by finance
 *  looking at a member (`memberId`). */
export function DuesView({ memberId }: { memberId?: number }) {
  const [season, setSeason] = useState<number | null>(null);
  const [data, setData] = useState<MemberDues | null>(null);
  const [paying, setPaying] = useState(false);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((t) => t + 1), []);
  const self = memberId == null;

  useEffect(() => {
    const q = season != null ? `?season_id=${season}` : '';
    const url = self ? `/api/finance/me/dues${q}` : `/api/finance/members/${memberId}/dues${q}`;
    api.get<MemberDues>(url).then(setData).catch((e) => {
      message.error(e instanceof ApiError ? e.message : 'Could not load dues');
      setData({ seasons: [], season: null, statement: null, receipts: [], other_payments: [] });
    });
  }, [season, tick, memberId, self]);

  const withdraw = async (id: number) => {
    try {
      await api.delete(`/api/finance/me/reports/${id}`);
      refresh();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not withdraw it');
    }
  };

  if (!data) return <Skeleton active />;
  const st = data.statement;
  const t = st?.totals;
  const hasBills = !!st && st.lines.length > 0;

  return (
    <div className="dues-page">
      {self && (
        <header className="home-hero fin-hero">
          <span className="home-hero__orb" aria-hidden />
          <div className="home-hero__text">
            <span className="home-hero__pill">{data.season?.name ?? 'Dues'}</span>
            <h2 className="home-hero__greet">My dues</h2>
            <p className="home-hero__sub">
              {!hasBills ? 'You have no dues this season.'
                : t!.overdue > 0 ? <>You're <strong>{t!.days_late} days late</strong> — <strong>{egp(t!.owed_now)} EGP</strong> to pay now.</>
                : t!.owed_now > 0 ? <><strong>{egp(t!.owed_now)} EGP</strong> is due now.</>
                : t!.remaining > 0 ? <>You're up to date. <strong>{egp(t!.remaining)} EGP</strong> left this season.</>
                : <>All paid for the season. Thank you!</>}
            </p>
          </div>
          {hasBills && (
            <div className="fin-hero__actions">
              <Button size="large" type="primary" ghost icon={<UploadOutlined />} onClick={() => setPaying(true)}
                style={{ color: '#fff', borderColor: 'rgb(255 255 255 / .6)' }}>
                I paid
              </Button>
            </div>
          )}
        </header>
      )}

      {data.seasons.length > 1 && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <span className="u-label">Season</span>
          <Select value={data.season?.id} onChange={setSeason} style={{ minWidth: 220 }}
            options={data.seasons.map((s) => ({ value: s.id, label: s.name }))} />
        </div>
      )}

      {hasBills && t && (
        <div className="dues-totals">
          <div className={t.owed_now > 0 ? 'is-owed' : ''}><span>Owed now</span><strong>{egp(t.owed_now)}</strong><em>EGP</em></div>
          <div><span>Due this month</span><strong>{egp(t.due_this_month)}</strong><em>EGP</em></div>
          <div><span>Paid this season</span><strong>{egp(t.paid)}</strong><em>EGP</em></div>
          <div><span>Season total</span><strong>{egp(t.total)}</strong><em>EGP</em></div>
        </div>
      )}
      {hasBills && st!.status !== 'active' && (
        <Alert type="info" showIcon message="You've withdrawn this season — nothing more falls due." />
      )}
      {hasBills && data.season && (
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          Each month's dues fall due on day {data.season.collect_day ?? 1} and count as late
          {' '}{data.season.grace_days ?? 7} days after.
        </Typography.Text>
      )}

      {hasBills ? (
        <div className="dues-cards">{st!.lines.map((l) => <EventCard key={l.event_id ?? 'none'} line={l} />)}</div>
      ) : (
        <Empty description={self ? "You're not on any event with dues this season." : 'No dues this season.'} />
      )}

      <section>
        <h3 className="dues-h3">Payments & receipts</h3>
        {data.receipts.length === 0 && data.other_payments.length === 0 ? (
          <Typography.Text type="secondary">No payments yet.</Typography.Text>
        ) : (
          <div className="dues-receipts">
            {data.receipts.map((r) => <ReceiptRow key={r.id} r={r} onWithdraw={(id) => void withdraw(id)} />)}
            {data.other_payments.map((p) => (
              <div key={`p${p.id}`} className="dues-receipt">
                <div className="dues-receipt__main">
                  <div className="dues-receipt__title">
                    <Tooltip title="Logged before numbered receipts existed"><span className="u-mono">Recorded</span></Tooltip>
                    <span className="dues-receipt__date">{dayjs(p.paid_on).format('D MMM YYYY')}{p.method && ` · ${p.method}`}</span>
                  </div>
                  <div className="dues-receipt__lines">
                    <span>{p.event}{p.months.length ? ` · ${monthsLabel(p.months)}` : ''}</span>
                  </div>
                </div>
                <div className="dues-receipt__side"><strong className="fin-amt">{egp(p.amount)} EGP</strong></div>
              </div>
            ))}
          </div>
        )}
      </section>
      {self && <ReportPaymentModal open={paying} data={data} onClose={() => setPaying(false)} onDone={() => { setPaying(false); refresh(); }} />}
    </div>
  );
}

export default function MyDuesPage() {
  return <DuesView />;
}
