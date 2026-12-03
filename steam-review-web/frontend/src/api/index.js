/* 数据接口封装
 *
 * 页面数据全部来自 GET /api/*（见 backend/routes.py）。
 * 开发时由 vite.config.js 的 proxy 转发到 8077；构建后与后端同源，直接请求。
 */

const API_BASE = import.meta.env.VITE_API_BASE || ''

class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function getJson(path) {
  let res
  try {
    res = await fetch(API_BASE + path, {
      headers: { Accept: 'application/json' },
      // 交给浏览器带 If-None-Match 做协商缓存；后端回 304 时走本地缓存
      cache: 'no-cache',
    })
  } catch (e) {
    throw new ApiError('网络请求失败，请确认后端已启动', 0)
  }

  if (!res.ok) {
    // 后端统一返回 { error: { code, message } }
    let detail = ''
    try {
      const body = await res.json()
      detail = body?.error?.message || ''
    } catch (e) {
      /* 响应不是 JSON，用状态码兜底 */
    }
    throw new ApiError(detail || `接口返回 ${res.status}`, res.status)
  }
  return res.json()
}

/* ------------------------------------------------------------ 数据接口 */

export const loadMeta = () => getJson('/api/meta')

export const loadIndex = () => getJson('/api/index')

export const loadPatch = (patchId) => getJson('/api/patch/' + encodeURIComponent(patchId))

export const loadVersionPage = (patchId) => getJson('/api/versions/' + encodeURIComponent(patchId) + '/page')

export const loadReviews = (patchId, params) =>
  getJson('/api/versions/' + encodeURIComponent(patchId) + '/reviews?' + new URLSearchParams(params))

export const loadNlpTopics = () => getJson('/api/nlp/topics')

export const loadNlpItems = () => getJson('/api/nlp/items')

export const loadNlpOverview = () => getJson('/api/nlp/overview')

/* 已复核引文：传 patchId 只取该版本（约 31 KB），不传则全量（约 400 KB）。
   这份数据缺失不该让整页失败，调用方拿到空数组即可。 */
export const loadVerified = async (patchId) => {
  const path = patchId
    ? '/api/verified?patch_id=' + encodeURIComponent(patchId)
    : '/api/verified'
  try {
    return await getJson(path)
  } catch (e) {
    return []
  }
}

/* ------------------------------------------------------------ 问答接口 */

export const piHealth = () => getJson('/api/agent/health')

export const loadPiModelConfig = () => getJson('/api/agent/model-config')

async function piPost(path, payload, signal) {
  const res = await fetch(API_BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(body.error || 'Agent 请求失败', res.status)
  }
  return res
}

export async function streamPiAgent(payload, onEvent, signal) {
  const res = await piPost('/api/agent/stream', payload, signal)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let finished = false
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      let end
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, end)
        buffer = buffer.slice(end + 2)
        const lines = frame.split('\n')
        const event = lines.find(line => line.startsWith('event: '))?.slice(7)
        const data = lines.find(line => line.startsWith('data: '))?.slice(6)
        if (event && data) {
          onEvent(event, JSON.parse(data))
          if (event === 'done' || event === 'error') finished = true
        }
      }
      if (done) break
    }
    if (!finished) throw new ApiError('Agent 连接提前结束', 0)
  } finally {
    reader.releaseLock()
  }
}

export const confirmPiOperation = async payload =>
  (await piPost('/api/agent/confirm', payload)).json()

export const savePiModelConfig = async payload =>
  (await piPost('/api/agent/model-config', payload)).json()

export const piArtifactUrl = id => API_BASE + '/api/agent/artifacts/' + encodeURIComponent(id)

async function reportRequest(path = '', payload) {
  const response = await fetch(API_BASE + '/api/agent/reports' + path, payload === undefined
    ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
  const result = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = result.detail || result.error
    throw new ApiError(typeof detail === 'string' ? detail : `报告请求失败（${response.status}）`, response.status)
  }
  return result
}

export const loadReports = () => reportRequest()
export const loadReport = id => reportRequest('/' + encodeURIComponent(id))
export const saveReport = (id, payload) => reportRequest('/' + encodeURIComponent(id) + '/update', payload)
export const deleteReport = id => reportRequest('/' + encodeURIComponent(id) + '/delete', {})
export const exportReport = (id, payload) => reportRequest('/' + encodeURIComponent(id) + '/export', payload)

export { ApiError }
