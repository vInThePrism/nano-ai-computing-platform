import { Badge, Card, Col, Empty, Progress, Row, Space, Statistic, Tag, Tooltip, Typography } from 'antd'
import type { Cluster, NodeInfo, Task } from '../api/client'
import { taskColor } from './status'

interface Props {
  nodes: NodeInfo[] | undefined
  cluster: Cluster | undefined
  tasks: Task[] | undefined
}

/** One card per node; each GPU is a slot coloured by the task holding it. */
export function ClusterView({ nodes, cluster, tasks }: Props) {
  const byId = new Map((tasks ?? []).map((t) => [t.id, t]))
  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Row gutter={16}>
        <Col span={6}>
          <Statistic title="GPU 使用" value={cluster?.used_gpus ?? 0} suffix={`/ ${cluster?.total_gpus ?? 0}`} />
        </Col>
        <Col span={6}>
          <Statistic title="运行中" value={cluster?.tasks_by_status.RUNNING ?? 0} />
        </Col>
        <Col span={6}>
          <Statistic title="排队中" value={cluster?.tasks_by_status.QUEUED ?? 0} />
        </Col>
        <Col span={6}>
          <Statistic
            title="调度策略"
            value={cluster ? `${cluster.placement} · ${cluster.queueing}` : '-'}
            valueStyle={{ fontSize: 16 }}
          />
        </Col>
      </Row>
      <Row gutter={16}>
        {(nodes ?? []).map((n) => (
          <Col key={n.name} xs={24} md={12}>
            <Card
              size="small"
              title={
                <Space>
                  <Typography.Text strong>{n.name}</Typography.Text>
                  <Tag>{n.gpu_model}</Tag>
                  {n.reserved_for && (
                    <Tooltip title={`为排队中的大任务 ${byId.get(n.reserved_for)?.name ?? n.reserved_for} 预留，小任务不会回填到这个节点`}>
                      <Tag color="orange">已预留</Tag>
                    </Tooltip>
                  )}
                </Space>
              }
              extra={`${n.used} / ${n.capacity} GPU`}
            >
              <Progress percent={Math.round((n.used / n.capacity) * 100)} showInfo={false} size="small" />
              <div style={{ display: 'flex', gap: 8, marginTop: 12, flexWrap: 'wrap' }}>
                {n.gpus.map((g) => {
                  const t = g.task_id ? byId.get(g.task_id) : undefined
                  return (
                    <Tooltip key={g.index} title={t ? `${t.name}（${t.gpus} 卡）` : '空闲'}>
                      <div
                        data-testid={`gpu-${n.name}-${g.index}`}
                        style={{
                          width: 64,
                          height: 48,
                          borderRadius: 6,
                          border: '1px solid #d9d9d9',
                          background: g.task_id ? taskColor(g.task_id) : '#fafafa',
                          color: g.task_id ? '#fff' : '#bfbfbf',
                          display: 'flex',
                          flexDirection: 'column',
                          alignItems: 'center',
                          justifyContent: 'center',
                          fontSize: 12,
                        }}
                      >
                        <span>GPU {g.index}</span>
                        <span style={{ maxWidth: 58, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {t?.name ?? '空闲'}
                        </span>
                      </div>
                    </Tooltip>
                  )
                })}
              </div>
            </Card>
          </Col>
        ))}
        {nodes?.length === 0 && <Empty description="没有节点" />}
      </Row>
      <Badge status="processing" text="每 2 秒自动刷新" />
    </Space>
  )
}
