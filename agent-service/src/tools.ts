import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { defineTool } from '@earendil-works/pi-coding-agent'
import { Type, type Static, type TSchema } from 'typebox'

export type Emit = (event: string, data: unknown) => void
export type ToolResult = Record<string, unknown>

export class DataClient {
  constructor(
    private base = process.env.DATA_SERVICE_URL || 'http://127.0.0.1:8100',
    private token = process.env.DATA_SERVICE_TOKEN || '',
  ) {}

  async request(method: string, path: string, body?: unknown, signal?: AbortSignal, checkStatus = true) {
    const response = await fetch(this.base.replace(/\/$/, '') + path, {
      method,
      headers: { Authorization: `Bearer ${this.token}`, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(180_000)]) : AbortSignal.timeout(180_000),
    })
    if (checkStatus && !response.ok) {
      const error = await response.text()
      throw new Error(`Data service HTTP ${response.status}: ${error.slice(0, 2000)}`)
    }
    return response
  }

  async json(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<ToolResult> {
    return (await this.request(method, path, body, signal)).json() as Promise<ToolResult>
  }
}

const field = Type.String({ minLength: 1 })
const scalar = Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null()])
const fields = Type.Record(Type.String(), scalar)

const guidance = {
  'game-feedback-analysis': 'game-feedback-analysis',
  'report-generation': 'report-generation',
  'data-management': 'data-management',
} as const

export function createTools(client: DataClient, skillDir: string, emit: Emit, onMutation: (result: ToolResult) => Promise<void>) {
  function tool<T extends TSchema>(
    name: string, description: string, parameters: T,
    run: (args: Static<T>, signal?: AbortSignal) => Promise<ToolResult>,
  ) {
    return defineTool({
      name, label: name, description, promptSnippet: description, parameters,
      executionMode: 'sequential',
      async execute(_id, args, signal) {
        const result = await run(args, signal)
        if (result.artifact_id) emit('artifact', result)
        if (result.status === 'confirmation_required') {
          await onMutation(result)
          emit('confirmation', result)
        }
        return { content: [{ type: 'text', text: JSON.stringify(result) }], details: result }
      },
    })
  }
  const get = (path: string, params: Record<string, string>, signal?: AbortSignal) =>
    client.json('GET', path + '?' + new URLSearchParams(params), undefined, signal)
  const post = (path: string, body: unknown, signal?: AbortSignal) => client.json('POST', path, body, signal)
  return [
    tool('list_databases', 'List accessible Hive databases.', Type.Object({}),
      (_args, signal) => client.json('GET', '/hive/databases', undefined, signal)),
    tool('list_tables', 'List tables in a Hive database.', Type.Object({ database: field }),
      (args, signal) => get('/hive/tables', args, signal)),
    tool('describe_table', 'Inspect actual Hive columns and types. Use a database.table name.',
      Type.Object({ table: field }), (args, signal) => get('/hive/schema', args, signal)),
    tool('query_hive', 'Run one read-only Hive SELECT against the current published dataset. Returns the batch ID, actual row count, small preview and a downloadable CSV dataset ID. Compare results from the same batch. Aggregate in Hive; limit detailed rows.',
      Type.Object({ sql: field }), (args, signal) => post('/hive/query', args, signal)),
    tool('list_hdfs', 'List a directory in HDFS.', Type.Object({ path: field }),
      (args, signal) => get('/hdfs/list', args, signal)),
    tool('stat_hdfs', 'Read HDFS file metadata.', Type.Object({ path: field }),
      (args, signal) => get('/hdfs/stat', args, signal)),
    tool('read_hdfs', 'Preview a UTF-8 HDFS file (up to 64 KiB). Query large structured datasets through Hive.',
      Type.Object({ path: field }), (args, signal) => get('/hdfs/read', args, signal)),
    tool('prepare_hive_mutation', 'Prepare a Hive row operation on an approved ACID table. The browser must confirm the exact operation before it is executed.',
      Type.Object({
        action: Type.Union([Type.Literal('insert'), Type.Literal('update'), Type.Literal('delete')]),
        table: field, values: Type.Optional(fields), where: Type.Optional(fields),
      }), (args, signal) => post('/mutations/prepare', { service: 'hive', ...args }, signal)),
    tool('prepare_hdfs_mutation', 'Prepare HDFS mkdir, create/replace UTF-8 file, rename or delete. The browser must confirm before execution.',
      Type.Object({
        action: Type.Union([Type.Literal('mkdir'), Type.Literal('create'), Type.Literal('replace'), Type.Literal('rename'), Type.Literal('delete')]),
        path: field, destination: Type.Optional(Type.String()), text: Type.Optional(Type.String()),
      }), (args, signal) => post('/mutations/prepare', { service: 'hdfs', ...args }, signal)),
    tool('generate_chart', 'Create a PNG bar or line chart from a query dataset. Choose existing x and numeric y column names.',
      Type.Object({ dataset_id: field, title: field, kind: Type.Union([Type.Literal('bar'), Type.Literal('line')]), x: field, y: field }),
      (args, signal) => post('/charts', args, signal)),
    tool('generate_report', 'Create a real HTML, Markdown or Word report using your analysis, source dataset IDs and chart IDs. The resulting artifact is downloadable.',
      Type.Object({
        title: field, format: Type.Union([Type.Literal('html'), Type.Literal('md'), Type.Literal('docx')]),
        sections: Type.Array(Type.Object({ title: field, text: field })),
        dataset_ids: Type.Array(field), chart_ids: Type.Array(field),
      }), (args, signal) => post('/reports', args, signal)),
    tool('export_artifact', 'Return the local file path, copy to a configured local export path, or upload to HDFS. Optionally convert a query dataset to Parquet. Existing files cannot be overwritten.',
      Type.Object({
        artifact_id: field, destination: Type.Union([Type.Literal('local'), Type.Literal('hdfs')]),
        path: Type.Optional(Type.String()), format: Type.Optional(Type.Union([Type.Literal('original'), Type.Literal('parquet')])),
      }), (args, signal) => post('/export', args, signal)),
    tool('load_skill', 'Load project guidance for game analysis, reports or data management.',
      Type.Object({ name: Type.Union([Type.Literal('game-feedback-analysis'), Type.Literal('report-generation'), Type.Literal('data-management')]) }),
      async ({ name }) => ({ content: await readFile(join(skillDir, guidance[name], 'SKILL.md'), 'utf8') })),
  ]
}
