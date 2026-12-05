import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Task = components['schemas']['TaskOut']
export type NodeInfo = components['schemas']['NodeOut']
export type Cluster = components['schemas']['ClusterSummary']
export type TaskCreate = components['schemas']['TaskCreate']
export type TaskStatus = Task['status']

/** Typed client generated from the backend's OpenAPI schema (contract-first). */
export const api = createClient<paths>({ baseUrl: import.meta.env.VITE_API_BASE ?? '' })

/** RFC 9457 problem details returned by the backend on 4xx. */
interface Problem {
  title?: string
  detail?: string
  status?: number
}

export class ApiError extends Error {
  status: number
  constructor(status: number, problem: Problem | undefined) {
    super(problem?.detail ?? problem?.title ?? `HTTP ${status}`)
    this.status = status
  }
}

/** Unwrap an openapi-fetch result, turning problem+json into an ApiError. */
export function unwrap<T>(res: { data?: T; error?: unknown; response: Response }): T {
  if (res.error !== undefined || res.data === undefined) {
    throw new ApiError(res.response.status, res.error as Problem | undefined)
  }
  return res.data
}
