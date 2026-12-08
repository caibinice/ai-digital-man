export interface ApiError {
  code: string
  message: string
  trace_id?: string
}

let csrfToken = ''

export function setCsrfToken(token: string): void {
  csrfToken = token
}

export function getCsrfToken(): string {
  return csrfToken
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const method = (options.method || 'GET').toUpperCase()
  const headers = new Headers(options.headers || {})

  if (!headers.has('Content-Type') && options.body && typeof options.body === 'string') {
    headers.set('Content-Type', 'application/json')
  }
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method) && csrfToken) {
    headers.set('X-CSRF-Token', csrfToken)
  }

  const resp = await fetch(path, {
    ...options,
    method,
    headers,
    credentials: 'include',
  })

  if (!resp.ok) {
    let errObj: ApiError = { code: `HTTP_${resp.status}`, message: `请求失败 (${resp.status})` }
    try {
      const data = await resp.json()
      if (data?.error) {
        errObj = data.error
      }
    } catch {
      // ignore json parse failure
    }
    throw errObj
  }

  return (await resp.json()) as T
}
