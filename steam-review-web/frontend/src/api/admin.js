const base = '/api/admin'
const sessionKey = 'steam-review.admin-session'

export function setSession(token) {
  if (token) sessionStorage.setItem(sessionKey, token)
  else sessionStorage.removeItem(sessionKey)
}

function headers() {
  const token = sessionStorage.getItem(sessionKey)
  return token ? { Authorization: 'Bearer ' + token } : {}
}

function errorFor(status, data) {
  const error = new Error(data?.error?.message || '请求未完成，请检查服务连接')
  error.status = status
  if (status === 401) setSession('')
  return error
}

export async function adminRequest(path, method = 'GET', body, extraHeaders = {}) {
  const options = { method, headers: { ...headers(), ...extraHeaders }, cache: 'no-store' }
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(body)
  }
  let response
  try { response = await fetch(base + path, options) }
  catch { throw errorFor(0, { error: { message: '无法连接管理员服务，请检查连接后重试。' } }) }
  const data = await response.json().catch(() => null)
  if (!response.ok) throw errorFor(response.status, data)
  if (data === null) throw errorFor(502, { error: { message: '管理员服务没有返回有效数据，请刷新后重试。' } })
  return data
}

export function sendBatch(id, files, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', base + '/imports/' + id)
    for (const [key, value] of Object.entries(headers())) xhr.setRequestHeader(key, value)
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('X-Import-Files', JSON.stringify(files.map(({ name, size }) => ({ name, size }))))
    xhr.responseType = 'json'
    xhr.upload.onprogress = event => onProgress(event.loaded)
    xhr.onerror = () => reject(errorFor(0, { error: { message: '文件传输中断，请在连接恢复后重试本批次。' } }))
    xhr.onabort = () => reject(errorFor(0))
    xhr.onload = () => {
      if (xhr.status === 201) resolve(xhr.response)
      else reject(errorFor(xhr.status, xhr.response))
    }
    xhr.send(new Blob(files))
  })
}

export function batchId() {
  const date = new Date()
  const stamp = [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0')].join('')
  const random = Array.from(crypto.getRandomValues(new Uint8Array(8)), n => n.toString(16).padStart(2, '0')).join('')
  return stamp + '-' + random
}
