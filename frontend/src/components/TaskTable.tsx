import { Button, Popconfirm, Space, Table, Tag, Tooltip, Typography, App as AntApp } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs from 'dayjs'
import type { Task, TaskStatus } from '../api/client'
import { useTaskAction } from '../api/hooks'
import { STATUS_COLOR, STATUS_LABEL, taskColor } from './status'

const STATUSES: TaskStatus[] = ['QUEUED', 'RUNNING', 'COMPLETED', 'CANCELED', 'FAILED']

function fmt(ts: number | null | undefined) {
  return ts ? dayjs.unix(ts).format('HH:mm:ss') : '-'
}

export function TaskTable({ tasks, loading }: { tasks: Task[] | undefined; loading: boolean }) {
  const complete = useTaskAction('complete')
  const cancel = useTaskAction('cancel')
  const { message } = AntApp.useApp()

  const run = (m: typeof complete, t: Task, verb: string) =>
    m.mutate(t.id, {
      onSuccess: () => message.success(`已${verb} ${t.name}，GPU 已释放并重新调度`),
      // e.g. 409 when the task already finished (someone else clicked first)
      onError: (e) => message.error(`${verb}失败：${e.message}`),
    })

  const columns: ColumnsType<Task> = [
    {
      title: '任务',
      dataIndex: 'name',
      render: (name: string, t) => (
        <Space direction="vertical" size={0}>
          <Space>
            <span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: 2, background: taskColor(t.id) }} />
            <Typography.Text strong>{name}</Typography.Text>
          </Space>
          <Typography.Text type="secondary" copyable={{ text: t.id }} style={{ fontSize: 12 }}>
            {t.id}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      filters: STATUSES.map((s) => ({ text: STATUS_LABEL[s], value: s })),
      onFilter: (v, t) => t.status === v,
      render: (s: TaskStatus, t) => (
        <Space direction="vertical" size={0}>
          <Tag color={STATUS_COLOR[s]}>{STATUS_LABEL[s]}</Tag>
          {s === 'QUEUED' && t.queue_position != null && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              队列第 {t.queue_position} 位
            </Typography.Text>
          )}
        </Space>
      ),
    },
    { title: 'GPU', dataIndex: 'gpus', sorter: (a, b) => a.gpus - b.gpus, width: 70 },
    { title: '优先级', dataIndex: 'priority', sorter: (a, b) => a.priority - b.priority, width: 80 },
    {
      title: '节点 / 卡号',
      render: (_, t) => (t.node ? `${t.node} [${t.gpu_ids.join(', ')}]` : '-'),
    },
    {
      title: '排队原因',
      dataIndex: 'reason',
      ellipsis: { showTitle: false },
      render: (r: string | null) =>
        r ? (
          <Tooltip title={r}>
            <Typography.Text type="warning">{r}</Typography.Text>
          </Tooltip>
        ) : (
          '-'
        ),
    },
    {
      title: '提交 / 开始 / 结束',
      render: (_, t) => `${fmt(t.created_at)} / ${fmt(t.started_at)} / ${fmt(t.finished_at)}`,
      sorter: (a, b) => a.created_at - b.created_at,
      defaultSortOrder: 'descend',
    },
    {
      title: '操作',
      fixed: 'right',
      render: (_, t) => (
        <Space>
          <Button size="small" disabled={t.status !== 'RUNNING'} onClick={() => run(complete, t, '完成')}>
            完成
          </Button>
          <Popconfirm
            title={`取消任务 ${t.name}？`}
            disabled={t.status !== 'QUEUED' && t.status !== 'RUNNING'}
            onConfirm={() => run(cancel, t, '取消')}
          >
            <Button size="small" danger disabled={t.status !== 'QUEUED' && t.status !== 'RUNNING'}>
              取消
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <Table<Task>
      rowKey="id"
      size="middle"
      loading={loading}
      dataSource={tasks}
      columns={columns}
      pagination={{ pageSize: 10, hideOnSinglePage: true }}
      scroll={{ x: 1000 }}
    />
  )
}
