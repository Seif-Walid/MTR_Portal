import { CloudOutlined, DeleteOutlined, EditOutlined, LinkOutlined, PaperClipOutlined, StopOutlined, UploadOutlined } from '@ant-design/icons';
import {
  Alert,
  Avatar,
  Button,
  DatePicker,
  Descriptions,
  Divider,
  Drawer,
  Input,
  List,
  Popconfirm,
  Progress,
  Segmented,
  Space,
  Typography,
  Upload,
  message,
} from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import { api, ApiError } from '../api/client';
import type { Attachment, Priority, Task, TaskHistoryEntry, TaskStatus } from '../api/types';
import { can, useAuth } from '../auth/AuthContext';
import { MOVE_LABELS, PriorityTag, STATUS_META, StatusTag } from './tags';
import EmptyState from './EmptyState';

type ActivityItem =
  | { kind: 'comment'; at: string; author: string; body: string }
  | { kind: 'history'; at: string; actor: string; action: string; detail: string };

function historyLine(actor: string, action: string, detail: string): string {
  let d: Record<string, unknown> = {};
  try {
    d = JSON.parse(detail);
  } catch {
    /* ignore */
  }
  switch (action) {
    case 'created':
      return `${actor} created this task, assigned to ${d.assignee ?? '—'}`;
    case 'status_changed': {
      const from = STATUS_META[d.from as TaskStatus]?.label ?? String(d.from);
      const to = STATUS_META[d.to as TaskStatus]?.label ?? String(d.to);
      return `${actor} moved this from "${from}" to "${to}"`;
    }
    case 'edited': {
      const fields = Array.isArray(d.changed_fields) ? d.changed_fields.join(', ') : '';
      return `${actor} edited ${fields || 'this task'}`;
    }
    case 'blocked':
      return `${actor} marked this blocked${d.reason ? `: ${d.reason}` : ''}`;
    case 'unblocked':
      return `${actor} unblocked this task`;
    case 'attached':
      return `${actor} added ${d.kind === 'link' ? 'a link' : 'a file'}: ${d.name ?? ''}`;
    default:
      return `${actor} ${action}`;
  }
}

const fmtSize = (n: number) =>
  n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(2)} GB`
    : n >= 1024 ** 2 ? `${(n / 1024 ** 2).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;

const ATTACHMENT_ICON: Record<Attachment['kind'], React.ReactNode> = {
  file: <PaperClipOutlined />,
  drive: <CloudOutlined />,
  link: <LinkOutlined />,
};

/** PUTs the file straight to Google's resumable-upload URL, reporting
 * progress; resolves with Drive's file id. */
function putToDrive(url: string, file: File, onProgress: (pct: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(Math.round((100 * e.loaded) / e.total)); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try { resolve(JSON.parse(xhr.responseText).id); } catch { reject(new Error('Unexpected reply from Google Drive')); }
      } else reject(new Error(`Google Drive refused the upload (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error('Upload to Google Drive failed — check your connection'));
    xhr.send(file);
  });
}

export default function TaskDrawer({
  taskId,
  onClose,
  onChanged,
}: {
  taskId: number | null;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { me } = useAuth();
  const [task, setTask] = useState<Task | null>(null);
  const [history, setHistory] = useState<TaskHistoryEntry[]>([]);
  const [batch, setBatch] = useState<Task[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [blocking, setBlocking] = useState(false);
  const [blockReason, setBlockReason] = useState('');
  const [commentBody, setCommentBody] = useState('');
  const [commenting, setCommenting] = useState(false);
  const [drive, setDrive] = useState<{ connected: boolean; max_upload_mb: number } | null>(null);
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [linkUrl, setLinkUrl] = useState('');
  const [linkTitle, setLinkTitle] = useState('');
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<{ title: string; description: string; due: Dayjs | null; priority: Priority }>({
    title: '', description: '', due: null, priority: 'medium',
  });

  useEffect(() => {
    api.get<{ connected: boolean; max_upload_mb: number }>('/api/drive/status').then(setDrive).catch(() => {});
  }, []);

  const load = (id: number) =>
    api
      .get<Task>(`/api/tasks/${id}`)
      .then(setTask)
      .catch((e) => message.error(e.message));

  useEffect(() => {
    setTask(null);
    setHistory([]);
    setBatch(null);
    setBlocking(false);
    setBlockReason('');
    setEditing(false);
    if (taskId !== null) {
      void load(taskId);
      api.get<TaskHistoryEntry[]>(`/api/tasks/${taskId}/history`).then(setHistory).catch(() => {});
    }
  }, [taskId]);

  useEffect(() => {
    if (task?.batch_id && me && (task.assigner.id === me.id || me.level?.rank === 1)) {
      api.get<Task[]>(`/api/tasks/batch/${task.batch_id}`).then(setBatch).catch(() => setBatch(null));
    } else {
      setBatch(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [task?.batch_id]);

  if (!me) return null;

  const refreshHistory = (id: number) =>
    api.get<TaskHistoryEntry[]>(`/api/tasks/${id}/history`).then(setHistory).catch(() => {});

  const setStatus = async (to: TaskStatus) => {
    if (!task) return;
    setBusy(true);
    try {
      setTask(await api.patch<Task>(`/api/tasks/${task.id}/status`, { status: to }));
      await refreshHistory(task.id);
      onChanged();
      message.success('Status updated');
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Failed to update');
    } finally {
      setBusy(false);
    }
  };

  const isAssignee = task?.assignee.id === me.id;
  const isAssigner = task?.assigner.id === me.id;
  const canToggleBlocked = isAssignee || isAssigner || me.level?.rank === 1;
  const canEdit = isAssigner || me.level?.rank === 1;

  const startEdit = () => {
    if (!task) return;
    setDraft({
      title: task.title,
      description: task.description ?? '',
      due: task.due_date ? dayjs(task.due_date) : null,
      priority: task.priority,
    });
    setEditing(true);
  };

  const saveEdit = async () => {
    if (!task || !draft.title.trim()) return;
    const body: Record<string, unknown> = {};
    if (draft.title.trim() !== task.title) body.title = draft.title.trim();
    if (draft.description !== (task.description ?? '')) body.description = draft.description;
    if (draft.priority !== task.priority) body.priority = draft.priority;
    const newDue = draft.due ? draft.due.format('YYYY-MM-DD') : null;
    if (newDue !== (task.due_date ?? null)) {
      if (newDue) body.due_date = newDue;
      else body.clear_due_date = true;
    }
    if (Object.keys(body).length === 0) {
      setEditing(false);
      return;
    }
    setBusy(true);
    try {
      setTask(await api.patch<Task>(`/api/tasks/${task.id}`, body));
      await refreshHistory(task.id);
      setEditing(false);
      onChanged();
      message.success(task.assignee.id === me.id ? 'Task updated' : `Task updated — ${task.assignee.full_name} was emailed`);
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not save the changes');
    } finally {
      setBusy(false);
    }
  };
  // the server says which moves this person may make
  const actions = task
    ? task.allowed_moves.map((to) => ({ to, ...(MOVE_LABELS[`${task.status}>${to}`] ?? { label: to }) }))
    : [];

  const upload = async (file: File) => {
    if (!task) return false;
    try {
      if (drive?.connected) {
        // big files (CAD assemblies) go browser → Google Drive directly
        if (file.size > drive.max_upload_mb * 1024 * 1024) {
          message.error(`Files can be up to ${fmtSize(drive.max_upload_mb * 1024 * 1024)}`);
          return false;
        }
        const { upload_url } = await api.post<{ upload_url: string }>(`/api/tasks/${task.id}/drive-uploads`, {
          filename: file.name, size: file.size, content_type: file.type || 'application/octet-stream',
        });
        setUploadPct(0);
        const fileId = await putToDrive(upload_url, file, setUploadPct);
        await api.post(`/api/tasks/${task.id}/drive-uploads/complete`, { file_id: fileId });
      } else {
        const form = new FormData();
        form.append('file', file);
        await api.upload(`/api/tasks/${task.id}/attachments`, form);
      }
      await load(task.id);
      message.success(`${file.name} uploaded`);
    } catch (e) {
      message.error(e instanceof Error ? e.message : 'Upload failed');
    } finally {
      setUploadPct(null);
    }
    return false; // prevent antd's own upload
  };

  const addLink = async () => {
    if (!task || !linkUrl.trim()) return;
    try {
      await api.post(`/api/tasks/${task.id}/links`, { url: linkUrl.trim(), title: linkTitle.trim() || null });
      setLinkUrl('');
      setLinkTitle('');
      await load(task.id);
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not add the link');
    }
  };

  const submitBlock = async (isBlocked: boolean) => {
    if (!task) return;
    setBusy(true);
    try {
      setTask(await api.patch<Task>(`/api/tasks/${task.id}/blocked`, { is_blocked: isBlocked, reason: blockReason }));
      await refreshHistory(task.id);
      setBlocking(false);
      setBlockReason('');
      onChanged();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Failed to update');
    } finally {
      setBusy(false);
    }
  };

  const submitComment = async () => {
    if (!task || !commentBody.trim()) return;
    setCommenting(true);
    try {
      setTask(await api.post<Task>(`/api/tasks/${task.id}/comments`, { body: commentBody.trim() }));
      setCommentBody('');
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Failed to comment');
    } finally {
      setCommenting(false);
    }
  };

  const activity: ActivityItem[] = task
    ? [
        ...task.comments.map(
          (c): ActivityItem => ({ kind: 'comment', at: c.created_at, author: c.author.full_name, body: c.body }),
        ),
        ...history.map(
          (h): ActivityItem => ({ kind: 'history', at: h.created_at, actor: h.actor, action: h.action, detail: h.detail }),
        ),
      ].sort((a, b) => a.at.localeCompare(b.at))
    : [];

  const removeTask = async () => {
    if (!task) return;
    setBusy(true);
    try {
      await api.delete(`/api/tasks/${task.id}`);
      message.success('Task deleted');
      onChanged();
      onClose();
    } catch (e) {
      message.error(e instanceof ApiError ? e.message : 'Could not delete the task');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer
      open={taskId !== null}
      onClose={onClose}
      width={560}
      title={task?.title ?? 'Task'}
      extra={
        task && (canEdit || can(me, 'tasks.delete')) ? (
          <Space>
            {canEdit && !editing && (
              <Button icon={<EditOutlined />} onClick={startEdit}>
                Edit
              </Button>
            )}
            {can(me, 'tasks.delete') && (
              <Popconfirm
                title="Delete this task?"
                description={`"${task.title}" and its comments and files are removed for good.`}
                okText="Delete"
                okButtonProps={{ danger: true }}
                onConfirm={removeTask}
              >
                <Button danger icon={<DeleteOutlined />} loading={busy} aria-label="Delete task">
                  Delete
                </Button>
              </Popconfirm>
            )}
          </Space>
        ) : null
      }
    >
      {task && (
        <>
          <Space wrap>
            <StatusTag status={task.status} />
            <PriorityTag priority={task.priority} />
            {task.category && <Typography.Text type="secondary">#{task.category}</Typography.Text>}
          </Space>

          {task.is_blocked && (
            <Alert
              type="error"
              showIcon
              icon={<StopOutlined />}
              style={{ marginTop: 12 }}
              message="Blocked"
              description={task.blocked_reason || 'No reason given'}
              action={
                canToggleBlocked && (
                  <Button size="small" danger loading={busy} onClick={() => submitBlock(false)}>
                    Unblock
                  </Button>
                )
              }
            />
          )}

          {batch && batch.length > 1 && (
            <Alert
              type="info"
              style={{ marginTop: 12 }}
              message={`Part of a team assignment — ${batch.length} people`}
              description={
                <Space direction="vertical" size={2}>
                  {batch.map((t) => (
                    <Space key={t.id} size={6}>
                      <Typography.Text>{t.assignee.full_name}</Typography.Text>
                      <StatusTag status={t.status} />
                      {t.is_blocked && <Typography.Text type="danger">blocked</Typography.Text>}
                    </Space>
                  ))}
                </Space>
              }
            />
          )}

          <Descriptions column={1} size="small" style={{ marginTop: 16 }}>
            <Descriptions.Item label="Assigned by">{task.assigner.full_name}</Descriptions.Item>
            <Descriptions.Item label="Assigned to">{task.assignee.full_name}</Descriptions.Item>
            {task.event_team_name && (
              <Descriptions.Item label="Team">
                {task.event_team_name}
                {task.team_visible ? ' · visible to the whole team' : ''}
              </Descriptions.Item>
            )}
            {task.course_id && task.course_material_id && (
              <Descriptions.Item label="Course">
                <Link to={`/courses/${task.course_id}/${task.course_material_id}`}>Open the task sheet</Link>
                {' · submitting this counts toward your course progress'}
              </Descriptions.Item>
            )}
            <Descriptions.Item label="Due date">
              {task.due_date ? dayjs(task.due_date).format('DD MMM YYYY') : '—'}
            </Descriptions.Item>
            <Descriptions.Item label="Created">
              {dayjs(task.created_at).format('DD MMM YYYY HH:mm')}
            </Descriptions.Item>
            {task.origin_request_id && (
              <Descriptions.Item label="Origin">
                Spawned from request #{task.origin_request_id}
              </Descriptions.Item>
            )}
          </Descriptions>
          {editing ? (
            <Space direction="vertical" style={{ width: '100%', marginTop: 8 }} size={10}>
              <div>
                <Typography.Text type="secondary">Title</Typography.Text>
                <Input value={draft.title} maxLength={255}
                  onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
              </div>
              <div>
                <Typography.Text type="secondary">Due date</Typography.Text>
                <DatePicker style={{ width: '100%' }} value={draft.due} allowClear format="DD MMM YYYY"
                  onChange={(d) => setDraft({ ...draft, due: d })} />
                {task.due_date && draft.due && !draft.due.isSame(dayjs(task.due_date), 'day') && (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {draft.due.isBefore(dayjs(task.due_date)) ? 'Sooner' : 'Later'} than{' '}
                    {dayjs(task.due_date).format('DD MMM YYYY')}
                  </Typography.Text>
                )}
              </div>
              <div>
                <Typography.Text type="secondary">Priority</Typography.Text>
                <div>
                  <Segmented<Priority>
                    value={draft.priority}
                    onChange={(v) => setDraft({ ...draft, priority: v })}
                    options={[
                      { label: 'Low', value: 'low' },
                      { label: 'Medium', value: 'medium' },
                      { label: 'High', value: 'high' },
                      { label: 'Urgent', value: 'urgent' },
                    ]}
                  />
                </div>
              </div>
              <div>
                <Typography.Text type="secondary">Description</Typography.Text>
                <Input.TextArea value={draft.description} autoSize={{ minRows: 3, maxRows: 12 }}
                  onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
              </div>
              <Space>
                <Button type="primary" loading={busy} disabled={!draft.title.trim()} onClick={saveEdit}>
                  Save changes
                </Button>
                <Button onClick={() => setEditing(false)}>Cancel</Button>
              </Space>
              {task.assignee.id !== me.id && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {task.assignee.full_name} gets an email listing what changed.
                </Typography.Text>
              )}
            </Space>
          ) : (
            task.description && (
              <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8 }}>
                {task.description}
              </Typography.Paragraph>
            )
          )}

          {canToggleBlocked && !task.is_blocked && (
            <div style={{ marginTop: 8 }}>
              {blocking ? (
                <Space.Compact style={{ width: '100%' }}>
                  <Input
                    placeholder="Why is this blocked?"
                    value={blockReason}
                    onChange={(e) => setBlockReason(e.target.value)}
                    onPressEnter={() => submitBlock(true)}
                  />
                  <Button danger loading={busy} onClick={() => submitBlock(true)}>
                    Mark blocked
                  </Button>
                  <Button onClick={() => setBlocking(false)}>Cancel</Button>
                </Space.Compact>
              ) : (
                <Button size="small" icon={<StopOutlined />} onClick={() => setBlocking(true)}>
                  Mark as blocked
                </Button>
              )}
            </div>
          )}

          {actions.length > 0 && (
            <>
              <Divider plain>Workflow</Divider>
              <Space wrap>
                {actions.map((a) => (
                  <Button
                    key={a.to}
                    danger={a.danger}
                    type={a.to === 'approved' ? 'primary' : 'default'}
                    loading={busy}
                    onClick={() => setStatus(a.to)}
                  >
                    {a.label}
                  </Button>
                ))}
              </Space>
            </>
          )}

          <Divider plain>Files &amp; links</Divider>
          <List
            size="small"
            locale={{ emptyText: <EmptyState compact phrase="Nothing attached yet." /> }}
            dataSource={task.attachments}
            renderItem={(a) => (
              <List.Item>
                <a href={a.kind === 'link' && a.url ? a.url : `/api/tasks/attachments/${a.id}`} target="_blank" rel="noreferrer"
                  style={{ overflowWrap: 'anywhere' }}>
                  {ATTACHMENT_ICON[a.kind]} {a.filename}
                </a>
                <Typography.Text type="secondary">
                  {a.kind === 'link' ? 'link' : fmtSize(a.size)}
                </Typography.Text>
              </List.Item>
            )}
          />
          {(isAssignee || task.assigner.id === me.id || me.level?.rank === 1) && (
            <Space direction="vertical" style={{ width: '100%', marginTop: 8 }} size={8}>
              <Space.Compact style={{ width: '100%' }}>
                <Input placeholder="Link — GitHub, EasyEDA, Onshape…" value={linkUrl}
                  onChange={(e) => setLinkUrl(e.target.value)} onPressEnter={addLink} />
                <Input placeholder="Label (optional)" value={linkTitle} style={{ maxWidth: 160 }}
                  onChange={(e) => setLinkTitle(e.target.value)} onPressEnter={addLink} />
                <Button icon={<LinkOutlined />} onClick={addLink} disabled={!linkUrl.trim()}>Add</Button>
              </Space.Compact>
              <Upload beforeUpload={upload} showUploadList={false} disabled={uploadPct !== null}>
                <Button icon={<UploadOutlined />} loading={uploadPct !== null}>
                  Upload file
                </Button>
              </Upload>
              {uploadPct !== null && <Progress percent={uploadPct} size="small" />}
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {drive?.connected
                  ? `Files go to the club's Google Drive — up to ${fmtSize(drive.max_upload_mb * 1024 * 1024)} each.`
                  : 'Files up to 25 MB. For bigger files, add a link (or ask an admin to connect Google Drive).'}
              </Typography.Text>
            </Space>
          )}

          <Divider plain>Activity</Divider>
          <List
            size="small"
            locale={{ emptyText: <EmptyState compact phrase="No activity yet." /> }}
            dataSource={activity}
            renderItem={(item) =>
              item.kind === 'comment' ? (
                <List.Item>
                  <Space align="start">
                    <Avatar size="small">{item.author.charAt(0)}</Avatar>
                    <div>
                      <div>
                        <Typography.Text strong>{item.author}</Typography.Text>{' '}
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          {dayjs(item.at).format('DD MMM HH:mm')}
                        </Typography.Text>
                      </div>
                      <Typography.Text style={{ whiteSpace: 'pre-wrap' }}>{item.body}</Typography.Text>
                    </div>
                  </Space>
                </List.Item>
              ) : (
                <List.Item>
                  <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                    {historyLine(item.actor, item.action, item.detail)} ·{' '}
                    {dayjs(item.at).format('DD MMM HH:mm')}
                  </Typography.Text>
                </List.Item>
              )
            }
          />
          <Space.Compact style={{ width: '100%', marginTop: 8 }}>
            <Input
              placeholder="Add a comment…"
              value={commentBody}
              onChange={(e) => setCommentBody(e.target.value)}
              onPressEnter={submitComment}
            />
            <Button loading={commenting} disabled={!commentBody.trim()} onClick={submitComment}>
              Comment
            </Button>
          </Space.Compact>
        </>
      )}
    </Drawer>
  );
}
