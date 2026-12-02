<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../lib/markdown'

const props = defineProps({
  text: { type: String, default: '' },
})

const html = computed(() => renderMarkdown(props.text))
</script>

<template>
  <div class="agent-markdown" v-html="html"></div>
</template>

<style scoped>
.agent-markdown { min-width: 0; overflow-wrap: anywhere; line-height: 1.85; }
.agent-markdown :deep(> :first-child) { margin-top: 0; }
.agent-markdown :deep(> :last-child) { margin-bottom: 0; }
.agent-markdown :deep(p) { margin: 0 0 12px; }
.agent-markdown :deep(h1), .agent-markdown :deep(h2), .agent-markdown :deep(h3),
.agent-markdown :deep(h4), .agent-markdown :deep(h5), .agent-markdown :deep(h6) {
  margin: 18px 0 9px;
  line-height: 1.4;
  font-weight: 600;
  color: #e6edf3;
}
.agent-markdown :deep(h1) { font-size: 22px; }
.agent-markdown :deep(h2) { font-size: 18px; }
.agent-markdown :deep(h3) { font-size: 16px; }
.agent-markdown :deep(h4), .agent-markdown :deep(h5), .agent-markdown :deep(h6) { font-size: 14px; }
.agent-markdown :deep(strong) { color: #e6edf3; }
.agent-markdown :deep(ul), .agent-markdown :deep(ol) { margin: 8px 0 12px; padding-left: 22px; }
.agent-markdown :deep(li > p) { margin: 0; }
.agent-markdown :deep(li > ul), .agent-markdown :deep(li > ol) { margin: 4px 0; }
.agent-markdown :deep(a) { text-decoration: underline; text-underline-offset: 3px; }
.agent-markdown :deep(blockquote) {
  margin: 12px 0;
  padding: 6px 12px;
  border-left: 3px solid var(--blue);
  background: rgba(0, 0, 0, 0.15);
  color: #afc5d7;
}
.agent-markdown :deep(blockquote > :last-child) { margin-bottom: 0; }
.agent-markdown :deep(code) {
  padding: 2px 5px;
  border-radius: 3px;
  background: #111e2b;
  color: #c4e1f5;
  font-family: Consolas, 'Courier New', monospace;
  font-size: 0.92em;
}
.agent-markdown :deep(pre) {
  margin: 12px 0;
  padding: 12px;
  border: 1px solid #344b60;
  border-radius: 4px;
  background: #101923;
  overflow-x: auto;
  white-space: pre;
  overflow-wrap: normal;
  line-height: 1.55;
}
.agent-markdown :deep(pre code) { padding: 0; background: transparent; font-size: 12px; }
.agent-markdown :deep(.markdown-table) { margin: 12px 0; overflow-x: auto; }
.agent-markdown :deep(table) { width: 100%; border-collapse: collapse; font-size: 13px; }
.agent-markdown :deep(th), .agent-markdown :deep(td) { padding: 7px 10px; border: 1px solid #354c60; vertical-align: top; }
.agent-markdown :deep(th) { background: #263d50; color: #e6edf3; text-align: left; }
.agent-markdown :deep(tr:nth-child(even) td) { background: rgba(0, 0, 0, 0.12); }
.agent-markdown :deep(hr) { border: 0; border-top: 1px solid #354c60; margin: 18px 0; }
.agent-markdown :deep(img) { max-width: 100%; height: auto; border-radius: 4px; }
</style>
