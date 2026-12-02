<script setup>
import { computed, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import SubNav from '../components/SubNav.vue'
import MarkdownMessage from '../components/MarkdownMessage.vue'
import { loadReports, loadReport, saveReport, deleteReport, exportReport, piArtifactUrl } from '../api'

const route = useRoute()
const router = useRouter()
const reports = ref([])
const config = ref({})
const report = ref(null)
const search = ref('')
const format = ref('')
const busy = ref(false)
const editing = ref(false)
const draft = ref(null)
const error = ref('')
const notice = ref('')
const exporting = ref(false)
const destination = ref('local')
const exportPath = ref('')

const filtered = computed(() => reports.value.filter(item =>
  (!format.value || item.format === format.value) &&
  item.title.toLowerCase().includes(search.value.trim().toLowerCase())))
const dirty = computed(() => editing.value && JSON.stringify(draft.value) !== JSON.stringify({
  title: report.value.title, sections: report.value.sections,
}))
const formatNames = { html: 'HTML', md: 'Markdown', docx: 'Word' }

function date(value) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : ''
}

function discard() {
  return !dirty.value || window.confirm('放弃未保存的报告修改？')
}

onBeforeRouteLeave(discard)

async function run(action) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() }
  catch (err) { error.value = err.message }
  finally { busy.value = false }
}

async function refreshList() {
  const result = await loadReports()
  reports.value = result.reports
  config.value = result
}

async function open(id) {
  editing.value = false
  exporting.value = false
  report.value = null
  if (id) report.value = await loadReport(id)
  await router.replace({ query: id ? { id } : {} })
}

function select(id) {
  if (busy.value || !discard()) return
  run(() => open(id))
}

function refresh() {
  if (!discard()) return
  run(async () => {
    await refreshList()
    const id = report.value?.artifact_id || (typeof route.query.id === 'string' ? route.query.id : '')
    const exists = reports.value.some(item => item.artifact_id === id)
    await open(exists ? id : reports.value[0]?.artifact_id)
    if (id && !exists) notice.value = '指定报告已不存在'
  })
}

function edit() {
  draft.value = JSON.parse(JSON.stringify({ title: report.value.title, sections: report.value.sections }))
  editing.value = true
  exporting.value = false
}

function save() {
  run(async () => {
    report.value = await saveReport(report.value.artifact_id, {
      ...draft.value, revision: report.value.updated_at || report.value.created_at,
    })
    editing.value = false
    await refreshList()
    notice.value = '报告已保存'
  })
}

function remove() {
  if (!window.confirm(`确定删除报告「${report.value.title}」？`)) return
  run(async () => {
    await deleteReport(report.value.artifact_id)
    report.value = null
    exporting.value = false
    await refreshList()
    await open(reports.value[0]?.artifact_id)
    notice.value = '报告已删除'
  })
}

function resetPath() {
  const name = report.value.title.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/^[ .]+|[ .]+$/g, '') || 'report'
  exportPath.value = (destination.value === 'hdfs' ? config.value.hdfs_root + '/reports/' : '') + name + '.' + report.value.format
}

function beginExport() {
  destination.value = config.value.local_export_dir ? 'local' : 'hdfs'
  resetPath()
  exporting.value = true
}

function exportFile() {
  run(async () => {
    const result = await exportReport(report.value.artifact_id, { destination: destination.value, path: exportPath.value })
    exporting.value = false
    notice.value = '已导出至 ' + (destination.value === 'hdfs' ? result.path : result.local_path)
  })
}

onMounted(() => {
  document.title = '报告管理 · Steam 评测分析台'
  refresh()
})
</script>

<template>
  <SubNav :items="[{ label: 'Agent 问答', to: '/ask' }, { label: '报告管理', to: '/reports', active: true }]" />
  <main class="wrap report-page">
    <div class="report-top">
      <div><h1>报告管理</h1><div class="muted">共 {{ reports.length }} 份分析报告</div></div>
      <router-link class="btn btn-green" to="/ask">前往 Agent 生成报告</router-link>
    </div>
    <div v-if="error" class="report-error" role="alert">{{ error }}</div>
    <div v-if="notice" class="report-notice" role="status">{{ notice }}</div>
    <div class="report-layout">
      <aside class="report-list">
        <div class="report-filters">
          <input v-model="search" type="search" aria-label="搜索报告" placeholder="搜索报告名称…" />
          <div class="report-toolbar">
            <select v-model="format" aria-label="报告格式">
              <option value="">全部格式</option>
              <option v-for="(label, key) in formatNames" :key="key" :value="key">{{ label }}</option>
            </select>
            <button class="btn" :disabled="busy" @click="refresh">刷新</button>
          </div>
        </div>
        <button v-for="item in filtered" :key="item.artifact_id" class="report-list-item"
          :class="{ selected: report?.artifact_id === item.artifact_id }" :disabled="busy" @click="select(item.artifact_id)">
          <strong>{{ item.title }}</strong>
          <span>{{ formatNames[item.format] }} · {{ Math.ceil(item.bytes / 1024) }} KB</span>
          <small>{{ date(item.updated_at || item.created_at) }}</small>
        </button>
        <p v-if="!filtered.length" class="report-empty">{{ busy ? '正在加载…' : '没有匹配的报告' }}</p>
      </aside>
      <section class="report-detail">
        <div v-if="!report" class="report-empty">{{ busy ? '正在加载报告…' : '选择一份报告查看内容' }}</div>
        <template v-else>
          <header class="report-head">
            <div class="report-toolbar">
              <span class="report-format">{{ formatNames[report.format] }}</span>
              <span class="muted">{{ date(report.created_at) }} 创建</span>
              <span v-if="report.updated_at" class="muted">{{ date(report.updated_at) }} 更新</span>
            </div>
            <h2 v-if="!editing">{{ report.title }}</h2>
            <div v-if="!editing" class="report-toolbar">
              <button class="btn btn-green" :disabled="busy" @click="edit">编辑 / 重命名</button>
              <a class="btn" :href="piArtifactUrl(report.artifact_id)" download>下载</a>
              <button class="btn" :disabled="busy || (!config.local_export_dir && !config.hdfs_root)" @click="beginExport">导出</button>
              <button class="btn report-delete" :disabled="busy" @click="remove">删除</button>
            </div>
          </header>

          <form v-if="exporting" class="report-export" @submit.prevent="exportFile">
            <h3>导出报告</h3>
            <label>保存位置
              <select v-model="destination" @change="resetPath">
                <option v-if="config.local_export_dir" value="local">本地服务端目录</option>
                <option v-if="config.hdfs_root" value="hdfs">HDFS</option>
              </select>
            </label>
            <p class="muted">根目录 {{ destination === 'local' ? config.local_export_dir : config.hdfs_root }}</p>
            <label>目标文件路径<input v-model="exportPath" required /></label>
            <div class="report-toolbar">
              <button class="btn btn-green" :disabled="busy" type="submit">确认导出</button>
              <button class="btn" :disabled="busy" type="button" @click="exporting = false">取消</button>
            </div>
          </form>

          <form v-if="editing" class="report-editor" @submit.prevent="save">
            <label>报告名称<input v-model="draft.title" required maxlength="200" :disabled="busy" /></label>
            <div v-for="(section, index) in draft.sections" :key="index" class="report-section-editor">
              <div class="report-toolbar">
                <label class="report-heading-input">章节标题<input v-model="section.title" required :disabled="busy" /></label>
                <button class="btn" type="button" :disabled="busy || draft.sections.length === 1" @click="draft.sections.splice(index, 1)">移除章节</button>
              </div>
              <label>正文<textarea v-model="section.text" rows="7" :disabled="busy" /></label>
              <details v-if="section.text"><summary>Markdown 预览</summary><MarkdownMessage :text="section.text" /></details>
            </div>
            <div class="report-toolbar">
              <button class="btn" type="button" :disabled="busy || draft.sections.length >= 30" @click="draft.sections.push({ title: '', text: '' })">添加章节</button>
              <button class="btn btn-green" type="submit" :disabled="busy || !draft.title.trim()">保存报告</button>
              <button class="btn" type="button" :disabled="busy" @click="discard() && (editing = false)">取消</button>
            </div>
          </form>
          <div v-else class="report-body">
            <section v-for="(section, index) in report.sections" :key="index">
              <h3>{{ section.title }}</h3>
              <MarkdownMessage :text="section.text" />
            </section>
          </div>
          <div v-if="report.charts.length" class="report-evidence">
            <h3>分析图表</h3>
            <figure v-for="chart in report.charts" :key="chart.artifact_id">
              <img :key="chart.artifact_id" :src="piArtifactUrl(chart.artifact_id)" :alt="chart.title" />
              <figcaption>{{ chart.title }} · <a :href="piArtifactUrl(chart.artifact_id)" download>下载图表</a></figcaption>
            </figure>
          </div>
          <div class="report-evidence">
            <h3>数据来源</h3>
            <p v-if="!report.datasets.length" class="muted">本报告未关联查询数据集</p>
            <div v-for="dataset in report.datasets" :key="dataset.artifact_id" class="report-source">
              <div>{{ date(dataset.created_at) }} · {{ dataset.row_count }} 条 <a :href="piArtifactUrl(dataset.artifact_id)" download>下载查询结果</a></div>
              <pre>{{ dataset.sql }}</pre>
            </div>
          </div>
        </template>
      </section>
    </div>
  </main>
</template>

<style scoped>
.report-page { padding-bottom: 36px; }
.report-top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 16px; margin: 26px 0 20px; }
.report-top h1 { color: #e6edf3; font-size: 26px; margin: 0 0 6px; }
.report-layout { display: grid; grid-template-columns: minmax(225px, 290px) minmax(0, 1fr); gap: 18px; align-items: start; }
.report-list, .report-detail { background: #182838; border: 1px solid #31485a; border-radius: 5px; overflow: hidden; }
.report-filters { padding: 14px; display: grid; gap: 10px; }
.report-page input, .report-page select, .report-page textarea { width: 100%; min-width: 0; color: #d7e0eb; background: #101d2b; border: 1px solid #3b5368; border-radius: 4px; padding: 9px 10px; font: inherit; }
.report-page input:focus, .report-page select:focus, .report-page textarea:focus { outline: 1px solid #67a9d1; }
.report-page textarea { resize: vertical; line-height: 1.7; }
.report-list-item { display: grid; gap: 6px; width: 100%; text-align: left; padding: 14px 16px; background: transparent; border: 0; border-top: 1px solid #2d4355; color: #bfd1df; cursor: pointer; overflow-wrap: anywhere; }
.report-list-item.selected { background: #2b4b62; box-shadow: inset 3px 0 #78b9e4; }
.report-list-item:hover { background: #243d50; }
.report-list-item strong { color: #e6edf3; font-size: 15px; }
.report-list-item span, .report-list-item small { font-size: 12px; }
.report-empty { padding: 32px 16px; text-align: center; color: #9aafbe; }
.report-detail { padding: 24px; }
.report-head { padding-bottom: 20px; border-bottom: 1px solid #344b60; }
.report-head h2 { color: #e6edf3; font-size: 24px; margin: 16px 0; overflow-wrap: anywhere; }
.report-toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.report-filters select { flex: 1; }
.report-format { background: #2d4b61; padding: 4px 9px; border-radius: 3px; color: #c0e2fa; }
.report-page .btn:not(.btn-green) { background: #263d50; color: #c5d9e9; border: 1px solid #3e5b71; }
.report-page .btn:not(.btn-green):hover { background: #34566e; }
.report-page .btn.report-delete { color: #f3af9d; }
.report-page .btn:disabled { opacity: 0.5; cursor: not-allowed; }
.report-body section, .report-evidence, .report-editor, .report-export { margin-top: 24px; }
.report-body h3, .report-evidence h3, .report-export h3 { color: #e0ebf4; font-size: 18px; margin: 0 0 12px; overflow-wrap: anywhere; }
.report-evidence { border-top: 1px solid #344b60; padding-top: 20px; }
.report-evidence figure { margin: 14px 0; }
.report-evidence img { max-width: 100%; height: auto; border-radius: 4px; background: #fff; }
.report-evidence figcaption { margin-top: 6px; }
.report-source { margin: 12px 0; }
.report-source pre { white-space: pre-wrap; overflow-wrap: anywhere; background: #101d2b; border-radius: 4px; padding: 12px; }
.report-editor, .report-export, .report-section-editor { display: grid; gap: 14px; }
.report-page label { display: grid; gap: 7px; }
.report-section-editor, .report-export { padding: 14px; background: #142332; border: 1px solid #344b60; border-radius: 4px; }
.report-heading-input { flex: 1; }
.report-section-editor details { padding: 10px; background: #192d3e; }
.report-section-editor summary { cursor: pointer; margin-bottom: 8px; }
.report-error, .report-notice { margin: 0 0 12px; padding: 12px; border-radius: 4px; overflow-wrap: anywhere; }
.report-error { background: #432b2c; color: #ffc2b3; }
.report-notice { background: #243f34; color: #b7e5bf; }
@media (max-width: 780px) {
  .report-layout { grid-template-columns: minmax(0, 1fr); }
  .report-list { max-height: 340px; overflow-y: auto; }
  .report-detail { padding: 16px; }
}
</style>
