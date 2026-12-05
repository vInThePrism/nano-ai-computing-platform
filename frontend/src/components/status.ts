import type { TaskStatus } from '../api/client'

export const STATUS_COLOR: Record<TaskStatus, string> = {
  QUEUED: 'gold',
  RUNNING: 'processing',
  COMPLETED: 'success',
  CANCELED: 'default',
  FAILED: 'error',
}

export const STATUS_LABEL: Record<TaskStatus, string> = {
  QUEUED: '排队中',
  RUNNING: '运行中',
  COMPLETED: '已完成',
  CANCELED: '已取消',
  FAILED: '失败',
}

/** Stable colour per task so the same task has the same colour in every GPU slot. */
const PALETTE = ['#1677ff', '#13c2c2', '#722ed1', '#eb2f96', '#fa8c16', '#52c41a', '#2f54eb', '#a0d911']

export function taskColor(taskId: string): string {
  let h = 0
  for (const ch of taskId) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  return PALETTE[h % PALETTE.length]
}
