<script setup>
import { computed } from 'vue'

const props = defineProps({
  tool: { type: Object, required: true },
  label: { type: String, required: true },
})

const statuses = {
  running: '执行中', completed: '已完成', error: '失败', interrupted: '已中断',
}
const duration = computed(() => {
  const ms = props.tool.duration_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return ''
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`
  return `${Math.floor(ms / 60_000)} 分 ${Math.floor(ms % 60_000 / 1000)} 秒`
})
</script>

<template>
  <details class="tool-call" :class="tool.status">
    <summary>
      <span class="tool-indicator" aria-hidden="true">{{ tool.status === 'completed' ? '✓' : tool.status === 'error' ? '!' : tool.status === 'interrupted' ? '–' : '…' }}</span>
      <span class="tool-label">{{ label }}</span>
      <code v-if="label !== tool.name" class="tool-name">{{ tool.name }}</code>
      <span class="tool-state">{{ statuses[tool.status] || tool.status }}</span>
      <span v-if="duration" class="tool-duration">{{ duration }}</span>
      <span class="tool-chevron" aria-hidden="true">▾</span>
    </summary>
    <div class="tool-detail">
      <section v-if="tool.parameters">
        <h4>{{ tool.name === 'query_hive' ? 'SQL' : '调用参数' }}</h4>
        <pre>{{ tool.parameters.text }}</pre>
        <div v-if="tool.parameters.truncated" class="tool-truncated">参数预览已截断</div>
      </section>
      <section v-if="tool.result">
        <h4>{{ tool.status === 'error' ? '错误结果' : '返回结果' }}</h4>
        <pre>{{ tool.result.text }}</pre>
        <div v-if="tool.result.truncated" class="tool-truncated">结果预览已截断</div>
      </section>
      <p v-else-if="tool.status === 'running'" class="tool-truncated">等待工具返回</p>
      <p v-else-if="!tool.parameters" class="tool-truncated">此记录未保存详细内容</p>
    </div>
  </details>
</template>

<style scoped>
.tool-call { min-width: 0; background: #142434; border: 1px solid #30465b; border-radius: 4px; font-size: 12px; }
.tool-call summary { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; padding: 8px 10px; list-style: none; cursor: pointer; }
.tool-call summary::-webkit-details-marker { display: none; }
.tool-call summary:hover { background: #1c3448; }
.tool-indicator { width: 14px; text-align: center; color: #79b9e4; }
.tool-label { font-weight: 600; color: #d7e5ef; }
.tool-name { font-size: 11px; color: #8aa8bf; overflow-wrap: anywhere; }
.tool-state { margin-left: auto; color: #9eb5c7; }
.tool-duration { font-variant-numeric: tabular-nums; color: #9eb5c7; }
.tool-call.completed .tool-indicator, .tool-call.completed .tool-state { color: #a5cf73; }
.tool-call.error .tool-indicator, .tool-call.error .tool-state { color: #f0a28e; }
.tool-call.interrupted .tool-indicator, .tool-call.interrupted .tool-state { color: #d79964; }
.tool-chevron { color: #9eb5c7; transition: transform 0.15s; }
.tool-call[open] .tool-chevron { transform: rotate(180deg); }
.tool-detail { border-top: 1px solid #30465b; padding: 10px; }
.tool-detail section + section { margin-top: 12px; }
.tool-detail h4 { color: #b8cee0; font-size: 12px; font-weight: 600; margin: 0 0 6px; }
.tool-detail pre { max-height: 340px; overflow: auto; margin: 0; padding: 10px; border: 1px solid #30465b; border-radius: 3px; background: #101c27; color: #d2e2ef; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.6 Consolas, monospace; }
.tool-truncated { color: #a3b7c8; font-size: 11px; margin: 6px 0 0; }
</style>
