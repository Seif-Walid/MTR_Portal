/* Receipts as proof. Every money form asks for a photo/PDF of the receipt, or
   for the logger to tick "There was no receipt" by hand — one or the other,
   never neither. Reviewers then see the file, or that the logger said there
   was none. */
import { CameraOutlined, CloseOutlined, PaperClipOutlined } from '@ant-design/icons';
import { Button, Checkbox, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { Rule } from 'antd/es/form';
import { useRef, useState } from 'react';

import { api, ApiError } from '../../api/client';

import type { EntryProof, LedgerKind } from '../../api/types';

export interface ProofValue {
  file?: File | null;
  none?: boolean;
}

const MAX = 8 * 1024 * 1024;
const NEED = 'Attach a photo of the receipt, or tick “There was no receipt”.';
const EXT_MIME: Record<string, string> = {
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp',
  heic: 'image/heic', heif: 'image/heif', pdf: 'application/pdf',
};

const mimeOf = (f: File) => f.type || EXT_MIME[f.name.split('.').pop()?.toLowerCase() ?? ''] || '';

export const proofRule: Rule = {
  validator: (_, v?: ProofValue) => {
    if (v?.file && v.file.size > MAX) return Promise.reject(new Error('The receipt is too big (8 MB at most).'));
    return v?.file || v?.none ? Promise.resolve() : Promise.reject(new Error(NEED));
  },
};

const toDataUrl = (f: File) =>
  new Promise<string>((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(new Error('Could not read the receipt file'));
    r.readAsDataURL(f);
  });

/** The `proof` / `no_receipt` part of a money form's body. */
export async function proofBody(v?: ProofValue) {
  if (v?.file) {
    return { proof: { name: v.file.name, mime: mimeOf(v.file), data: await toDataUrl(v.file) }, no_receipt: false };
  }
  return { no_receipt: !!v?.none };
}

/** Form control: pick/snap a receipt, or tick that there was none. */
export function ProofInput({ value, onChange }: { value?: ProofValue; onChange?: (v: ProofValue) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const file = value?.file ?? null;
  const none = !!value?.none;
  return (
    <div>
      <input
        ref={input}
        type="file"
        accept="image/*,application/pdf,.heic,.heif"
        style={{ display: "none" }}
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onChange?.({ file: f, none: false });
          e.target.value = '';
        }}
      />
      {file ? (
        <Space>
          <Tag icon={<PaperClipOutlined />} color="green" style={{ maxWidth: 280, overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {file.name}
          </Tag>
          <Button size="small" onClick={() => input.current?.click()}>Change</Button>
          <Button size="small" type="text" icon={<CloseOutlined />} aria-label="Remove receipt"
            onClick={() => onChange?.({ file: null, none: false })} />
        </Space>
      ) : (
        <Button icon={<CameraOutlined />} disabled={none} onClick={() => input.current?.click()}>
          Attach receipt photo or PDF
        </Button>
      )}
      <div style={{ marginTop: 8 }}>
        <Checkbox
          checked={none}
          disabled={!!file}
          onChange={(e) => onChange?.({ file: null, none: e.target.checked })}
        >
          There was no receipt
        </Checkbox>
        {none && (
          <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12 }}>
            Reviewers will see that you said there was no receipt.
          </Typography.Text>
        )}
      </div>
    </div>
  );
}

export const proofUrl = (kind: LedgerKind, id: number) => `/api/finance/entries/${kind}/${id}/proof`;

/** Compact marker for a ledger row. */
export function ProofMark({ proof }: { proof?: EntryProof }) {
  if (!proof) return null;
  if (proof.state === 'attached') {
    return <Tooltip title="Receipt attached"><PaperClipOutlined className="fin-proof is-attached" /></Tooltip>;
  }
  if (proof.state === 'declared') return <Tag color="orange" style={{ marginInlineEnd: 0 }}>No receipt</Tag>;
  return null; // older entries from before receipts were asked for
}

/** The receipt line of an entry's details: the file, the logger's word that
 *  there was none, or — for older entries — a way to add one now. */
export function ProofDetail({ kind, id, proof, holder, canEdit, onSaved }: {
  kind: LedgerKind; id: number; proof?: EntryProof; holder: string; canEdit: boolean; onSaved: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const [value, setValue] = useState<ProofValue>({});
  const [busy, setBusy] = useState(false);
  const state = proof?.state ?? 'missing';
  const save = async () => {
    if (!value.file && !value.none) { message.error(NEED); return; }
    if (value.file && value.file.size > MAX) { message.error('The receipt is too big (8 MB at most).'); return; }
    setBusy(true);
    try {
      await api.put(`/api/finance/entries/${kind}/${id}/proof`, await proofBody(value));
      message.success(value.file ? 'Receipt attached.' : 'Marked as having no receipt.');
      setAdding(false);
      setValue({});
      onSaved();
    } catch (e) {
      message.error(e instanceof ApiError || e instanceof Error ? e.message : 'Could not save');
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      {state === 'attached' && (
        <Space wrap>
          <a href={proofUrl(kind, id)} target="_blank" rel="noreferrer">
            <PaperClipOutlined /> {proof?.name || 'View receipt'}
          </a>
        </Space>
      )}
      {state === 'declared' && (
        <Typography.Text>
          <Tag color="orange">No receipt</Tag>
          {holder === 'You' ? 'You said' : `${holder} said`} there was no receipt for this.
        </Typography.Text>
      )}
      {state === 'missing' && <Typography.Text type="secondary">None recorded (logged before receipts were asked for).</Typography.Text>}
      {canEdit && !adding && (
        <div style={{ marginTop: 6 }}>
          <Button size="small" onClick={() => setAdding(true)}>
            {state === 'attached' ? 'Replace receipt' : 'Attach receipt'}
          </Button>
        </div>
      )}
      {adding && (
        <div style={{ marginTop: 8 }}>
          <ProofInput value={value} onChange={setValue} />
          <Space style={{ marginTop: 8 }}>
            <Button size="small" onClick={() => { setAdding(false); setValue({}); }}>Cancel</Button>
            <Button size="small" type="primary" loading={busy} onClick={() => void save()}>Save</Button>
          </Space>
        </div>
      )}
    </div>
  );
}
