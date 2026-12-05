import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type TaskCreate } from './client'

// Polling keeps the UI in sync with state changes made by the scheduler itself
// (a queued task starting, the simulated executor finishing a task). See ADR-0005
// for why polling was chosen over SSE / WebSocket.
const REFRESH_MS = 2000

export function useTasks() {
  return useQuery({
    queryKey: ['tasks'],
    queryFn: async () => unwrap(await api.GET('/api/v1/tasks')),
    refetchInterval: REFRESH_MS,
  })
}

export function useNodes() {
  return useQuery({
    queryKey: ['nodes'],
    queryFn: async () => unwrap(await api.GET('/api/v1/nodes')),
    refetchInterval: REFRESH_MS,
  })
}

export function useCluster() {
  return useQuery({
    queryKey: ['cluster'],
    queryFn: async () => unwrap(await api.GET('/api/v1/cluster')),
    refetchInterval: REFRESH_MS,
  })
}

function useInvalidateAll() {
  const qc = useQueryClient()
  return () => qc.invalidateQueries()
}

export function useSubmitTask() {
  const invalidate = useInvalidateAll()
  return useMutation({
    mutationFn: async (body: TaskCreate) => unwrap(await api.POST('/api/v1/tasks', { body })),
    onSettled: invalidate,
  })
}

export function useTaskAction(action: 'complete' | 'cancel') {
  const invalidate = useInvalidateAll()
  return useMutation({
    mutationFn: async (taskId: string) => {
      const init = { params: { path: { task_id: taskId } } }
      return unwrap(
        action === 'complete'
          ? await api.POST('/api/v1/tasks/{task_id}/complete', init)
          : await api.POST('/api/v1/tasks/{task_id}/cancel', init),
      )
    },
    onSettled: invalidate,
  })
}
