/* My Dues — every member's own money page: what each event costs them this
   season, month by month, what they've paid (numbered receipts, PDF), what
   they owe right now and how late it is, and an "I paid" form for InstaPay /
   online transfers that finance confirms.

   Every month of every event is a stored bill. A bill is settled once — by
   finance recording it, by finance approving the member's proof, or by older
   payments covering it — and this page shows which it is. */
import { CheckCircleFilled, ClockCircleOutlined, DownloadOutlined, UploadOutlined } from '@ant-design/icons';
import {
  Alert, Button, Checkbox, DatePicker, Empty, Form, Input, Modal, Popconfirm, Select,
  Skeleton, Tag, Tooltip, Typography, Upload, message,
} from 'antd';
import type { UploadFile } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { useCallback, useEffect, useState } from 'react';

import { api, ApiError } from '../api/client';
import type { DuesBill, DuesInstallment, DuesLine, DuesReceipt, MemberDues } from '../api/types';
import { egp } from '../components/charts';
import { MethodPicker } from '../components/finance/MoneyForms';
import { ProofInput, proofBody, proofRule, type ProofValue } from '../components/finance/ReceiptProof';
import './home.css';
import './finance.css';

const monthLabel = (m: string) => dayjs(`${m}-01`).format('MMM');
const monthsLabel = (ms: string[]) =>
  !ms.length ? 'ahead' : ms.length === 1 ? dayjs(`${ms[0]}-01`).format('MMM YYYY')
    : `${dayjs(`${ms[0]}-01`).format('MMM')} – ${dayjs(`${ms[ms.length - 1]}-01`).format('MMM YYYY')}`;

const STATUS_TEXT: Record<DuesInstallment['status'], string> = {
  paid: 'Paid', partial: 'Part paid', upcoming: 'Not due yet', due: 'Due now', overdue: 'Late', cancelled: 'Cancelled',
};

/** What a stored bill's state means to the member, in words. */
function billState(i: DuesInstallment): { key: string; text: string } {
  const b = i.bill;
  if (b?.status === 'settled') {
    const how = b.settled_how === 'approved' ? 'your proof was approved'
      : b.settled_how === 'recorded' ? 'finance recorded it' : 'paid earlier';
    return { key: 'paid', text: `Settled — ${how}${b.receipt_number ? ` · ${b.receipt_number}` : ''}` };
  }
  if (b?.pending_report_id) return { key: 'pending', text: 'Proof sent — waiting for finance' };
  return { key: i.status, text: STATUS_TEXT[i.status] };
}

/** One chip per month of an event's installments. */
function MonthStrip({ line }: { line: DuesLine }) {
  return (
    <div className="dues-strip" role="list">
      {line.installments.map((i) => {
        const st = billState(i);
        return (
          <Tooltip
            key={i.month}
            title={`${dayjs(`${i.month}-01`).format('MMMM YYYY')} · ${egp(i.amount)} EGP · ${st.text}${
              i.paid > 0 && st.key !== 'paid' ? ` (${egp(i.paid)} paid)` : ''}${
              st.key !== 'paid' ? ` · due ${dayjs(i.due_on).format('D MMM')}` : ''}`}
          >
            <span role="listitem" className={`dues-chip is-${st.key}`}>
              <span className="dues-chip__m">{monthLabel(i.month)}</span>
              <span className="dues-chip__v">
                {st.key === 'paid' ? <CheckCircleFilled /> : st.key === 'pending' ? <ClockCircleOutlined /> : egp(i.amount - i.paid)}
              </span>
            </span>
          </Tooltip>
        );
      })}
    </div>
  );
}

/** The event's bills, one row each, with who settled it and how. Finance can
 *  settle an open one from here. */
function BillRows({ line, onSettle }: { line: DuesLine; onSettle?: (b: DuesBill) => void }) {
  const rows = line.installments.filter((i) => i.bill && i.bill.status !== 'void');
  if (!rows.length) return null;
  return (
    <div className="dues-bills">
      {rows.map((i) => {
        const b = i.bill!;
        const st = billState(i);
        const open = b.status === 'open';
        return (
          <div key={b.id} className={`dues-bill is-${st.key}`}>
            <div className="dues-bill__main">
              <span className="dues-bill__text">{dayjs(`${b.month}-01`).format('MMMM YYYY')}</span>
              <span className="dues-bill__sub">
                {open ? `Due ${dayjs(b.due_on).format('D MMM')}` : st.text}
                {open && i.paid > 0 && ` · ${egp(i.paid)} of ${egp(b.amount)} paid`}
              </span>
            </div>
            <strong className="fin-amt">{egp(b.amount)}</strong>
            {st.key === 'paid' ? <Tag color="success" icon={<CheckCircleFilled />}>Settled</Tag>
              : st.key === 'pending' ? <Tag color="processing" icon={<ClockCircleOutlined />}>Proof sent</Tag>
              : <Tag color={st.key === 'overdue' ? 'error' : st.key === 'due' ? 'warning' : 'default'}>{st.text}</Tag>}
            {onSettle && open && (
              <Button size="small" onClick={() => onSettle(b)}>Mark settled</Button>
            )}
          </div>
        );
      })}
    </div>
  );
}

function EventCard({ line, onSettle }: { line: DuesLine; onSettle?: (b: DuesBill) => void }) {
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
      <BillRows line={line} onSettle={onSettle} />
    </section>
  );
}

function ReceiptRow({ r, onWithdraw }: { r: DuesReceipt; onWithdraw?: (id: number) => void }) {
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
        {r.status === 'pending' && onWithdraw && (
          <Popconfirm title="Withdraw this report?" onConfirm={() => onWithdraw(r.id)}>
            <Button size="small" type="text">Withdraw</Button>
          </Popconfirm>
        )}
      </div>
    </div>
  );
}

interface PayValues { method_id?: number; paid_on?: Dayjs; reference?: string; note?: string; proof?: ProofValue }

/** Open bills that can still be paid. A member can't send proof twice for
 *  one bill; finance still sees it (and settling it directly makes the
 *  waiting proof un-approvable — a bill is settled once). */
function payable(data: MemberDues, withPending: boolean): { bill: DuesBill; event: string; owed: number; late: boolean; dueNow: boolean }[] {
  return (data.statement?.lines ?? []).filter((l) => l.active).flatMap((l) => l.installments
    .filter((i) => i.bill?.status === 'open' && (withPending || !i.bill.pending_report_id))
    .map((i) => ({ bill: i.bill!, event: l.event, owed: Math.max(i.amount - i.paid, 0),
      late: i.status === 'overdue', dueNow: i.status === 'due' || i.status === 'overdue' })));
}

/** Pick bills and either send proof of paying them (member) or mark them
 *  settled (finance). Either way each bill can only ever be settled once:
 *  if someone else settled one first, the server says so and nothing is kept. */
function PayBillsModal({ mode, open, data, memberId, preselect, onClose, onDone }: {
  mode: 'report' | 'settle'; open: boolean; data: MemberDues; memberId?: number; preselect?: number[];
  onClose: () => void; onDone: () => void;
}) {
  const [form] = Form.useForm<PayValues>();
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [picked, setPicked] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const bills = payable(data, mode === 'settle');
  const total = bills.filter((b) => picked.includes(b.bill.id)).reduce((a, b) => a + b.owed, 0);
  const report = mode === 'report';

  useEffect(() => {
    if (!open) return;
    form.resetFields();
    setFiles([]);
    setPicked(preselect?.length ? preselect : bills.filter((b) => b.dueNow).map((b) => b.bill.id));
    const methods = data.methods ?? [];
    const first = report ? methods.find((m) => !/cash/i.test(m.name)) ?? methods[0] : methods.find((m) => /cash/i.test(m.name)) ?? methods[0];
    form.setFieldsValue({ method_id: first?.id, paid_on: dayjs() });
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (v: PayValues) => {
    if (!picked.length) { message.error('Pick the bills this pays.'); return; }
    const paidOn = (v.paid_on ?? dayjs()).format('YYYY-MM-DD');
    setBusy(true);
    try {
      if (report) {
        const fd = new FormData();
        fd.append('method_id', String(v.method_id));
        fd.append('paid_on', paidOn);
        fd.append('bill_ids', JSON.stringify(picked));
        if (data.season) fd.append('season_id', String(data.season.id));
        if (v.reference) fd.append('reference', v.reference);
        if (v.note) fd.append('note', v.note);
        const f = files[0]?.originFileObj;
        if (f) fd.append('proof', f);
        await api.upload('/api/finance/me/report-payment', fd);
        message.success("Sent to finance. Once they approve it the bills show as settled and you get the receipt by mail.");
      } else {
        const r = await api.post<{ number: string }>('/api/finance/money-in/dues', {
          member_id: memberId, bill_ids: picked, method_id: v.method_id, paid_on: paidOn,
          reference: v.reference || null, note: v.note || null, ...(await proofBody(v.proof)),
        });
        message.success(`Settled — receipt ${r.number} mailed to the member.`);
      }
      onDone();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not save it');
      if (e instanceof ApiError && e.status === 409) onDone(); // someone settled one first: show the fresh state
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open={open} title={report ? 'I paid' : 'Mark bills settled'}
      okText={report ? `Send proof for ${egp(total)} EGP` : `Settle ${egp(total)} EGP`} onOk={() => form.submit()}
      okButtonProps={{ loading: busy, disabled: total <= 0 }} onCancel={onClose} destroyOnHidden>
      <Typography.Paragraph type="secondary" style={{ marginTop: -4 }}>
        {report
          ? <>Paid by InstaPay, bank transfer or another online method? Tick the bills it pays and add a screenshot.
            Paid in cash? The person you handed it to marks it settled — you'll get the receipt by mail.</>
          : <>The member paid you, or you saw the transfer. Each bill can be settled only once — if the member already
            sent proof for one, approve that instead (Finance › Pending).</>}
      </Typography.Paragraph>
      <div className="dues-pick">
        {bills.length === 0 && <Typography.Text type="secondary">No open bills.</Typography.Text>}
        <Checkbox.Group value={picked} onChange={(v) => setPicked(v as number[])} style={{ display: 'contents' }}>
          {bills.map((b) => (
            <Checkbox key={b.bill.id} value={b.bill.id} className="dues-pick__row">
              <span>{b.event} · {dayjs(`${b.bill.month}-01`).format('MMM YYYY')}</span>
              {b.late && <Tag color="error" style={{ marginLeft: 6 }}>Late</Tag>}
              {b.bill.pending_report_id && <Tag color="processing" style={{ marginLeft: 6 }}>Proof sent</Tag>}
              <span className="dues-pick__amt">{egp(b.owed)} EGP</span>
            </Checkbox>
          ))}
        </Checkbox.Group>
      </div>
      <Form form={form} layout="vertical" onFinish={(v) => void submit(v)} requiredMark={false}>
        <Form.Item name="method_id" label={report ? 'How you paid' : 'How they paid'} rules={[{ required: true, message: 'Pick a method' }]}>
          <MethodPicker options={data.methods ?? []} />
        </Form.Item>
        <Form.Item name="paid_on" label="When">
          <DatePicker style={{ width: '100%' }} allowClear={false} disabledDate={(d) => d.isAfter(dayjs(), 'day')} />
        </Form.Item>
        {report && (
          <Form.Item label="Screenshot of the transfer" extra="Image or PDF, up to 5 MB. Or give the reference number below.">
            <Upload beforeUpload={() => false} maxCount={1} accept="image/*,application/pdf" fileList={files}
              onChange={({ fileList }) => setFiles(fileList.slice(-1))}>
              <Button icon={<UploadOutlined />}>Choose file</Button>
            </Upload>
          </Form.Item>
        )}
        {!report && (
          <Form.Item name="proof" label="Receipt" rules={[proofRule]}
            extra="A photo of the transfer screenshot, deposit slip or handwritten receipt.">
            <ProofInput />
          </Form.Item>
        )}
        <Form.Item name="reference" label="Reference number"
          rules={report ? [{ validator: (_, v) => (v || files.length ? Promise.resolve() : Promise.reject(new Error('Add a screenshot or the reference'))) }] : []}>
          <Input placeholder={report ? 'e.g. the InstaPay transaction reference' : 'Optional'} maxLength={255} />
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
  const [settling, setSettling] = useState<number[] | null>(null);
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
      {!self && data.can_settle && hasBills && (
        <div><Button icon={<CheckCircleFilled />} onClick={() => setSettling([])}>Mark bills settled</Button></div>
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
        <div className="dues-cards">{st!.lines.map((l) => (
          <EventCard key={l.event_id ?? 'none'} line={l}
            onSettle={!self && data.can_settle ? (b) => setSettling([b.id]) : undefined} />
        ))}</div>
      ) : (
        <Empty description={self ? "You're not on any event with dues this season." : 'No dues this season.'} />
      )}

      <section>
        <h3 className="dues-h3">Payments & receipts</h3>
        {data.receipts.length === 0 && data.other_payments.length === 0 ? (
          <Typography.Text type="secondary">No payments yet.</Typography.Text>
        ) : (
          <div className="dues-receipts">
            {data.receipts.map((r) => <ReceiptRow key={r.id} r={r} onWithdraw={self ? (id) => void withdraw(id) : undefined} />)}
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
      {self && <PayBillsModal mode="report" open={paying} data={data} onClose={() => setPaying(false)}
        onDone={() => { setPaying(false); refresh(); }} />}
      {!self && data.can_settle && <PayBillsModal mode="settle" open={settling != null} data={data} memberId={memberId}
        preselect={settling ?? undefined} onClose={() => setSettling(null)} onDone={() => { setSettling(null); refresh(); }} />}
    </div>
  );
}

export default function MyDuesPage() {
  return <DuesView />;
}
