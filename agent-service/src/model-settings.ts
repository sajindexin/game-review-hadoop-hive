import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'

export type SavedModel = { model: string; endpoint: string; api_key: string }

function normalizeEndpoint(value: unknown) {
  if (typeof value !== 'string' || value.length > 2048) throw new Error('请输入有效的 API 端点')
  let url: URL
  try { url = new URL(value.trim()) } catch { throw new Error('请输入有效的 API 端点') }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('API 端点须为 HTTP 或 HTTPS 地址，且不包含账号、密码、查询参数或片段')
  }
  return url.href.replace(/\/+$/, '').replace(/\/chat\/completions$/, '')
}

export async function readSavedModel(directory: string): Promise<SavedModel | null> {
  try {
    return JSON.parse(await readFile(join(directory, 'model-settings.json'), 'utf8')) as SavedModel
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw new Error('无法读取本地模型配置')
  }
}

function startupModel() {
  const custom = Boolean(process.env.PI_MODELS_PATH || (process.env.PI_MODEL_PROVIDER && process.env.PI_MODEL_PROVIDER !== 'project'))
  return {
    model: process.env.PI_MODEL || process.env.GRA_LLM_MODEL || 'deepseek-chat',
    endpoint: custom ? '' : (process.env.GRA_LLM_BASE_URL || 'https://api.deepseek.com/v1').replace(/\/+$/, ''),
    api_key: custom ? '' : process.env.GRA_LLM_API_KEY || process.env.DEEPSEEK_API_KEY || '',
    source: custom ? 'custom' : 'environment',
  }
}

export async function publicModelSettings(directory: string) {
  const saved = await readSavedModel(directory)
  const current = saved ? { ...saved, source: 'saved' } : startupModel()
  return {
    model: current.model,
    endpoint: current.endpoint,
    key_configured: Boolean(current.api_key),
    configured: Boolean(current.api_key) || current.source === 'custom',
    source: current.source,
  }
}

export async function saveModelSettings(directory: string, input: Record<string, unknown>) {
  const model = typeof input.model === 'string' ? input.model.trim() : ''
  if (!model || model.length > 200 || /[\x00-\x1f]/.test(model)) throw new Error('请输入有效的模型名称')
  const endpoint = normalizeEndpoint(input.endpoint)
  if (input.api_key !== undefined && typeof input.api_key !== 'string') throw new Error('请输入有效的 API Key')
  const key = typeof input.api_key === 'string' ? input.api_key.trim() : ''
  if (key.length > 8192 || /[\x00-\x1f]/.test(key)) throw new Error('请输入有效的 API Key')
  const current = await readSavedModel(directory) || startupModel()
  const apiKey = key || (current.endpoint === endpoint ? current.api_key : '')
  if (!apiKey) throw new Error('首次配置或更换 API 端点时，请填写对应的 API Key')

  await mkdir(directory, { recursive: true })
  const temporary = join(directory, `model-settings-${randomUUID()}.tmp`)
  try {
    await writeFile(temporary, JSON.stringify({ model, endpoint, api_key: apiKey }), { encoding: 'utf8', mode: 0o600, flag: 'wx' })
    await rename(temporary, join(directory, 'model-settings.json'))
  } finally {
    await rm(temporary, { force: true })
  }
  return publicModelSettings(directory)
}
