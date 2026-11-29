<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import SubNav from '../components/SubNav.vue'
import LineChart from '../components/LineChart.vue'
import BarChart from '../components/BarChart.vue'
import EvidenceCard from '../components/EvidenceCard.vue'
import ReviewCard from '../components/ReviewCard.vue'
import { loadReviews, loadVersionPage } from '../api'
import { artStyle, initialOf } from '../lib/art'
import { fmtDate, fmtDelta, fmtInt, fmtPct, langName, statusText } from '../lib/format'

const route = useRoute()
const router = useRouter()

const patch = ref(null)
const loading = ref(true)
const notFound = ref(false)
const loadError = ref(false)
let versionRequest = 0

const lang = ref('all')
const phaseFilter = ref('all')
const verdictFilter = ref('all')
const reviewLanguage = ref('all')
const reviewOffset = ref(0)
const reviewResult = ref(null)
const reviewLoading = ref(false)
const reviewError = ref('')
const reviewLanguages = ref(['all', 'chinese', 'en', 'zh-Hans', 'zh-Hant'])
const reviewReload = ref(0)
const REVIEW_PAGE_SIZE = 10
const activeTab = ref('overview')
const openItem = ref(null)

const TABS = [
  { key: 'overview', label: '概览' },
  { key: 'items', label: '改动条目' },
  { key: 'reviews', label: '评测列表' },
  { key: 'ask', label: '问答入口' },
]

const p = computed(() => patch.value?.version || {})
const items = computed(() => (patch.value?.changes || []).map((item) => ({
  ...item,
  aliases: [...new Set([...item.aliases_zh, ...item.aliases_en])],
})))
const announcementUrl = computed(() =>
  [p.value.source_url, p.value.steam_announcement_url, p.value.changelog_url].find(isHttpUrl)
)

/* ------------------------------------------------------------ 数据加载 */

function isHttpUrl(value) {
  return typeof value === 'string' && /^https?:\/\/[^\s]+$/i.test(value)
}

async function boot() {
  const request = ++versionRequest
  loading.value = true
  notFound.value = false
  loadError.value = false
  patch.value = null
  openItem.value = null
  lang.value = 'all'
  phaseFilter.value = 'all'
  verdictFilter.value = 'all'
  reviewLanguage.value = 'all'
  reviewOffset.value = 0
  reviewLanguages.value = ['all', 'chinese', 'en', 'zh-Hans', 'zh-Hant']
  activeTab.value = 'overview'

  try {
    const result = await loadVersionPage(route.params.patchId || 'latest')
    if (request !== versionRequest) return
    patch.value = result
    document.title = `${p.value.title_zh || p.value.patch_name} · ${p.value.game} · Steam 评测分析台`
  } catch (error) {
    if (request !== versionRequest) return
    notFound.value = error.status === 404
    loadError.value = !notFound.value
  } finally {
    if (request === versionRequest) loading.value = false
  }
  if (request === versionRequest && patch.value) await selectFromQuery()
}

async function selectFromQuery() {
  if (!patch.value) return
  const tab = route.query.tab
  const item = route.query.item
  const review = route.query.review
  if (item) {
    openItem.value = item
    activeTab.value = 'items'
    await nextTick()
    if (review) document.getElementById(`quote-${item}-${review}`)?.scrollIntoView({ block: 'center' })
  } else {
    activeTab.value = TABS.some((entry) => entry.key === tab) ? tab : 'overview'
  }
}

watch(() => route.params.patchId, boot, { immediate: true })
watch(() => [route.query.tab, route.query.item, route.query.review], selectFromQuery)

/* ------------------------------------------------------------ 概览 */

const percent = (rate) => rate == null ? null : rate * 100
const countReviews = (phases) =>
  Object.values(phases || {}).reduce((sum, phase) => sum + phase.reviews, 0)
const statsNow = computed(() => patch.value?.statistics[lang.value])
const statsAll = computed(() => patch.value?.statistics.all)
const deltaNow = computed(() => statsNow.value?.change_percentage_points ?? null)
const deltaAll = computed(() => statsAll.value?.change_percentage_points ?? null)

const statCards = computed(() => {
  const phases = statsNow.value?.phases || {}
  const b = phases.before || {}
  const r = phases.release || {}
  const a = phases.after || {}
  const d = deltaNow.value
  return [
    { label: '更新前推荐率', value: fmtPct(percent(b.rate), 1), foot: `${fmtInt(b.reviews)} 条 · 前 14 天` },
    { label: '更新日推荐率', value: fmtPct(percent(r.rate), 1), foot: `${fmtInt(r.reviews)} 条 · 当日` },
    { label: '更新后推荐率', value: fmtPct(percent(a.rate), 1), foot: `${fmtInt(a.reviews)} 条 · 后 14 天` },
    {
      label: '净变化',
      value: fmtDelta(d),
      unit: d == null ? '' : 'pp',
      foot: `Hive · 窗口内 ${fmtInt(countReviews(phases))} 条`,
      cls: d == null ? '' : d >= 0 ? 'pos' : 'neg',
    },
  ]
})

const LANGS = [
  ['all', '全部语种'],
  ['chinese', '简中 + 繁中'],
  ['en', '英语'],
]

const trendPoints = computed(() => (statsNow.value?.daily || []).map((row) => ({
  offset: row.day_offset,
  date: row.utc_date,
  reviews: row.reviews,
  rate: row.reviews > 0 ? percent(row.recommended / row.reviews) : null,
})))

const chartFoot = computed(() => {
  const valid = trendPoints.value.filter((x) => x.rate != null)
  if (!valid.length) return '该语种样本不足'
  const peak = valid.reduce((m, x) => (x.reviews > m.reviews ? x : m), valid[0])
  const lo = valid.reduce((m, x) => (x.rate < m.rate ? x : m), valid[0])
  return `峰值 ${peak.date}（${fmtInt(peak.reviews)} 条）· 低点 ${lo.date}（${fmtPct(lo.rate, 1)}）`
})

const phaseCards = computed(() => {
  const s = statsNow.value?.phases || {}
  return [
    { key: 'before', name: '更新前 14 天', d: s.before },
    { key: 'release', name: '更新当日', d: s.release },
    { key: 'after', name: '更新后 14 天', d: s.after },
  ]
})

const langRows = computed(() => LANGS.slice(1).map(([language]) => {
  const stats = patch.value.statistics[language]
  return {
    lang: language,
    before_rate: percent(stats.phases.before.rate),
    after_rate: percent(stats.phases.after.rate),
    delta: stats.change_percentage_points,
  }
}).filter((row) => row.delta != null))

/* ------------------------------------------------------------ 改动条目 */

const quotesFor = (itemId) => (patch.value?.quotes || [])
  .filter((quote) => quote.item_id === itemId)
  .map((quote) => ({
    ...quote,
    url: isHttpUrl(quote.steam_review_url) ? quote.steam_review_url : '',
    created_at: quote.created_ts ? new Date(quote.created_ts * 1000).toISOString().replace('T', ' ') : '',
  }))

const toggleItem = (id) => {
  openItem.value = openItem.value === id ? null : id
}

const itemHitCount = computed(() => items.value.filter((i) => i.zh_rule_hits > 0).length)

/* ------------------------------------------------------------ Hive 评测列表 */

const shownReviews = computed(() => reviewResult.value?.reviews || [])
const reviewCount = computed(() => {
  if (!reviewResult.value || !shownReviews.value.length) return ''
  const start = reviewResult.value.offset + 1
  return `第 ${fmtInt(start)}–${fmtInt(start + shownReviews.value.length - 1)} 条`
})

const reviewLanguageOptions = computed(() =>
  [...new Set([...reviewLanguages.value, reviewLanguage.value])]
)

function goToReviewPage(offset) {
  reviewOffset.value = offset
  nextTick(() => document.querySelector('.review-toolbar')?.scrollIntoView({ block: 'start' }))
}

watch([phaseFilter, verdictFilter, reviewLanguage], () => {
  reviewOffset.value = 0
}, { flush: 'sync' })

// Hive 扫描耗时较长，同一页面一次只执行一个查询，跳过已失效的筛选请求。
let reviewQueue = Promise.resolve()

watch(
  [() => p.value.patch_id, activeTab, phaseFilter, verdictFilter, reviewLanguage, reviewOffset, reviewReload],
  ([patchId, tab, phase, verdict, language, offset], previous, onCleanup) => {
    let stale = false
    onCleanup(() => { stale = true })
    reviewResult.value = null
    reviewError.value = ''
    reviewLoading.value = false
    if (!patchId || tab !== 'reviews') return
    reviewLoading.value = true
    const appid = p.value.appid
    reviewQueue = reviewQueue.then(async () => {
      if (stale) return
      try {
        const result = await loadReviews(patchId, {
          appid,
          phase,
          verdict,
          language_group: language,
          offset,
          limit: REVIEW_PAGE_SIZE,
        })
        if (stale) return
        reviewResult.value = result
        reviewLanguages.value = ['all', ...result.available_language_groups.filter((code) => code !== 'all')]
      } catch (e) {
        if (!stale) reviewError.value = e.message
      } finally {
        if (!stale) reviewLoading.value = false
      }
    })
  }
)

/* ------------------------------------------------------------ 问答入口 */

const askQuestions = computed(() => {
  const title = p.value.title_zh || p.value.patch_name
  return [
    `${title} 更新后口碑变化如何？`,
    '中文玩家对这次更新的评价和英文玩家差多少？',
    '这次更新里哪一项改动被提到最多？',
    '帮我找几条不推荐的评测看看问题在哪。',
    '玩家主要在讨论什么？',
    '更新后哪些方面的负面反馈增加了？',
  ]
})

const askIntro = computed(
  () =>
    `已载入 ${p.value.game}「${p.value.title_zh || p.value.patch_name}」的窗口统计，` +
    `可以直接问推荐率变化、语种差异或改动条目的讨论情况。`
)

const askLink = (q) =>
  '/ask?patch=' + encodeURIComponent(p.value.patch_id) + '&q=' + encodeURIComponent(q)

/* ------------------------------------------------------------ 导航与标签 */

const gameVersionCount = computed(() => {
  return patch.value ? `${patch.value.game_version_count} 个版本窗口` : ''
})

const navItems = computed(() => [
  { label: '商店', to: '/' },
  { label: '版本更新', to: { path: '/', hash: '#patches' } },
  { label: p.value.game || '', to: '/?q=' + encodeURIComponent(p.value.game || '') },
  { label: p.value.title_zh || p.value.patch_name || '', active: true },
  { label: 'Agent 问答', to: '/ask?patch=' + encodeURIComponent(p.value.patch_id || '') },
])

function setTab(key) {
  activeTab.value = key
  const query = { ...route.query, tab: key === 'overview' ? undefined : key }
  if (key !== 'items') {
    delete query.item
    delete query.review
  }
  router.replace({ query })
}
</script>

<template>
  <SubNav :items="navItems" :meta="gameVersionCount" />

  <main class="wrap">
    <div v-if="notFound" class="empty" style="margin-top: 40px">
      找不到版本「{{ route.params.patchId }}」的数据。<router-link to="/">返回总览</router-link>
    </div>

    <div v-else-if="loading" class="empty" style="margin-top: 40px">正在从 Hive 加载版本数据…</div>

    <div v-else-if="loadError" class="empty" style="margin-top: 40px">
      Hive 版本数据加载失败。<button class="btn btn-ghost btn-sm" @click="boot">重新加载</button>
    </div>

    <template v-else-if="patch">
      <div class="breadcrumbs">
        <router-link to="/">全部游戏</router-link><span class="sep">›</span>
        <router-link :to="{ path: '/', query: { q: p.game } }">{{ p.game }}</router-link>
        <span class="sep">›</span>
        <span>{{ p.title_zh || p.patch_name }}</span>
      </div>

      <!-- 游戏页头 -->
      <section class="game-header">
        <div class="cover">
          <div class="cover-art" :style="{ background: artStyle(p.appid, 120) }"></div>
          <div class="cover-initial">{{ initialOf(p.game) }}</div>
          <div class="cover-word">
            <div class="kicker">{{ p.game }}</div>
            <div class="title">{{ p.title_zh || p.patch_name }}</div>
            <div class="sub">{{ p.patch_name }} · {{ fmtDate(p.release_date) }}</div>
          </div>
          <div class="thumb-strip"><span></span><span></span><span></span><span></span></div>
        </div>

        <div class="game-info">
          <h2 class="game-title">{{ p.game }}</h2>
          <h1 class="patch-title">{{ p.title_zh || p.patch_name }}</h1>
          <div class="patch-sub">
            {{ p.patch_name }} · 发布于 {{ fmtDate(p.release_date) }} ·
            {{ statusText(deltaAll) }}
          </div>

          <div class="tag-row">
            <span class="tag">{{ p.platform || 'PC / Steam' }}</span>
            <span class="tag gray">AppID {{ p.appid }}</span>
            <span class="tag gray">{{ items.length }} 项改动</span>
            <span v-if="deltaAll != null" class="tag" :class="deltaAll >= 0 ? 'up' : 'down'">
              {{ fmtDelta(deltaAll) }} pp
            </span>
          </div>

          <div class="meta-table">
            <div class="meta-row"><span class="k">更新名称</span><span class="v">{{ p.patch_name }}</span></div>
            <div class="meta-row"><span class="k">发布日期</span><span class="v">{{ fmtDate(p.release_date) }}</span></div>
            <div class="meta-row">
              <span class="k">统计窗口</span>
              <span class="v">{{ fmtDate(p.window_start) }} — {{ fmtDate(p.window_end) }}（UTC）</span>
            </div>
            <div class="meta-row">
              <span class="k">窗口评论</span>
              <span class="v">{{ fmtInt(countReviews(statsAll.phases)) }} 条（全部语种）</span>
            </div>
          </div>

          <div class="action-row">
            <a v-if="announcementUrl" class="btn btn-green" :href="announcementUrl" target="_blank" rel="noopener">
              查看原始公告
            </a>
            <router-link class="btn btn-blue" :to="'/ask?patch=' + encodeURIComponent(p.patch_id)">
              就此版本提问
            </router-link>
            <router-link
              class="btn btn-blue"
              :to="'/nlp?patch=' + encodeURIComponent(p.patch_id) + '&phase=after'"
            >
              NLP 主题洞察
            </router-link>
          </div>
          <div class="small muted mt8">{{ p.selection_note }}</div>
        </div>
      </section>

      <!-- 标签页 -->
      <div class="tabs">
        <button
          v-for="t in TABS"
          :key="t.key"
          :class="{ active: activeTab === t.key }"
          @click="setTab(t.key)"
        >
          {{ t.label }}
        </button>
      </div>

      <!-- 概览 -->
      <section v-show="activeTab === 'overview'" class="tab-panel active">
        <div class="stat-grid">
          <div v-for="c in statCards" :key="c.label" class="stat-card" :class="c.cls">
            <div class="label">{{ c.label }}</div>
            <div class="value">{{ c.value }} <small v-if="c.unit">{{ c.unit }}</small></div>
            <div class="foot">{{ c.foot }}</div>
          </div>
        </div>

        <div class="panel">
          <h3 class="panel-title">
            推荐率趋势
            <span class="hint">窗口 −14 ～ +14 天，虚线为更新日</span>
            <span class="right flex">
              <button
                v-for="[k, label] in LANGS"
                :key="k"
                class="chip"
                :class="{ on: lang === k }"
                :aria-pressed="lang === k"
                @click="lang = k"
              >
                {{ label }}
              </button>
            </span>
          </h3>
          <LineChart :points="trendPoints" />
          <div class="chart-legend">
            <span><i></i>每日推荐率</span>
            <span><i class="dash"></i>更新日</span>
            <span class="muted">{{ chartFoot }}</span>
          </div>
        </div>

        <div class="panel">
          <h3 class="panel-title">
            每日评论量
            <span class="hint">{{ langName(lang) }} · 29 天</span>
          </h3>
          <BarChart :points="trendPoints" />
        </div>

        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 16px">
          <div class="panel">
            <h3 class="panel-title">三阶段对比 <span class="hint">更新前 / 更新日 / 更新后</span></h3>
            <div class="phase-grid">
              <div v-for="ph in phaseCards" :key="ph.key" class="phase-card">
                <div class="name">{{ ph.name }}</div>
                <template v-if="ph.d">
                  <div class="rate">{{ fmtPct(percent(ph.d.rate), 1) }}</div>
                  <div class="cnt">{{ fmtInt(ph.d.reviews) }} 条评价 · 推荐 {{ fmtInt(ph.d.recommended) }}</div>
                  <div class="bar-bg">
                    <div
                      class="bar-fill"
                      :style="{ width: (percent(ph.d.rate) || 0) + '%' }"
                    ></div>
                  </div>
                </template>
                <div v-else class="rate">—</div>
              </div>
            </div>
          </div>

          <div class="panel">
            <h3 class="panel-title">分语种口碑变化 <span class="hint">灰色为更新前，蓝色为更新后</span></h3>
            <div v-if="!langRows.length" class="empty">该版本没有可用的分语种统计</div>
            <div v-for="r in langRows" :key="r.lang" class="lang-row">
              <span class="lname">{{ langName(r.lang) }}</span>
              <span class="track">
                <span class="before" :style="{ left: 0, width: r.before_rate + '%', opacity: 0.5 }"></span>
                <span class="after" :style="{ left: 0, width: r.after_rate + '%', opacity: 0.85 }"></span>
              </span>
              <span class="delta" :class="r.delta > 0 ? 'pos' : r.delta < 0 ? 'neg' : ''">
                {{ fmtDelta(r.delta) }} pp
              </span>
            </div>
          </div>
        </div>
      </section>

      <!-- 改动条目 -->
      <section v-show="activeTab === 'items'" class="tab-panel active">
        <div class="panel">
          <h3 class="panel-title">
            版本改动条目
            <span class="hint">29 天窗口 · 中文 NLP 规则命中次数与各语种已复核引文</span>
          </h3>

          <div v-if="!items.length" class="empty">该版本没有登记改动条目</div>

          <div
            v-for="it in items"
            :key="it.item_id"
            class="item-block"
            :class="{ open: openItem === it.item_id }"
          >
            <div
              class="item-card"
              role="button"
              tabindex="0"
              :aria-expanded="openItem === it.item_id"
              @click="toggleItem(it.item_id)"
              @keydown.enter.prevent="toggleItem(it.item_id)"
              @keydown.space.prevent="toggleItem(it.item_id)"
            >
              <div class="idx">{{ it.item_id }}</div>
              <div>
                <div class="t">
                  {{ it.title }}
                  <span class="muted small">{{ it.title_en }}</span>
                </div>
                <div class="d">{{ it.description }}</div>
                <div class="words">
                  <span v-if="it.section" class="tag">{{ it.section }}</span>
                  <span v-for="w in (it.aliases || []).slice(0, 5)" :key="w" class="tag gray">{{ w }}</span>
                </div>
              </div>
              <div class="metric">
                <div class="n">{{ fmtInt(it.zh_rule_hits) }}</div>
                <div class="u">中文 NLP 规则命中次数</div>
                <div class="toggle">已复核引文 {{ fmtInt(it.verified_quote_count) }} 条 · {{ openItem === it.item_id ? '收起 ▲' : '展开 ▼' }}</div>
              </div>
            </div>

            <div v-if="openItem === it.item_id" class="evi-list">
              <div class="evi-title">已复核引文（{{ quotesFor(it.item_id).length }} 条）</div>
              <EvidenceCard
                v-for="e in quotesFor(it.item_id)"
                :key="e.review_id"
                :evidence="e"
                :appid="p.appid"
              />
              <div v-if="!quotesFor(it.item_id).length" class="empty small">暂无已复核引文</div>
            </div>
          </div>
        </div>

        <div class="panel">
          <h3 class="panel-title">窗口说明</h3>
          <div class="muted small">
            {{ items.length }} 项改动中，有 {{ itemHitCount }} 项在中文评测中命中规则。
            规则命中次数合计更新前 14 天、发布当日和更新后 14 天。已复核引文另按各语种的原文计数，
            包括使用不同措辞的评测。展开条目即可查看原句和 Steam 链接。
          </div>
        </div>
      </section>

      <!-- 评测列表 -->
      <section v-show="activeTab === 'reviews'" class="tab-panel active">
        <div class="review-toolbar">
          <button
            v-for="opt in [
              ['all', '全部阶段'],
              ['before', '更新前'],
              ['release', '更新日'],
              ['after', '更新后'],
            ]"
            :key="'p' + opt[0]"
            class="chip"
            :class="{ on: phaseFilter === opt[0] }"
            :aria-pressed="phaseFilter === opt[0]"
            data-filter="phase"
            :data-value="opt[0]"
            @click="phaseFilter = opt[0]"
          >
            {{ opt[1] }}
          </button>
          <span style="width: 10px"></span>
          <button
            v-for="opt in [
              ['all', '全部评价'],
              ['up', '推荐'],
              ['down', '不推荐'],
            ]"
            :key="'v' + opt[0]"
            class="chip"
            :class="{ on: verdictFilter === opt[0] }"
            :aria-pressed="verdictFilter === opt[0]"
            data-filter="verdict"
            :data-value="opt[0]"
            @click="verdictFilter = opt[0]"
          >
            {{ opt[1] }}
          </button>
          <label class="small muted">
            语种
            <select v-model="reviewLanguage" class="chip review-language" aria-label="评测语种">
              <option v-for="code in reviewLanguageOptions" :key="code" :value="code">
                {{ langName(code) }}
              </option>
            </select>
          </label>
          <span class="spacer" style="margin-left: auto"></span>
          <span class="muted small">{{ reviewCount }}</span>
        </div>

        <div v-if="reviewLoading" class="empty" role="status">正在从 Hive 查询评测…</div>
        <div v-else-if="reviewError" class="empty" role="alert">
          {{ reviewError }}
          <button class="btn btn-ghost btn-sm" @click="reviewReload += 1">重试</button>
        </div>
        <div v-else-if="!shownReviews.length" class="empty">当前筛选条件下没有评测</div>
        <ReviewCard
          v-for="c in shownReviews"
          :key="c.review_id"
          :comment="c"
          :appid="p.appid"
        />

        <div v-if="!reviewLoading && reviewResult" class="flex" style="justify-content: center; margin-top: 12px">
          <button
            :disabled="reviewOffset === 0"
            class="btn btn-ghost btn-sm"
            @click="goToReviewPage(reviewOffset - REVIEW_PAGE_SIZE)"
          >
            上一页
          </button>
          <span class="small muted">第 {{ reviewOffset / REVIEW_PAGE_SIZE + 1 }} 页</span>
          <button
            :disabled="!reviewResult.has_more"
            class="btn btn-ghost btn-sm"
            @click="goToReviewPage(reviewOffset + REVIEW_PAGE_SIZE)"
          >
            下一页
          </button>
        </div>
        <div class="small muted mt8" style="text-align: center">
          数据源：Hive game_reviews.reviews_v1 · UTC 发表时间 · 按发表时间从新到旧
        </div>
      </section>

      <!-- 问答入口 -->
      <section v-show="activeTab === 'ask'" class="tab-panel active">
        <div class="panel">
          <h3 class="panel-title">
            就这个版本提问 <span class="hint">问答基于当前版本的统计口径与评测样本</span>
          </h3>
          <div class="muted" style="margin-bottom: 12px">{{ askIntro }}</div>
          <div class="action-row">
            <router-link v-for="q in askQuestions" :key="q" class="chip" :to="askLink(q)">{{ q }}</router-link>
          </div>
          <div class="mt16">
            <router-link class="btn btn-blue" :to="'/ask?patch=' + encodeURIComponent(p.patch_id)">
              打开完整问答页
            </router-link>
          </div>
        </div>

        <div class="panel">
          <h3 class="panel-title">这个数据怎么来的</h3>
          <ul class="muted small" style="margin: 0; padding-left: 18px; line-height: 2">
            <li>评测清洗：BBCode / HTML 标记剥离、换行折叠、非法记录剔除（口径见交付包 FIELD_DICTIONARY）。</li>
            <li>窗口：更新日前 14 天、更新当日、更新后 14 天，按 UTC 日期切分。</li>
            <li>推荐率：voted_up 为 true 的评论数 ÷ 窗口内有效评论数，缺失 voted_up 不计入。</li>
            <li>改动统计按条目分别列出窗口内中文 NLP 规则的命中次数，以及各语种中已核对原文的引文条数。</li>
          </ul>
        </div>
      </section>
    </template>
  </main>
</template>

<style scoped>
.item-card .idx {
  width: auto;
  min-width: 34px;
  padding-inline: 5px;
  justify-self: start;
}
@media (min-width: 640px) {
  .item-block .item-card {
    grid-template-columns: max-content minmax(0, 1fr) max-content;
  }
}
@media (max-width: 639px) {
  .item-block .item-card {
    grid-template-columns: minmax(0, 1fr) max-content;
  }
  .item-card .idx {
    grid-column: 1 / -1;
  }
}
</style>
