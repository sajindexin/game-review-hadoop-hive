import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer, type Server, type IncomingMessage } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'

async function listen(server: Server) {
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('No test address')
  return `http://127.0.0.1:${address.port}`
}

async function readJson(request: IncomingMessage) {
  const chunks = []
  for await (const chunk of request) chunks.push(chunk)
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

test('real Pi SDK streams tools, stores session context and confirms a mutation once', async () => {
  const root = await mkdtemp(join(tmpdir(), 'game-review-agent-test-'))
  const sessionId = randomUUID()
  const artifactId = randomUUID()
  const operationId = randomUUID()
  const dataToken = 'local-data-token-for-test'
  const modelKey = 'local-model-key-for-test'
  const calls: string[] = []
  const modelCalls: { model: string; authorization?: string }[] = []
  let priorQuestionRestored = false
  const data = createServer(async (req, res) => {
    calls.push(req.url || '')
    res.setHeader('Content-Type', 'application/json')
    if (req.url === '/hive/query') {
      const { sql } = await readJson(req)
      if (sql === 'SELECT mock_failure') {
        res.statusCode = 400
        res.end(JSON.stringify({ detail: `Mock query failed ${dataToken}` }))
      } else res.end(JSON.stringify({
        artifact_id: artifactId, filename: 'query.csv', kind: 'dataset', row_count: 2,
        preview: [{ appid: 730, n: 50 }, { appid: 4000, n: 40 }],
      }))
    }
    else if (req.url?.startsWith('/hdfs/read?')) res.end(JSON.stringify({ text: 'x'.repeat(21_000) }))
    else if (req.url === '/reports') res.end(JSON.stringify({ artifact_id: randomUUID(), filename: 'report.html', kind: 'report' }))
    else if (req.url === '/mutations/prepare') res.end(JSON.stringify({
      status: 'confirmation_required', operation_id: operationId, operation: await readJson(req),
    }))
    else if (req.url === `/mutations/${operationId}/commit`) res.end(JSON.stringify({ status: 'completed' }))
    else { res.statusCode = 404; res.end('{}') }
  })
  const model = createServer(async (req, res) => {
    const input = await readJson(req)
    modelCalls.push({ model: input.model, authorization: req.headers.authorization })
    const toolNames = input.tools.map((tool: { function: { name: string } }) => tool.function.name)
    assert.ok(toolNames.includes('query_hive'))
    assert.ok(!toolNames.includes('bash'))
    const messages: { role: string; content: unknown }[] = input.messages
    const lastUser = messages.findLastIndex(message => message.role === 'user')
    const userContent = JSON.stringify(messages[lastUser].content)
    const toolResults = messages.slice(lastUser + 1).filter(message => message.role === 'tool')
    let name = ''
    let args: unknown = {}
    if (userContent.includes('生成报告')) {
      if (toolResults.length === 0) {
        name = 'query_hive'
        args = { sql: 'SELECT appid, COUNT(*) AS n FROM game_reviews.reviews_v1 GROUP BY appid' }
      } else if (toolResults.length === 1) {
        name = 'generate_report'
        args = { title: '统计报告', format: 'html', sections: [{ title: '结果', text: '90' }], dataset_ids: [artifactId], chart_ids: [] }
      }
    } else if (userContent.includes('创建目录') && toolResults.length === 0) {
      priorQuestionRestored = messages.slice(0, lastUser).some(message =>
        message.role === 'user' && JSON.stringify(message.content).includes('生成报告'),
      )
      name = 'prepare_hdfs_mutation'
      args = { action: 'mkdir', path: '/datasets/agent/test' }
    } else if (userContent.includes('查询失败测试') && toolResults.length === 0) {
      name = 'query_hive'
      args = { sql: 'SELECT mock_failure' }
    } else if (userContent.includes('读取长文件') && toolResults.length === 0) {
      name = 'read_hdfs'
      args = { path: '/datasets/agent/temporary/long.txt' }
    }
    const id = 'chatcmpl-test'
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    function send(delta: unknown, finish: string | null = null) {
      res.write('data: ' + JSON.stringify({
        id, object: 'chat.completion.chunk', created: 1, model: 'test-model',
        choices: [{ index: 0, delta, finish_reason: finish }],
      }) + '\n\n')
    }
    send({ role: 'assistant' })
    if (name) {
      send({ tool_calls: [{ index: 0, id: 'call_' + randomUUID().replaceAll('-', ''), type: 'function',
        function: { name, arguments: JSON.stringify(args) } }] })
      send({}, 'tool_calls')
    } else {
      send({ content: '已根据工具返回的结果处理。' })
      send({}, 'stop')
    }
    res.end('data: [DONE]\n\n')
  })
  const dataUrl = await listen(data)
  const modelUrl = await listen(model)
  process.env.AGENT_TEST_MODE = '1'
  process.env.AGENT_RUNTIME_DIR = root
  process.env.DATA_SERVICE_URL = dataUrl
  process.env.DATA_SERVICE_TOKEN = dataToken
  process.env.GRA_LLM_API_KEY = modelKey
  process.env.GRA_LLM_BASE_URL = modelUrl + '/v1'
  process.env.GRA_LLM_MODEL = 'test-model'
  const { server } = await import('../src/server.js')
  const base = await listen(server)
  try {
    async function prompt(question: string) {
      const result = await fetch(base + '/api/agent/stream', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, question }),
      })
      assert.equal(result.status, 200)
      const stream = await result.text()
      assert.ok(stream.includes('event: done'), stream)
      assert.ok(!stream.includes('event: error'), stream)
      return stream
    }
    const report = await prompt('生成报告')
    assert.ok(report.includes('query_hive'), report)
    assert.ok(report.includes('generate_report'), report)
    assert.equal(calls.filter(call => call === '/hive/query').length, 1)
    assert.equal(calls.filter(call => call === '/reports').length, 1)
    const toolEvents = (stream: string) => stream.split('\n\n')
      .filter(frame => frame.startsWith('event: tool\n'))
      .map(frame => JSON.parse(frame.split('\ndata: ')[1]))
    const events = toolEvents(report)
    const queryStart = events.find(event => event.name === 'query_hive' && event.status === 'running')
    const queryEnd = events.find(event => event.id === queryStart.id && event.status === 'completed')
    assert.equal(queryStart.parameters.text, 'SELECT appid, COUNT(*) AS n FROM game_reviews.reviews_v1 GROUP BY appid')
    assert.equal(queryStart.parameters.truncated, false)
    assert.equal(JSON.parse(queryEnd.result.text).row_count, 2)
    assert.equal(JSON.parse(queryEnd.result.text).preview[0].appid, 730)
    assert.ok(queryEnd.duration_ms >= 0)
    const reportStart = events.find(event => event.name === 'generate_report' && event.status === 'running')
    assert.equal(JSON.parse(reportStart.parameters.text).title, '统计报告')
    const pending = await prompt('创建目录')
    assert.ok(pending.includes('event: confirmation'), pending)
    assert.ok(priorQuestionRestored)
    assert.ok(!calls.some(call => call.endsWith('/commit')))
    const confirmation = { session_id: sessionId, operation_id: operationId, approved: true }
    const confirm = () => fetch(base + '/api/agent/confirm', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(confirmation),
    })
    assert.equal((await (await confirm()).json()).status, 'completed')
    assert.notEqual((await confirm()).status, 200)
    assert.equal(calls.filter(call => call.endsWith('/commit')).length, 1)
    const failed = await prompt('查询失败测试')
    const failedTool = toolEvents(failed).find(event => event.status === 'error')
    assert.match(failedTool.result.text, /Mock query failed/)
    assert.ok(!failedTool.result.text.includes(dataToken))
    const long = toolEvents(await prompt('读取长文件')).find(event => event.name === 'read_hdfs' && event.status === 'completed')
    assert.equal(long.result.truncated, true)
    assert.equal(long.result.text.length, 20_000)

    const configUrl = base + '/api/agent/model-config'
    const startup = await (await fetch(configUrl)).json()
    assert.equal(startup.model, 'test-model')
    assert.equal(startup.key_configured, true)
    assert.equal(startup.source, 'environment')
    assert.ok(!('api_key' in startup))
    const save = (payload: unknown) => fetch(configUrl, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    })
    const updated = await save({ model: 'updated-model', endpoint: modelUrl + '/v1/chat/completions', api_key: 'mock-ui-key' })
    assert.equal(updated.status, 200)
    const config = await updated.json()
    assert.equal(config.endpoint, modelUrl + '/v1')
    assert.equal(config.source, 'saved')
    assert.ok(!JSON.stringify(config).includes('mock-ui-key'))
    await prompt('使用新模型回答')
    assert.equal(modelCalls.at(-1)?.model, 'updated-model')
    assert.equal(modelCalls.at(-1)?.authorization, 'Bearer mock-ui-key')
    assert.equal((await save({ model: 'another-model', endpoint: modelUrl + '/v1/' })).status, 200)
    await prompt('继续回答')
    assert.equal(modelCalls.at(-1)?.model, 'another-model')
    assert.equal(modelCalls.at(-1)?.authorization, 'Bearer mock-ui-key')
    assert.equal((await save({ model: 'another-model', endpoint: 'http://127.0.0.1:1/v1' })).status, 400)
    assert.equal((await save({ model: 'another-model', endpoint: 'file:///invalid', api_key: 'mock-ui-key' })).status, 400)
    const persisted = JSON.parse(await readFile(join(root, 'model-settings.json'), 'utf8'))
    assert.equal(persisted.model, 'another-model')
    assert.equal(persisted.api_key, 'mock-ui-key')
    const current = await (await fetch(configUrl)).json()
    assert.equal(current.model, 'another-model')
    assert.ok(!('api_key' in current))
  } finally {
    for (const item of [server, data, model]) {
      item.closeAllConnections()
      await new Promise<void>(resolve => item.close(() => resolve()))
    }
    await rm(root, { recursive: true, force: true })
  }
})
