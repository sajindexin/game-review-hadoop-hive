<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { adminRequest, batchId, sendBatch, setSession } from '../api/admin.js'

const enabled = ref(false), authenticated = ref(false), loading = ref(true)
const password = ref(''), loginBusy = ref(false), error = ref('')
const clean = ref(null), nlp = ref([]), root = ref('')
const sending = ref(false), loaded = ref(0), savedId = ref(''), receipt = ref(null)
const history = ref([]), historyError = ref(''), detailBusy = ref(false)
const trashView = ref(false), notice = ref(''), confirmBox = ref(null), pending = ref('')
const cluster = ref(''), fileEndpoint = ref(''), shown = ref(6)
const section = computed(() => trashView.value ? '/trash' : '/imports')
const cleanInput = ref(null), nlpInput = ref(null), results = ref(null)
const trashButton = ref(null)
const nodes = ref(null), countBusy = ref(false), countError = ref('')
const publication = ref(null), publicationError = ref(''), publicationBusy = ref('')
const directoryState = ref('loading')
let historyRequest = 0
const files = computed(() => [...(clean.value ? [clean.value] : []), ...nlp.value])
const total = computed(() => files.value.reduce((size, f) => size + f.size, 0))
const uploadIssue = computed(() => {
  if (directoryState.value === 'unavailable') return 'HDFS 目录未连通。恢复连接后，点击右侧“刷新”。'
  if (nodes.value?.live === 0) return '当前没有在线 DataNode，请在启动数据节点后刷新。'
  if (total.value > 8 * 1024 ** 3) return '单次导入上限为 8 GiB，请重新选择文件。'
  return ''
})
const ready = computed(() => directoryState.value === 'ready' && clean.value && nlp.value.length &&
  !uploadIssue.value && !sending.value && !detailBusy.value)
const hiveSql = computed(() => (receipt.value?.countSql || []).map(statement => statement + ';').join('\n\n'))
const percent = computed(() => total.value ? Math.min(100, Math.floor(100 * loaded.value / total.value)) : 0)
const sizeText = size => {
  if (size < 1024) return size + ' B'
  const unit = Math.min(3, Math.floor(Math.log(size) / Math.log(1024)))
  return (size / 1024 ** unit).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + ' ' + ['B', 'KiB', 'MiB', 'GiB'][unit]
}
const dateText = value => new Date(value).toLocaleString('zh-CN', { hour12: false })

function report(e) {
  error.value = e?.message || '服务连接失败，请重试'
  if (e.status === 401) {
    authenticated.value = false
    receipt.value = null
    history.value = []
  }
}

async function loadHistory() {
  const request = ++historyRequest
  directoryState.value = 'loading'
  historyError.value = ''
  const path = section.value
  try {
    const reply = await adminRequest(path)
    if (request !== historyRequest || !authenticated.value) return
    history.value = reply.batches
    directoryState.value = 'ready'
  }
  catch (e) {
    if (request !== historyRequest) return
    directoryState.value = 'unavailable'
    if (e.status === 401) report(e)
    else historyError.value = e.message
  }
}
async function switchHistory(trash) {
  if (trash === trashView.value) return
  trashView.value = trash
  shown.value = 6
  history.value = []
  receipt.value = null
  notice.value = ''
  await loadHistory()
}
async function refreshDirectory() {
  const probe = async () => {
    try { nodes.value = await adminRequest('/cluster') }
    catch { nodes.value = null }
  }
  await Promise.all([loadHistory(), probe()])
}

async function init() {
  loading.value = true
  error.value = ''
  try {
    const s = await adminRequest('/session')
    enabled.value = s.enabled
    authenticated.value = s.authenticated
    root.value = s.root
    cluster.value = s.cluster
    fileEndpoint.value = s.fileEndpoint
    if (s.authenticated) await refreshDirectory()
  } catch (e) { report(e) }
  finally { loading.value = false }
}
onMounted(init)

async function signIn() {
  if (!password.value || loginBusy.value) return
  loginBusy.value = true
  error.value = ''
  try {
    const s = await adminRequest('/session', 'POST', { password: password.value })
    setSession(s.token)
    password.value = ''
    await init()
  } catch (e) { report(e) }
  finally { loginBusy.value = false }
}
async function signOut() {
  try { await adminRequest('/session', 'DELETE') }
  catch (e) { report(e) }
  finally {
    setSession('')
    ++historyRequest
    directoryState.value = 'loading'
    nodes.value = null
    authenticated.value = false
    receipt.value = null
    history.value = []
    root.value = ''
    trashView.value = false
    notice.value = ''
    clean.value = null
    nlp.value = []
    savedId.value = ''
  }
}

function choose(event, group) {
  const selected = Array.from(event.target.files || [])
  event.target.value = ''
  if (!selected.length) return
  error.value = ''
  const empty = selected.find(file => file.size === 0)
  if (empty) {
    error.value = empty.name + ' 是空文件，请选择已生成的数据文件。'
    return
  }
  if (group === 'reviews') {
    if (selected[0].name !== 'cleaned_reviews.parquet') {
      error.value = '请选择清洗流程生成的 cleaned_reviews.parquet'
      return
    }
    clean.value = selected[0]
  } else {
    if (selected.some(f => !/^(?:item_(?:distribution|patch_summary|sentiment_detail)|topic_(?:distribution|sentiment_detail|sentiment_review_summary))(?:_(?:en|rbt3))?\.(?:csv(?:\.gz)?|parquet)$/.test(f.name))) {
      error.value = '请选择项目生成的主题或改动条目结果文件。清洗评测请在上方单独选择。'
      return
    }
    const datasetName = f => f.name.replace(/\.(?:csv(?:\.gz)?|parquet)$/, '')
    const list = new Map(nlp.value.map(f => [datasetName(f), f]))
    for (const f of selected) list.set(datasetName(f), f)
    nlp.value = [...list.values()]
  }
  savedId.value = ''
}
function remove(file, group) {
  if (group === 'reviews') clean.value = null
  else nlp.value = nlp.value.filter(f => f !== file)
  savedId.value = ''
  error.value = ''
}
async function reveal() {
  await nextTick()
  results.value?.focus({ preventScroll: true })
  results.value?.scrollIntoView({ behavior: 'instant', block: 'start' })
}
async function showBatch(id, scroll = true) {
  detailBusy.value = true
  error.value = ''
  countError.value = ''
  try {
    receipt.value = await adminRequest(section.value + '/' + id)
    if (scroll) await reveal()
  } catch (e) { receipt.value = null; report(e) }
  finally { detailBusy.value = false }
}
async function submit() {
  if (!ready.value) return
  const id = savedId.value || batchId()
  savedId.value = id
  sending.value = true
  loaded.value = 0
  error.value = ''
  countError.value = ''
  receipt.value = null
  notice.value = ''
  try {
    receipt.value = await sendBatch(id, files.value, bytes => { loaded.value = bytes })
  } catch (e) {
    // A lost HTTP reply can follow a successful atomic publish. Recover using the same batch ID.
    if (e.status === 0 || e.status === 409 || e.status >= 500) {
      try { receipt.value = await adminRequest('/imports/' + id) } catch { /* keep the original error */ }
    }
    if (!receipt.value) report(e)
  } finally { sending.value = false }
  if (receipt.value) {
    trashView.value = false
    clean.value = null
    nlp.value = []
    savedId.value = ''
    await loadHistory()
    await reveal()
  }
}

async function exportCount() {
  if (!receipt.value || detailBusy.value || sending.value || receipt.value.inTrash) return
  const id = receipt.value.id
  countBusy.value = true
  detailBusy.value = true
  countError.value = ''
  try {
    receipt.value = await adminRequest('/imports/' + id + '/count', 'POST')
  } catch (e) {
    if (e.status === 401) report(e)
    else countError.value = e.message
  } finally {
    countBusy.value = false
    detailBusy.value = false
  }
}

async function loadPublication() {
  const id = receipt.value?.id
  publication.value = null
  publicationError.value = ''
  if (!id || receipt.value.inTrash) return
  try {
    const result = await adminRequest('/imports/' + id + '/publication')
    if (receipt.value?.id === id && !receipt.value.inTrash) publication.value = result
  } catch (e) {
    if (receipt.value?.id === id) publicationError.value = e.message
  }
}
watch(() => [receipt.value?.id, receipt.value?.inTrash], loadPublication)

async function publishDataset(action) {
  if (!receipt.value || detailBusy.value || sending.value) return
  const id = receipt.value.id
  if (action !== 'prepare' && !window.confirm(action === 'activate'
    ? '将首页、版本、NLP 和问答切换到批次 ' + id + '？'
    : '恢复使用原有 v1 数据仓库？')) return
  publicationBusy.value = action
  detailBusy.value = true
  publicationError.value = ''
  try {
    const path = action === 'restore-v1' ? '/publication/restore-v1' : '/imports/' + id + '/' + action
    await adminRequest(path, 'POST')
    await loadPublication()
  } catch (e) {
    if (e.status === 401) report(e)
    else publicationError.value = e.message
  } finally {
    publicationBusy.value = ''
    detailBusy.value = false
  }
}

function confirmDelete(action) {
  pending.value = action
  confirmBox.value.showModal()
}
async function changeBatch(action) {
  if (!receipt.value || sending.value || detailBusy.value) return
  const id = receipt.value.id
  detailBusy.value = true
  error.value = ''
  notice.value = ''
  confirmBox.value?.close()
  try {
    if (action === 'restore') {
      receipt.value = await adminRequest('/trash/' + id + '/restore', 'POST')
      trashView.value = false
      notice.value = '批次已恢复到 HDFS 发布目录。'
    } else {
      const reply = await adminRequest(section.value + '/' + id, 'DELETE', undefined, { 'X-Confirm-Batch': id })
      trashView.value = true
      receipt.value = action === 'purge' ? null : reply
      notice.value = action === 'purge' ? '批次 ' + id + ' 已从 HDFS 回收站永久删除。' : '批次已从发布目录移入 HDFS 回收站。'
    }
    await loadHistory()
    if (receipt.value) await reveal()
  } catch (e) { report(e) }
  finally { detailBusy.value = false; pending.value = '' }
  if (action === 'purge' && !receipt.value && !error.value) {
    await nextTick()
    trashButton.value?.focus()
  }
}
</script>

<template>
  <main class="wrap admin-page" :aria-busy="loading">
    <div class="admin-crumb"><router-link to="/">Steam Review Lab</router-link><span>›</span> 管理员后台</div>
    <template v-if="!authenticated">
      <section class="admin-login">
        <div class="login-art" aria-hidden="true"></div>
        <div class="login-body">
          <h1>管理员登录</h1>
          <p>登录后可将清洗评测和 NLP 结果导入 HDFS。</p>
          <form v-if="enabled" @submit.prevent="signIn">
            <label for="admin-password">管理员密码</label>
            <input id="admin-password" v-model="password" type="password" autocomplete="current-password" required />
            <button class="import-primary" :disabled="!password || loginBusy">{{ loginBusy ? '正在验证…' : '进入数据管理' }}</button>
          </form>
          <p v-else class="admin-note" role="status">{{ loading ? '正在连接管理服务…' : '管理服务尚未启用，请检查后端的密码和 HDFS 连接配置。' }}</p>
          <p v-if="error" role="alert" class="admin-error">{{ error }}</p>
        </div>
      </section>
    </template>
    <template v-else>
      <div class="admin-title">
        <div><h1>数据导入</h1><p>发布本地清洗评测和 NLP 结果，在 HDFS 中核对文件。</p></div>
        <button class="import-link" :disabled="sending || detailBusy" @click="signOut">退出管理</button>
      </div>
      <div class="admin-grid">
        <section class="import-panel" aria-labelledby="select-title">
          <h2 id="select-title">选择本地文件</h2>
          <div class="file-field">
            <div><h3>清洗评测</h3><p>cleaned_reviews.parquet</p></div>
            <button class="file-btn" :disabled="sending" @click="cleanInput.click()">{{ clean ? '重新选择' : '选择评测文件' }}</button>
            <input ref="cleanInput" hidden type="file" accept=".parquet" @change="choose($event, 'reviews')" />
          </div>
          <div v-if="clean" class="picked"><span>{{ clean.name }}</span><small>{{ sizeText(clean.size) }}</small><button aria-label="移除清洗文件" :disabled="sending" @click="remove(clean, 'reviews')">×</button></div>
          <div class="file-field">
            <div><h3>NLP 分析结果</h3><p>主题或改动条目统计，可多选 CSV、CSV.GZ、Parquet。</p></div>
            <button class="file-btn" :disabled="sending" @click="nlpInput.click()">{{ nlp.length ? '添加结果' : '选择 NLP 文件' }}</button>
            <input ref="nlpInput" hidden type="file" multiple accept=".csv,.gz,.parquet" @change="choose($event, 'nlp')" />
          </div>
          <div v-for="file in nlp" :key="file.name" class="picked"><span>{{ file.name }}</span><small>{{ sizeText(file.size) }}</small><button :aria-label="'移除 ' + file.name" :disabled="sending" @click="remove(file, 'nlp')">×</button></div>
          <div class="import-action">
            <button class="import-primary" :disabled="!ready" @click="submit">{{ sending ? '正在导入…' : '导入到 HDFS' }}</button>
            <span v-if="files.length">{{ files.length }} 个文件 · {{ sizeText(total) }}</span>
            <span v-else>请选择评测和 NLP 两类文件</span>
          </div>
          <div v-if="sending" role="status" class="import-progress">
            <div>{{ percent < 100 ? '正在传输文件' : '文件已送达，正在写入并回读 HDFS' }}<span>{{ percent }}%</span></div>
            <progress max="100" :value="percent" aria-label="文件传输进度"></progress>
          </div>
          <p v-if="error" class="admin-error" role="alert">{{ error }}</p>
          <p v-else-if="uploadIssue" class="admin-error" role="status">{{ uploadIssue }}</p>
        </section>
        <aside class="history-panel">
          <div class="history-heading"><h2>导入记录</h2><button class="import-link" :disabled="sending || detailBusy" @click="refreshDirectory">刷新</button></div>
          <div class="history-switch" aria-label="批次目录"><button :aria-pressed="!trashView" :disabled="sending || detailBusy" @click="switchHistory(false)">最近导入</button><button ref="trashButton" :aria-pressed="trashView" :disabled="sending || detailBusy" @click="switchHistory(true)">回收站</button></div>
          <p v-if="historyError" class="admin-error" role="alert">{{ historyError }}</p>
          <p v-else-if="directoryState === 'loading' && !history.length" class="history-empty" role="status">正在读取 HDFS 目录…</p>
          <p v-else-if="!history.length" class="history-empty">{{ trashView ? '回收站为空' : '暂无已发布的批次' }}</p>
          <button v-for="entry in history.slice(0, shown)" :key="entry.id" class="history-row" :disabled="sending || detailBusy" @click="showBatch(entry.id)">
            <span><strong>{{ dateText(entry.time) }}</strong><small>{{ entry.id }}</small></span><b aria-hidden="true">›</b>
          </button>
          <button v-if="history.length > shown" class="import-link" @click="shown += 6">显示更多批次</button>
          <div class="root-path"><h3>目标 NameNode</h3><code>{{ cluster }}</code><p class="node-count">{{ nodes ? '在线 DataNode ' + nodes.live + ' · 离线 ' + nodes.dead : '在线 DataNode 数尚未读到' }}</p><template v-if="fileEndpoint && fileEndpoint !== cluster"><h3>HttpFS 文件入口</h3><code>{{ fileEndpoint }}</code></template><h3>HDFS 发布目录</h3><code>{{ root }}</code></div>
        </aside>
      </div>
      <p v-if="notice" class="batch-notice" role="status">{{ notice }}</p>
      <section v-if="receipt" ref="results" tabindex="-1" class="receipt" aria-labelledby="receipt-title">
        <div class="receipt-head"><div><div class="verified"><i></i> HDFS 已回读</div><h2 id="receipt-title">{{ receipt.inTrash ? '批次在 HDFS 回收站' : '批次已写入 HDFS' }}</h2></div>
          <a class="file-btn" :href="receipt.explorer" target="_blank" rel="noopener noreferrer">在 HDFS 中查看 ↗</a></div>
        <p class="receipt-path"><code>{{ receipt.path }}</code></p>
        <div class="receipt-table" role="region" aria-label="HDFS 批次文件明细，可横向滚动" tabindex="0"><table>
          <thead><tr><th scope="col">HDFS 文件</th><th scope="col">文件记录数</th><th scope="col">实际大小</th><th scope="col">副本</th></tr></thead>
          <tbody><tr v-for="file in receipt.files" :key="file.name">
            <td><strong>{{ file.name }}</strong><small>{{ file.path.slice(receipt.path.length + 1, -file.name.length) }}</small>
              <details><summary>SHA-256</summary><code>{{ file.sha256 }}</code></details></td>
            <td>{{ file.rows.toLocaleString('zh-CN') }}</td><td :title="file.size.toLocaleString('zh-CN') + ' 字节'">{{ sizeText(file.size) }}</td><td>{{ file.replication }}</td>
          </tr></tbody>
        </table></div>
        <div class="receipt-foot"><span>导入时逐文件回读并校验 SHA-256。文件大小取自 NameNode。</span><button class="import-link" :disabled="detailBusy || sending" @click="showBatch(receipt.id, false)">重新核对目录</button></div>
        <div v-if="!receipt.inTrash" class="count-check">
          <div class="count-actions"><div><h3>Hive 行数核对</h3><p>按本批次的 Parquet 文件统计评测总数。</p></div>
            <button class="file-btn" :disabled="detailBusy || sending" @click="exportCount">{{ countBusy ? 'Hive 正在查询…' : '查 Hive 并导出 JSON' }}</button>
          </div>
          <p v-if="countBusy" role="status">正在读取 HiveServer2，查询完成后会把结果写入 HDFS。</p>
          <p v-if="countError" class="admin-error" role="alert">{{ countError }}</p>
          <div v-if="receipt.hiveCheck" class="count-result" role="status">
            <strong>{{ receipt.hiveCheck.review_count.toLocaleString('zh-CN') }} 行</strong>
            <span>{{ dateText(receipt.hiveCheck.checked_at) }} 核对</span>
            <a class="import-link" :href="receipt.checkExplorer" target="_blank" rel="noopener noreferrer">在 HDFS 查看 hive-count.json ↗</a>
          </div>
          <details v-if="receipt.hiveCheck" class="hive-sql"><summary>展开 HDFS 回读的 JSON</summary><p><code>{{ receipt.checkPath }}</code></p><pre><code>{{ JSON.stringify(receipt.hiveCheck, null, 2) }}</code></pre></details>
          <details class="hive-sql"><summary>查看本次查询 SQL</summary><pre><code>{{ hiveSql }}</code></pre></details>
        </div>
        <div v-if="!receipt.inTrash" class="count-check">
          <div class="count-actions">
            <div><h3>业务数据发布</h3><p>建表、核对评测与 NLP 行数，重算版本统计后发布。</p></div>
            <button class="import-link" :disabled="detailBusy || sending" @click="loadPublication">刷新状态</button>
          </div>
          <p v-if="publicationError" class="admin-error" role="alert">{{ publicationError }}</p>
          <p v-if="!publication && !publicationError" role="status">正在读取发布状态…</p>
          <template v-if="publication">
            <p v-if="!publication.enabled">Web 和 Agent 数据服务需设置 HIVE_DATASET_PUBLICATION=1。</p>
            <template v-else>
              <p>当前生效批次 <code>{{ publication.active_batch }}</code></p>
              <div v-if="publication.missing.length">
                <p>发布还需要以下数据集（CSV、CSV.GZ 或 Parquet）</p>
                <ul><li v-for="name in publication.missing" :key="name"><code>{{ name }}</code></li></ul>
              </div>
              <div v-if="publication.prepared" class="count-result" role="status">
                <strong>Hive 验收通过</strong>
                <span>{{ publication.prepared.rows.reviews_v1.toLocaleString('zh-CN') }} 条评测 · {{ publication.prepared.patches }} 个版本</span>
                <code>{{ publication.prepared.database }}</code>
              </div>
              <div class="batch-controls">
                <button v-if="!publication.prepared" class="file-btn" :disabled="detailBusy || sending || publication.missing.length > 0" @click="publishDataset('prepare')">{{ publicationBusy === 'prepare' ? '建表并验收中…' : '建表并验收' }}</button>
                <button v-if="publication.prepared && publication.active_batch !== receipt.id" class="file-btn" :disabled="detailBusy || sending" @click="publishDataset('activate')">发布此批次</button>
                <span v-if="publication.active_batch === receipt.id" class="verified"><i></i> 已生效</span>
                <button v-if="publication.active_batch !== 'v1'" class="import-link" :disabled="detailBusy || sending" @click="publishDataset('restore-v1')">切换回 v1</button>
              </div>
              <p v-if="publicationBusy === 'prepare'" role="status">Hive 正在计算版本统计和 NLP 汇总，完整数据的验收可能需要较长时间。</p>
            </template>
          </template>
        </div>
        <div class="batch-controls">
          <button v-if="receipt.inTrash" class="file-btn" :disabled="detailBusy || sending" @click="changeBatch('restore')">恢复批次</button>
          <button class="batch-delete" :disabled="detailBusy || sending || !!publication?.prepared" @click="confirmDelete(receipt.inTrash ? 'purge' : 'trash')">{{ receipt.inTrash ? '永久删除' : '删除批次' }}</button>
        </div>
      </section>
      <dialog ref="confirmBox" class="confirm-batch" aria-labelledby="delete-heading" aria-describedby="delete-id delete-description" @close="pending = ''">
        <template v-if="receipt"><h2 id="delete-heading">{{ pending === 'purge' ? '永久删除这个批次？' : '将这个批次移入回收站？' }}</h2>
          <code id="delete-id">{{ receipt.id }}</code>
          <p id="delete-description">清单中有 {{ receipt.files.length }} 份数据文件。{{ pending === 'purge' ? '确认后会从 HDFS 删除整个批次目录，无法恢复。' : '整个批次目录将移入回收站，可恢复到原位置。' }}</p>
          <div class="confirm-actions"><button class="file-btn" autofocus @click="confirmBox.close()">取消</button><button class="batch-delete" @click="changeBatch(pending)">{{ pending === 'purge' ? '确认永久删除' : '确认移入回收站' }}</button></div>
        </template>
      </dialog>
    </template>
  </main>
</template>

<style scoped src="../styles/admin.css"></style>
