<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import SubNav from '../components/SubNav.vue'
import GameArtwork from '../components/GameArtwork.vue'
import MarkdownMessage from '../components/MarkdownMessage.vue'
import ModelSettings from '../components/ModelSettings.vue'
import { confirmPiOperation, loadIndex, loadPiModelConfig, piArtifactUrl, piHealth, streamPiAgent } from '../api'

const route = useRoute()
const router = useRouter()
const index = ref(null)
const available = ref(null)
const modelConfig = ref(null)
const showModelConfig = ref(false)
const modelReady = computed(() => Boolean(modelConfig.value?.configured))
const busy = ref(false)
const agentStatus = computed(() => {
  if (available.value === null) return { text: '正在检查 Agent 服务', color: '#8396a6' }
  if (available.value === false) return { text: 'Agent 服务未连接', color: '#e16d6d' }
  if (!modelReady.value) return { text: '未配置模型', color: '#d79964' }
  if (busy.value) return { text: `正在执行任务 · ${modelConfig.value.model}`, color: '#66b7ed' }
  return { text: `Agent 已连接 · ${modelConfig.value.model}`, color: '#a4d007' }
})
const streaming = ref(false)
const input = ref('')
const chatBody = ref(null)
const storageKey = 'game-review-pi-session'
let saved = {}
try { saved = JSON.parse(sessionStorage.getItem(storageKey) || '{}') } catch { /* start a new session */ }
const sessionId = ref(saved.sessionId || crypto.randomUUID())
const messages = ref(Array.isArray(saved.messages) ? saved.messages : [])
let controller

const navItems = [
  { label: '商店', to: '/' },
  { label: '版本更新', to: { path: '/', hash: '#patches' } },
  { label: 'Agent 问答', active: true },
]
const patchId = computed(() => typeof route.query.patch === 'string' ? route.query.patch : '')
const current = computed(() => {
  for (const game of index.value?.games || []) {
    const patch = game.patches.find(item => item.patch_id === patchId.value)
    if (patch) return { game, patch }
  }
  return null
})
const suggestions = computed(() => [
  '统计 12 款游戏的评测数量和推荐率。',
  current.value ? '分析当前版本更新前后的反馈变化。' : '比较各游戏的更新前后反馈变化。',
  '找出负面反馈增加最多的主题，给出评测原文。',
  '生成一份游戏反馈分析报告，导出为 Word。',
  '列出 HDFS 中的 Agent 工作目录。',
])

const toolLabels = {
  list_databases: '发现数据库', list_tables: '查看数据表', describe_table: '查看表结构',
  query_hive: '查询 Hive', list_hdfs: '浏览 HDFS', stat_hdfs: '查看文件信息',
  read_hdfs: '读取 HDFS 文件', prepare_hive_mutation: '准备记录修改',
  prepare_hdfs_mutation: '准备文件操作', generate_chart: '生成图表',
  generate_report: '生成报告', export_artifact: '导出文件', load_skill: '加载分析方法',
}

function persist() {
  try { sessionStorage.setItem(storageKey, JSON.stringify({ sessionId: sessionId.value, messages: messages.value })) } catch { /* storage quota */ }
}

async function scroll() {
  await nextTick()
  if (chatBody.value) chatBody.value.scrollTop = chatBody.value.scrollHeight
}

async function checkHealth() {
  available.value = null
  try {
    await piHealth()
    modelConfig.value = await loadPiModelConfig()
    available.value = true
    if (!modelReady.value) showModelConfig.value = true
  } catch { available.value = false }
}

function modelSaved(config) {
  modelConfig.value = config
  showModelConfig.value = false
}

function newSession() {
  if (busy.value) return
  sessionId.value = crypto.randomUUID()
  messages.value = []
  persist()
}

async function ask(question) {
  const text = (question || '').trim()
  if (!text || busy.value) return
  if (!modelReady.value || showModelConfig.value) {
    input.value = text
    showModelConfig.value = true
    return
  }
  busy.value = true
  streaming.value = true
  input.value = ''
  messages.value.push({ id: crypto.randomUUID(), role: 'user', text })
  messages.value.push({ id: crypto.randomUUID(), role: 'bot', text: '', tools: [], artifacts: [], confirmations: [], status: '正在连接 Agent…' })
  const message = messages.value[messages.value.length - 1]
  controller = new AbortController()
  scroll()
  try {
    await streamPiAgent({
      session_id: sessionId.value, question: text,
      patch_id: patchId.value, appid: current.value?.game?.appid || '',
    }, (event, data) => {
      if (event === 'text') message.text += data.delta
      if (event === 'status') message.status = data.message
      if (event === 'tool') {
        const existing = message.tools.find(item => item.id === data.id)
        if (existing) Object.assign(existing, data)
        else message.tools.push(data)
        message.status = ''
      }
      if (event === 'artifact' && !message.artifacts.some(item => item.artifact_id === data.artifact_id)) {
        message.artifacts.push(data)
      }
      if (event === 'confirmation') message.confirmations.push({ ...data, state: 'pending' })
      if (event === 'error') message.error = data.message
      if (event === 'done') message.status = ''
      scroll()
    }, controller.signal)
    available.value = true
  } catch (error) {
    message.error = error.name === 'AbortError' ? '用户已停止本次任务。' : error.message
  } finally {
    message.status = ''
    busy.value = false
    streaming.value = false
    controller = null
    persist()
  }
}

async function decide(operation, approved) {
  if (busy.value || operation.state !== 'pending') return
  busy.value = true
  operation.state = 'submitting'
  try {
    const result = await confirmPiOperation({
      session_id: sessionId.value, operation_id: operation.operation_id, approved,
    })
    operation.state = result.status
    operation.receipt = result
  } catch (error) {
    operation.state = 'failed_or_unknown'
    operation.receipt = { message: error.message }
  } finally {
    busy.value = false
    persist()
  }
}

onMounted(async () => {
  document.title = '数据分析 Agent · Steam 评测分析台'
  await Promise.all([checkHealth(), loadIndex().then(value => { index.value = value }).catch(() => {})])
  scroll()
  if (typeof route.query.q === 'string') ask(route.query.q)
})

watch(() => route.query.patch, () => {
  if (typeof route.query.q === 'string' && !busy.value) ask(route.query.q)
})
</script>

<template>
  <SubNav :items="navItems" meta="Hive · HDFS 数据分析" />
  <main class="wrap">
    <div class="breadcrumbs">
      <router-link to="/">全部游戏</router-link><span class="sep">›</span><span>Agent 问答</span>
    </div>
    <div class="flex" style="margin: 4px 0 14px; flex-wrap: wrap; gap: 12px">
      <div style="font-size: 21px; color: #e6edf3">数据分析 Agent</div>
      <div class="right agent-actions">
        <select class="chip agent-select" :value="patchId"
          @change="router.push({ path: '/ask', query: $event.target.value ? { patch: $event.target.value } : {} })">
          <option value="">全部游戏</option>
          <optgroup v-for="game in index?.games || []" :key="game.appid" :label="game.name">
            <option v-for="patch in game.patches" :key="patch.patch_id" :value="patch.patch_id">
              {{ patch.title_zh || patch.patch_name }}
            </option>
          </optgroup>
        </select>
        <button class="btn model-config-button" type="button" :disabled="busy || !modelConfig"
          :aria-expanded="showModelConfig" aria-controls="agent-model-settings" @click="showModelConfig = !showModelConfig">
          模型配置 <span aria-hidden="true">{{ showModelConfig ? '▴' : '▾' }}</span>
        </button>
        <router-link class="btn" to="/reports">报告管理</router-link>
        <button class="btn" :disabled="busy" @click="newSession">新建对话</button>
      </div>
    </div>
    <ModelSettings v-if="modelConfig" v-show="showModelConfig" id="agent-model-settings"
      :config="modelConfig" @saved="modelSaved" @cancel="showModelConfig = false" />
    <div class="chat-shell">
      <div class="chat-panel">
        <div class="chat-head">
          <details class="agent-status">
            <summary :title="agentStatus.text" :aria-label="agentStatus.text">
              <span class="dot" :style="{ color: agentStatus.color }" aria-hidden="true"></span>
            </summary>
            <div class="agent-status-info">
              <span>{{ agentStatus.text }}</span>
              <button v-if="available === false" class="btn" type="button" @click="checkHealth">重试</button>
            </div>
          </details>
        </div>
        <div ref="chatBody" class="chat-body" aria-live="polite">
          <div v-if="!messages.length" class="empty agent-welcome">
            <h2>今天想分析什么？</h2>
          </div>
          <div v-for="message in messages" :key="message.id" class="msg" :class="message.role">
            <div class="who">{{ message.role === 'user' ? '你' : 'AI' }}</div>
            <div class="bubble">
              <div v-if="message.tools?.length" class="agent-tools">
                <div v-for="tool in message.tools" :key="tool.id" class="agent-tool" :class="tool.status">
                  <span>{{ tool.status === 'completed' ? '✓' : tool.status === 'error' ? '!' : '…' }}</span>
                  {{ toolLabels[tool.name] || tool.name }}
                </div>
              </div>
              <div v-if="message.status" class="muted">{{ message.status }}</div>
              <MarkdownMessage v-if="message.role === 'bot' && message.text" :text="message.text" />
              <div v-else-if="message.text" class="agent-text">{{ message.text }}</div>
              <div v-if="message.error" class="agent-error">{{ message.error }}</div>
              <div v-if="message.artifacts?.length" class="agent-artifacts">
                <div v-for="artifact in message.artifacts" :key="artifact.artifact_id" class="agent-artifact">
                  <strong>{{ artifact.title || (artifact.kind === 'dataset' ? '查询结果' : artifact.filename) }}</strong>
                  <span class="agent-actions">
                    <router-link v-if="artifact.kind === 'report'" :to="{ path: '/reports', query: { id: artifact.artifact_id } }">查看报告</router-link>
                    <a :href="piArtifactUrl(artifact.artifact_id)" download>下载文件</a>
                  </span>
                </div>
              </div>
              <div v-for="operation in message.confirmations || []" :key="operation.operation_id" class="agent-confirm">
                <strong>数据操作确认</strong>
                <pre>{{ JSON.stringify(operation.operation, null, 2) }}</pre>
                <div v-if="operation.state === 'pending'" class="agent-actions">
                  <button class="btn btn-green" :disabled="busy" @click="decide(operation, true)">确认执行</button>
                  <button class="btn" :disabled="busy" @click="decide(operation, false)">取消</button>
                </div>
                <div v-else class="small">{{ operation.state }} <span v-if="operation.receipt">{{ JSON.stringify(operation.receipt) }}</span></div>
              </div>
            </div>
          </div>
        </div>
        <form class="chat-input" @submit.prevent="ask(input)">
          <textarea v-model="input" rows="2" placeholder="输入查询、分析或数据管理需求…" @keydown.enter.exact.prevent="ask(input)" />
          <button v-if="streaming" class="btn" type="button" @click="controller?.abort()">停止</button>
          <button v-else class="btn btn-green" type="submit" :disabled="busy || !input.trim() || !modelReady || showModelConfig">发送</button>
        </form>
      </div>
      <aside>
        <div class="side-card">
          <h3>示例问题</h3>
          <button v-for="question in suggestions" :key="question" class="q" :disabled="busy || !modelReady || showModelConfig" @click="ask(question)">{{ question }}</button>
        </div>
        <div class="side-card">
          <h3>当前上下文</h3>
          <GameArtwork v-if="current" class="context-game-art" :appid="current.game.appid"
            :name="current.game.name" :patch-id="current.patch.patch_id" eager />
          <div class="small">{{ current ? current.game.name + ' · ' + (current.patch.title_zh || current.patch.patch_name) : '全部游戏与版本' }}</div>
        </div>
      </aside>
    </div>
  </main>
</template>

<style scoped>
.agent-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.model-config-button { background: #263d50; color: #c5d9e9; border: 1px solid #3e5b71; }
.model-config-button:disabled { opacity: 0.5; cursor: not-allowed; }
.agent-select { max-width: 320px; height: 32px; background: #16202d; color: #c6d4df; border-color: #2a475e; padding: 0 8px; }
.agent-welcome { padding: 48px 24px; }
.agent-welcome h2 { color: #e6edf3; font-size: 23px; margin: 0; }
.chat-head { padding: 4px 12px; }
.agent-status { position: relative; }
.agent-status summary { display: grid; place-items: center; width: 28px; height: 28px; list-style: none; cursor: pointer; border-radius: 4px; }
.agent-status summary::-webkit-details-marker { display: none; }
.agent-status summary:hover, .agent-status summary:focus-visible { background: #30475a; }
.agent-status .dot { width: 9px; height: 9px; background: currentColor; box-shadow: 0 0 6px currentColor; }
.agent-status-info { position: absolute; top: calc(100% + 5px); left: 0; z-index: 2; display: flex; align-items: center; gap: 10px; width: max-content; max-width: 280px; padding: 10px 12px; background: #192d3e; border: 1px solid #3e5b71; border-radius: 4px; color: #d7e0eb; font-size: 12px; box-shadow: 0 3px 12px #0005; overflow-wrap: anywhere; }
.agent-text { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; }
.chat-panel, .msg .bubble { min-width: 0; }
.msg.bot .bubble { flex: 1; }
.agent-tools { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.agent-tool { background: #142434; border: 1px solid #30465b; border-radius: 4px; padding: 3px 8px; font-size: 12px; }
.agent-tool.completed span { color: #9ccc65; }
.agent-tool.error span, .agent-error { color: #f0a28e; }
.agent-artifacts { display: grid; gap: 6px; margin-top: 12px; }
.agent-artifact { display: flex; justify-content: space-between; gap: 12px; padding: 9px 12px; background: #122a40; border: 1px solid #305573; border-radius: 4px; color: #9fd2f6; text-decoration: none; }
.agent-artifact span { font-size: 12px; align-self: center; }
.agent-confirm { border: 1px solid #927149; background: #322b24; padding: 12px; border-radius: 5px; margin-top: 12px; }
.agent-confirm pre { max-height: 240px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }
.chat-input textarea { flex: 1; min-width: 0; resize: vertical; background: #152332; color: #d7e0eb; border: 1px solid #344b60; border-radius: 4px; padding: 9px 12px; font: inherit; }
.chat-input textarea:focus { outline: 1px solid #67a9d1; }
</style>
