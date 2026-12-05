import { Alert, Card, Layout, Space, Typography } from 'antd'
import { useCluster, useNodes, useTasks } from './api/hooks'
import { ClusterView } from './components/ClusterView'
import { SubmitForm } from './components/SubmitForm'
import { TaskTable } from './components/TaskTable'

export default function App() {
  const tasks = useTasks()
  const nodes = useNodes()
  const cluster = useCluster()
  const maxGpus = Math.max(1, ...(nodes.data ?? []).map((n) => n.capacity))
  const offline = tasks.isError || nodes.isError

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Layout.Header style={{ display: 'flex', alignItems: 'center' }}>
        <Typography.Title level={4} style={{ color: '#fff', margin: 0 }}>
          Nano AI Computing Platform · 迷你智算平台
        </Typography.Title>
      </Layout.Header>
      <Layout.Content style={{ padding: 24, maxWidth: 1280, margin: '0 auto', width: '100%' }}>
        <Space direction="vertical" size="large" style={{ width: '100%' }}>
          {offline && <Alert type="error" showIcon message="无法连接后端 API，正在重试…" />}
          <Card title="集群 GPU 资源">
            <ClusterView nodes={nodes.data} cluster={cluster.data} tasks={tasks.data} />
          </Card>
          <Card title="提交 GPU 任务">
            <SubmitForm maxGpus={maxGpus} />
          </Card>
          <Card title="任务列表">
            <TaskTable tasks={tasks.data} loading={tasks.isLoading} />
          </Card>
        </Space>
      </Layout.Content>
    </Layout>
  )
}
