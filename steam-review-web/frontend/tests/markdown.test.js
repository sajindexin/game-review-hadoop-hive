import assert from 'node:assert/strict'
import { test } from 'node:test'
import { renderMarkdown } from '../src/lib/markdown.js'

test('renders analysis headings, lists, tables and SQL', () => {
  const html = renderMarkdown([
    '## 分析结果',
    '',
    '- **推荐率**：90%',
    '',
    '| 游戏 | 推荐率 |',
    '| --- | ---: |',
    '| CS2 | 90% |',
    '',
    '```sql',
    'SELECT COUNT(*) FROM game_reviews.reviews_v1',
    '```',
  ].join('\n'))

  assert.match(html, /<h2>分析结果<\/h2>/)
  assert.match(html, /<ul>.*<strong>推荐率<\/strong>/s)
  assert.match(html, /<div class="markdown-table"><table>.*<td>CS2<\/td>.*<\/table>\s*<\/div>/s)
  assert.match(html, /<pre><code class="language-sql">SELECT COUNT/)
})

test('escapes source markup and opens reference links with isolation', () => {
  const html = renderMarkdown('评测原文：<button>示例</button>\n\n[Steam](https://store.steampowered.com/app/730/)')

  assert.ok(html.includes('&lt;button&gt;示例&lt;/button&gt;'))
  assert.ok(!html.includes('<button>'))
  assert.match(html, /<a href="https:\/\/store\.steampowered\.com\/app\/730\/" target="_blank" rel="noopener noreferrer">Steam<\/a>/)
})

test('renders incomplete streaming code fences and completed messages', () => {
  const partial = '```sql\nSELECT appid'
  assert.match(renderMarkdown(partial), /<pre><code class="language-sql">SELECT appid/)
  assert.match(renderMarkdown(partial + '\n```\n\n**完成**'), /<strong>完成<\/strong>/)
})
