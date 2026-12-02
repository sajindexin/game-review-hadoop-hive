<script setup>
import { ref, watch } from 'vue'
import { savePiModelConfig } from '../api'

const props = defineProps({
  config: { type: Object, required: true },
  expanded: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['saved', 'cancel', 'update:expanded'])
const model = ref(props.config.model || '')
const endpoint = ref(props.config.endpoint || '')
const apiKey = ref('')
const saving = ref(false)
const error = ref('')

function resetDraft() {
  model.value = props.config.model || ''
  endpoint.value = props.config.endpoint || ''
  apiKey.value = ''
  error.value = ''
}

watch(() => props.config, resetDraft)

function cancel() {
  resetDraft()
  emit('cancel')
}

async function save() {
  saving.value = true
  error.value = ''
  try {
    const result = await savePiModelConfig({ model: model.value, endpoint: endpoint.value, api_key: apiKey.value })
    apiKey.value = ''
    emit('saved', result)
  } catch (err) {
    error.value = err.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="model-settings">
    <h2>
      <button class="model-settings-heading" type="button" :aria-expanded="expanded"
        aria-controls="agent-model-settings" :disabled="busy || saving" @click="emit('update:expanded', !expanded)">
        <span>模型配置</span><span class="model-chevron" aria-hidden="true">{{ expanded ? '▴' : '▾' }}</span>
      </button>
    </h2>
    <form v-show="expanded" id="agent-model-settings" class="model-settings-form" @submit.prevent="save">
      <div class="model-fields">
        <label>模型名称
          <input v-model="model" placeholder="deepseek-chat" required maxlength="200" :disabled="saving" />
        </label>
        <label>API 端点
          <input v-model="endpoint" type="url" placeholder="https://api.deepseek.com/v1" required maxlength="2048" :disabled="saving" />
        </label>
        <label>API Key
          <input v-model="apiKey" type="password" autocomplete="new-password" maxlength="8192"
            :placeholder="config.key_configured ? '已配置，留空保留现有 Key' : '输入 API Key'" :required="!config.key_configured" :disabled="saving" />
        </label>
      </div>
      <p v-if="error" role="alert" class="model-error">{{ error }}</p>
      <div class="model-buttons">
        <button type="submit" class="btn btn-green" :disabled="saving">{{ saving ? '正在保存…' : '保存配置' }}</button>
        <button type="button" class="btn model-cancel" :disabled="saving" @click="cancel">取消</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.model-settings { margin: 0 0 18px; background: #182838; border: 1px solid #344d61; border-radius: 5px; }
.model-settings h2 { margin: 0; }
.model-settings-heading { display: flex; align-items: center; justify-content: space-between; width: 100%; padding: 13px 18px; border: 0; border-radius: 4px; background: transparent; text-align: left; color: #e6edf3; font: inherit; font-size: 16px; font-weight: 600; line-height: 1.4; cursor: pointer; }
.model-settings-heading:hover:not(:disabled) { background: #243b4d; }
.model-settings-heading:disabled { cursor: not-allowed; opacity: 0.65; }
.model-chevron { color: #9ab4c8; font-size: 16px; }
.model-settings-form { padding: 0 18px 18px; }
.model-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr); gap: 12px; }
.model-fields label { display: grid; gap: 7px; font-size: 13px; color: #d7e0eb; }
.model-fields input { width: 100%; min-width: 0; background: #101d2b; color: #e6edf3; border: 1px solid #3b5368; border-radius: 4px; padding: 9px 10px; font: inherit; }
.model-fields input:focus { outline: 1px solid #67a9d1; }
.model-settings .model-error { color: #ffc2b3; margin: 12px 0 0; font-size: 13px; }
.model-buttons { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
.model-cancel { background: #263d50; border: 1px solid #3e5b71; color: #c5d9e9; }
.model-buttons button:disabled { opacity: 0.5; cursor: not-allowed; }
@media (max-width: 780px) { .model-fields { grid-template-columns: minmax(0, 1fr); } }
</style>
