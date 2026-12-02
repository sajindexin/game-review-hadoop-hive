<script setup>
import { ref } from 'vue'
import { savePiModelConfig } from '../api'

const props = defineProps({ config: { type: Object, required: true } })
const emit = defineEmits(['saved', 'cancel'])
const model = ref(props.config.model || '')
const endpoint = ref(props.config.endpoint || '')
const apiKey = ref('')
const saving = ref(false)
const error = ref('')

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
  <form class="model-settings" @submit.prevent="save">
    <header>
      <h2>模型配置</h2>
      <p>连接兼容 OpenAI Chat Completions 的模型服务。</p>
    </header>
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
    <p class="model-hint">端点支持 API 基础地址或完整的 Chat Completions 地址。更换端点时需填写对应的 Key。</p>
    <p v-if="error" role="alert" class="model-error">{{ error }}</p>
    <div class="model-buttons">
      <button type="submit" class="btn btn-green" :disabled="saving">{{ saving ? '正在保存…' : '保存配置' }}</button>
      <button type="button" class="btn model-cancel" :disabled="saving" @click="emit('cancel')">取消</button>
    </div>
  </form>
</template>

<style scoped>
.model-settings { padding: 18px; margin: 0 0 18px; background: #182838; border: 1px solid #344d61; border-radius: 5px; }
.model-settings h2 { margin: 0 0 5px; color: #e6edf3; font-size: 18px; }
.model-settings p { margin: 0 0 16px; color: #9aafbe; font-size: 13px; }
.model-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr); gap: 12px; }
.model-fields label { display: grid; gap: 7px; font-size: 13px; color: #d7e0eb; }
.model-fields input { width: 100%; min-width: 0; background: #101d2b; color: #e6edf3; border: 1px solid #3b5368; border-radius: 4px; padding: 9px 10px; font: inherit; }
.model-fields input:focus { outline: 1px solid #67a9d1; }
.model-settings .model-hint { margin: 10px 0 16px; }
.model-settings .model-error { color: #ffc2b3; margin-bottom: 12px; }
.model-buttons { display: flex; flex-wrap: wrap; gap: 8px; }
.model-cancel { background: #263d50; border: 1px solid #3e5b71; color: #c5d9e9; }
.model-buttons button:disabled { opacity: 0.5; cursor: not-allowed; }
@media (max-width: 780px) { .model-fields { grid-template-columns: minmax(0, 1fr); } }
</style>
