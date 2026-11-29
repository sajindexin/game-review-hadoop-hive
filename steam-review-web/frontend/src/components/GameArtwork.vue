<script setup>
import { computed, ref, watch } from 'vue'
import { artStyle, initialOf } from '../lib/art'
import patchArtwork from '../lib/patch-artwork.json'

const props = defineProps({
  appid: { type: [String, Number], required: true },
  name: { type: String, default: '' },
  variant: { type: String, default: 'header' },
  patchId: { type: String, default: '' },
  eager: { type: Boolean, default: false },
})

const failed = ref(false)
const patchFailed = ref(false)
const gameSrc = computed(() =>
  `${import.meta.env.BASE_URL}game-art/${encodeURIComponent(props.appid)}/${props.variant}.jpg`
)
const patchSrc = computed(() => {
  const artwork = patchArtwork[props.patchId]
  return artwork?.image_url && String(artwork.appid) === String(props.appid)
    ? `${import.meta.env.BASE_URL}patch-art/${encodeURIComponent(props.patchId)}.jpg`
    : ''
})
const usePatch = computed(() => Boolean(patchSrc.value) && !patchFailed.value)
const src = computed(() => usePatch.value ? patchSrc.value : gameSrc.value)
watch([gameSrc, patchSrc], () => {
  failed.value = false
  patchFailed.value = false
})

function onError() {
  if (usePatch.value) {
    patchFailed.value = true
  } else {
    failed.value = true
  }
}
</script>

<template>
  <span class="game-artwork" :class="{ 'is-patch-art': usePatch }" :style="{ background: usePatch ? '#0f1620' : artStyle(appid) }">
    <img
      v-if="!failed"
      :key="src"
      :src="src"
      :alt="name ? name + (usePatch ? ' 更新公告图片' : ' 游戏图片') : ''"
      :loading="eager ? 'eager' : 'lazy'"
      decoding="async"
      @error="onError"
    />
    <span v-else class="game-artwork-fallback" :aria-label="name">{{ initialOf(name) }}</span>
  </span>
</template>
