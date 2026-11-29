<script setup>
import { computed, ref, watch } from 'vue'
import { artStyle, initialOf } from '../lib/art'

const props = defineProps({
  appid: { type: [String, Number], required: true },
  name: { type: String, default: '' },
  variant: { type: String, default: 'header' },
  eager: { type: Boolean, default: false },
})

const failed = ref(false)
const src = computed(() =>
  `${import.meta.env.BASE_URL}game-art/${encodeURIComponent(props.appid)}/${props.variant}.jpg`
)
watch(src, () => { failed.value = false })
</script>

<template>
  <span class="game-artwork" :style="{ background: artStyle(appid) }">
    <img
      v-if="!failed"
      :key="src"
      :src="src"
      :alt="name ? name + ' 游戏图片' : ''"
      :loading="eager ? 'eager' : 'lazy'"
      decoding="async"
      @error="failed = true"
    />
    <span v-else class="game-artwork-fallback" :aria-label="name">{{ initialOf(name) }}</span>
  </span>
</template>
