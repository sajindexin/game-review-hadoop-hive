<script setup>
import { computed } from 'vue'
import { fmtTime, langName, reviewUrl } from '../lib/format'

const props = defineProps({
  evidence: { type: Object, required: true },
  appid: { type: [String, Number], default: '' },
})

const PHASE = { before: '更新前', release: '发布当天', after: '更新后' }

const phaseText = computed(() => PHASE[props.evidence.phase] || '')

const editNote = computed(() => {
  const quote = props.evidence
  if (quote.edited_after_window) return '窗口结束后编辑'
  if (quote.before_review_edited_after_release) return '版本发布后编辑'
  if (quote.phase === 'release' && Math.floor(quote.updated_ts / 86400) > Math.floor(quote.created_ts / 86400)) {
    return '发布日后编辑'
  }
  return ''
})

const srcUrl = computed(() => props.evidence.url || reviewUrl(props.evidence, props.appid))

const anchorId = computed(() => `quote-${props.evidence.item_id}-${props.evidence.review_id}`)
</script>

<template>
  <div :id="anchorId" class="evi">
    <div class="evi-head">
      <span class="verified-badge" :title="evidence.verification || '已复核'">已复核</span>
      <span class="verdict" :class="evidence.voted_up ? 'up' : 'down'">
        {{ evidence.voted_up ? '👍 推荐' : '👎 不推荐' }}
      </span>
      <span class="tag gray">{{ langName(evidence.language_std) }}</span>
      <span class="tag gray">{{ phaseText }}</span>
      <span v-if="editNote" class="tag gray">{{ editNote }}</span>
      <span class="muted">{{ fmtTime(evidence.created_at) }} UTC</span>
      <span class="muted">评测 #{{ evidence.review_id }}</span>
      <span class="right">
        <a v-if="srcUrl" class="src-link" :href="srcUrl" target="_blank" rel="noopener">
          在 Steam 打开原文 →
        </a>
        <span v-else class="src-link muted">原文链接不可用</span>
      </span>
    </div>
    <div class="evi-body">{{ evidence.evidence }}</div>
  </div>
</template>
