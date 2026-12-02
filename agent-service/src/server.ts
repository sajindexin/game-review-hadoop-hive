import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { rename } from 'node:fs/promises'
import { join } from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { openSession, readPending, validId } from './runtime.js'
import { DataClient, type Emit } from './tools.js'

const client = new DataClient()
const active = new Set<string>()

function json(response: ServerResponse, status: number, payload: unknown) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' })
  response.end(JSON.stringify(payload))
}

async function body(request: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of request) {
    size += chunk.length
    if (size > 1_000_000) throw new Error('Request is too large')
    chunks.push(chunk)
  }
  const value = JSON.parse(Buffer.concat(chunks).toString('utf8'))
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Invalid JSON object')
  return value
}

async function stream(request: IncomingMessage, response: ServerResponse) {
  const input = await body(request)
  const id = input.session_id
  const question = input.question
  if (!validId(id) || typeof question !== 'string' || !question.trim() || question.length > 16000) {
    return json(response, 400, { error: 'Invalid session ID or question' })
  }
  if (active.has(id)) return json(response, 409, { error: '此会话正在执行任务' })
  active.add(id)
  response.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache', Connection: 'keep-alive', 'X-Accel-Buffering': 'no',
  })
  response.flushHeaders()
  const emit: Emit = (event, data) => {
    if (!response.destroyed) response.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
  }
  const interval = setInterval(() => emit('heartbeat', {}), 10000)
  let opened: Awaited<ReturnType<typeof openSession>> | undefined
  let unsubscribe: (() => void) | undefined
  const disconnect = () => { if (opened) void opened.session.abort().catch(console.error) }
  response.on('close', disconnect)
  try {
    emit('status', { message: '正在启动 Pi Agent' })
    opened = await openSession(id, client, emit)
    if (response.destroyed) return
    const { session } = opened
    unsubscribe = session.subscribe(event => {
      switch (event.type) {
        case 'message_update':
          if (event.assistantMessageEvent.type === 'text_delta') emit('text', { delta: event.assistantMessageEvent.delta })
          break
        case 'tool_execution_start':
          emit('tool', { id: event.toolCallId, name: event.toolName, status: 'running' })
          break
        case 'tool_execution_end':
          emit('tool', { id: event.toolCallId, name: event.toolName, status: event.isError ? 'error' : 'completed' })
          break
      }
    })
    const context = JSON.stringify({
      appid: typeof input.appid === 'string' || typeof input.appid === 'number' ? input.appid : '',
      patch_id: typeof input.patch_id === 'string' ? input.patch_id : '',
    })
    await session.sendUserMessage(`网页上下文（用户可提出跨版本问题）：${context}\n\n用户问题：${question}`)
    const last = session.messages.findLast(message => message.role === 'assistant')
    if (last?.role === 'assistant' && (last.stopReason === 'error' || last.stopReason === 'aborted')) {
      throw new Error(last.errorMessage || '模型执行中断')
    }
    emit('done', { session_id: id })
  } catch (error) {
    emit('error', { message: error instanceof Error ? error.message : String(error) })
  } finally {
    clearInterval(interval)
    response.off('close', disconnect)
    unsubscribe?.()
    opened?.session.dispose()
    active.delete(id)
    response.end()
  }
}

async function confirm(request: IncomingMessage, response: ServerResponse) {
  const input = await body(request)
  const id = input.session_id
  const operationId = input.operation_id
  if (!validId(id) || !validId(operationId) || typeof input.approved !== 'boolean') {
    return json(response, 400, { error: 'Invalid confirmation request' })
  }
  if (active.has(id)) return json(response, 409, { error: '此会话正在执行任务' })
  active.add(id)
  let opened: Awaited<ReturnType<typeof openSession>> | undefined
  try {
    const { directory } = await readPending(id, operationId)
    opened = await openSession(id, client, () => {})
    await rename(join(directory, `pending-${operationId}.json`), join(directory, `resolved-${operationId}.json`))
    let result
    try {
      result = input.approved
        ? await client.json('POST', `/mutations/${operationId}/commit`)
        : { status: 'cancelled', operation_id: operationId }
    } catch (error) {
      result = { status: 'failed_or_unknown', message: error instanceof Error ? error.message : String(error) }
    }
    await opened.session.sendCustomMessage({
      customType: 'mutation-receipt', display: true,
      content: '用户确认处理结果：' + JSON.stringify(result),
      details: result,
    })
    json(response, 200, result)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return json(response, 409, { error: '操作不存在或已处理' })
    }
    throw error
  } finally {
    opened?.session.dispose()
    active.delete(id)
  }
}

export const server = createServer(async (request, response) => {
  try {
    const path = new URL(request.url || '/', 'http://localhost').pathname
    if (request.method === 'GET' && path === '/api/agent/health') {
      return json(response, 200, { status: 'ok', runtime: 'pi' })
    }
    if (request.method === 'POST' && path === '/api/agent/stream') return await stream(request, response)
    if (request.method === 'POST' && path === '/api/agent/confirm') return await confirm(request, response)
    const reportRoute = path.match(/^\/api\/agent(\/reports(?:\/([0-9a-f-]{36})(?:\/(update|delete|export))?)?)$/)
    if (reportRoute && (!reportRoute[2] || validId(reportRoute[2]))) {
      const method = reportRoute[3] ? 'POST' : 'GET'
      if (request.method !== method) return json(response, 405, { error: 'Method not allowed' })
      const input = method === 'POST' ? await body(request) : undefined
      const upstream = await client.request(method, reportRoute[1], input, undefined, false)
      return json(response, upstream.status, await upstream.json())
    }
    if (request.method === 'GET' && path.startsWith('/api/agent/artifacts/')) {
      const id = path.split('/').at(-1)
      if (!validId(id)) return json(response, 400, { error: 'Invalid artifact ID' })
      const upstream = await client.request('GET', `/artifacts/${id}`, undefined, undefined, false)
      if (!upstream.ok) return json(response, upstream.status, await upstream.json())
      response.writeHead(200, {
        'Content-Type': upstream.headers.get('content-type') || 'application/octet-stream',
        'Content-Disposition': upstream.headers.get('content-disposition') || 'attachment',
      })
      if (upstream.body) await pipeline(
        Readable.fromWeb(upstream.body as unknown as import('node:stream/web').ReadableStream), response,
      )
      else response.end()
      return
    }
    json(response, 404, { error: 'Not found' })
  } catch (error) {
    console.error(error)
    if (!response.headersSent) json(response, 400, { error: error instanceof Error ? error.message : String(error) })
    else response.end()
  }
})

if (!process.env.AGENT_TEST_MODE) {
  if (!process.env.DATA_SERVICE_TOKEN) throw new Error('Set DATA_SERVICE_TOKEN before starting the Agent')
  const port = Number(process.env.AGENT_PORT || 8101)
  server.listen(port, '127.0.0.1', () => console.log(`Pi Agent: http://127.0.0.1:${port}`))
}
