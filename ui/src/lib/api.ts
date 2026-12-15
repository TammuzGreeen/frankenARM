export class ApiError extends Error {}

export async function api<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {}
  const response = await fetch(path, {
    cache: 'no-store',
    ...rest,
    ...(json !== undefined ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(json) } : {}),
  })
  let data: unknown = null
  try { data = await response.json() } catch { /* non-JSON body */ }
  if (!response.ok) {
    const message = (data as { error?: string } | null)?.error
    throw new ApiError(message ?? `HTTP ${response.status}`)
  }
  return data as T
}
