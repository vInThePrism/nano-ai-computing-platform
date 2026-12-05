import { Button, Form, Input, InputNumber, Space, App as AntApp } from 'antd'
import type { TaskCreate } from '../api/client'
import { useSubmitTask } from '../api/hooks'
import { STATUS_LABEL } from './status'

interface Props {
  maxGpus: number
}

export function SubmitForm({ maxGpus }: Props) {
  const [form] = Form.useForm<TaskCreate>()
  const submit = useSubmitTask()
  const { message } = AntApp.useApp()

  const onFinish = (values: TaskCreate) => {
    submit.mutate(
      { ...values, duration_s: values.duration_s || null },
      {
        onSuccess: (t) => {
          const where = t.node ? `，分配到 ${t.node} GPU [${t.gpu_ids.join(', ')}]` : `，${t.reason ?? ''}`
          const fn = t.status === 'QUEUED' ? message.warning : message.success
          fn(`任务 ${t.name} ${STATUS_LABEL[t.status]}${where}`)
          form.resetFields(['name'])
        },
        // Server-side validation is the source of truth; show its message verbatim.
        onError: (e) => message.error(`提交失败：${e.message}`),
      },
    )
  }

  return (
    <Form
      form={form}
      layout="inline"
      onFinish={onFinish}
      initialValues={{ gpus: 1, priority: 0 }}
      style={{ rowGap: 12 }}
    >
      <Form.Item name="name" label="任务名" rules={[{ required: true, whitespace: true, message: '请输入任务名' }, { max: 63 }]}>
        <Input placeholder="例如 llama-sft" style={{ width: 180 }} />
      </Form.Item>
      <Form.Item
        name="gpus"
        label="GPU 数"
        rules={[
          { required: true, message: '请输入 GPU 数' },
          { type: 'integer', min: 1, max: maxGpus, message: `须为 1 到 ${maxGpus} 的整数（单节点最多 ${maxGpus} 卡）` },
        ]}
      >
        <InputNumber precision={0} style={{ width: 90 }} />
      </Form.Item>
      <Form.Item name="priority" label="优先级" tooltip="数值越大越优先；同优先级按提交顺序">
        <InputNumber min={0} max={100} precision={0} style={{ width: 80 }} />
      </Form.Item>
      <Form.Item name="duration_s" label="模拟时长(秒)" tooltip="留空表示一直运行，直到手动完成">
        <InputNumber min={1} max={86400} precision={0} placeholder="手动" style={{ width: 100 }} />
      </Form.Item>
      <Form.Item>
        <Space>
          <Button type="primary" htmlType="submit" loading={submit.isPending}>
            提交任务
          </Button>
        </Space>
      </Form.Item>
    </Form>
  )
}
