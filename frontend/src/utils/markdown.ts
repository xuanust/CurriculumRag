/**
 * 零依赖且防 XSS 的轻量 Markdown 渲染器
 * - 职责：将结构化问答文本安全转义后渲染为 HTML，支持标题、GFM 表格、引用块、列表、分割线、行内代码、加粗、高亮（==text==）及可点击溯源引用上标（[n]）。
 * - 上下游依赖：无外部依赖；配合 `styles/main.css`（.cite-sup）与 `views/ChatView.vue` 的 `.md-*` 样式及点击事件委托使用。
 */

/** HTML 特殊字符转义，防止回答内容引入 XSS 注入 */
function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/** 渲染行内语法：代码保护、高亮、加粗与溯源引用角标按钮 */
function renderInline(escaped: string): string {
  // 1. 先占位保护行内代码，避免其内部的 **、==、[n] 被误解析
  const codeTokens: string[] = []
  let s = escaped.replace(/`([^`\n]+)`/g, (_m, code) => {
    const idx = codeTokens.length
    codeTokens.push(`<code class="md-code">${code}</code>`)
    return `\u0000CODE${idx}\u0000`
  })

  // 2. 高亮标记 ==text==
  s = s.replace(/==([^=\n]+)==/g, '<mark class="md-mark">$1</mark>')

  // 3. 加粗 **text** 与 __text__
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong class="md-strong">$1</strong>')
  s = s.replace(/__([^_\n]+)__/g, '<strong class="md-strong">$1</strong>')

  // 4. 可溯源引用上标按钮 [n]（通过 data-cite-idx 供外层事件委托定位证据抽屉）
  s = s.replace(
    /\[(\d+)\]/g,
    '<button type="button" class="cite-sup" data-cite-idx="$1">[$1]</button>',
  )

  // 5. 还原行内代码占位符
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_m, i) => codeTokens[Number(i)] || '')
  return s
}

/** 拆分单行 GFM 表格单元格并去除首尾竖线与空白 */
function splitTableCells(line: string): string[] {
  let trimmed = line.trim()
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1)
  if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1)
  return trimmed.split('|').map((c) => c.trim())
}

/** 判断某行是否为合法的 GFM 表格分隔行（如 |---|:---:|） */
function isTableSeparator(line: string): boolean {
  const cells = splitTableCells(line)
  if (cells.length === 0) return false
  return cells.every((c) => /^:?-{2,}:?$/.test(c))
}

/** 解析 GFM 表格分隔行中的列对齐方式 */
function parseTableAlign(sepLine: string): Array<'left' | 'center' | 'right'> {
  return splitTableCells(sepLine).map((c) => {
    const left = c.startsWith(':')
    const right = c.endsWith(':')
    if (left && right) return 'center'
    if (right) return 'right'
    return 'left'
  })
}

/** 将原始 Markdown 文本安全转换为可供 `v-html` 渲染的 HTML 字符串 */
export function renderMarkdownHtml(raw: string): string {
  if (!raw) return ''
  const escapedLines = escapeHtml(raw.replace(/\r\n/g, '\n')).split('\n')
  const out: string[] = []
  let i = 0

  while (i < escapedLines.length) {
    const line = escapedLines[i]
    const trimmed = line.trim()

    // 空行
    if (!trimmed) {
      i++
      continue
    }

    // 水平分割线
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push('<hr class="md-hr" />')
      i++
      continue
    }

    // 标题（# 至 ####）
    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/)
    if (hMatch) {
      const level = hMatch[1].length
      const tag = level === 1 ? 'h2' : level === 2 ? 'h3' : level === 3 ? 'h4' : 'h5'
      out.push(`<${tag} class="md-h${level}">${renderInline(hMatch[2].trim())}</${tag}>`)
      i++
      continue
    }

    // GFM 表格：表头行 + 分隔行 + 数据行
    if (
      trimmed.includes('|') &&
      i + 1 < escapedLines.length &&
      escapedLines[i + 1].trim().includes('|') &&
      isTableSeparator(escapedLines[i + 1])
    ) {
      const headers = splitTableCells(line)
      const aligns = parseTableAlign(escapedLines[i + 1])
      i += 2
      const bodyRows: string[][] = []
      while (i < escapedLines.length && escapedLines[i].trim().includes('|')) {
        const rowLine = escapedLines[i].trim()
        if (!rowLine) break
        bodyRows.push(splitTableCells(rowLine))
        i++
      }
      const thead =
        '<thead><tr>' +
        headers
          .map(
            (h, idx) =>
              `<th style="text-align:${aligns[idx] || 'left'}">${renderInline(h)}</th>`,
          )
          .join('') +
        '</tr></thead>'
      const tbody =
        bodyRows.length > 0
          ? '<tbody>' +
            bodyRows
              .map(
                (cells) =>
                  '<tr>' +
                  headers
                    .map(
                      (_h, idx) =>
                        `<td style="text-align:${aligns[idx] || 'left'}">${renderInline(
                          cells[idx] ?? '',
                        )}</td>`,
                    )
                    .join('') +
                  '</tr>',
              )
              .join('') +
            '</tbody>'
          : ''
      out.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`)
      continue
    }

    // 引用块（"> " 经转义后为 "&gt; " 或 "&gt;"）
    if (/^&gt;(?:\s|$)/.test(trimmed)) {
      const qLines: string[] = []
      while (i < escapedLines.length && /^&gt;(?:\s|$)/.test(escapedLines[i].trim())) {
        qLines.push(escapedLines[i].trim().replace(/^&gt;\s?/, ''))
        i++
      }
      out.push(
        `<blockquote class="md-quote">${qLines.map((l) => renderInline(l)).join('<br/>')}</blockquote>`,
      )
      continue
    }

    // 无序列表（- / * / +）
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < escapedLines.length && /^[-*+]\s+/.test(escapedLines[i].trim())) {
        items.push(escapedLines[i].trim().replace(/^[-*+]\s+/, ''))
        i++
      }
      out.push(
        `<ul class="md-list">${items.map((it) => `<li>${renderInline(it)}</li>`).join('')}</ul>`,
      )
      continue
    }

    // 有序列表（1. ）
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < escapedLines.length && /^\d+\.\s+/.test(escapedLines[i].trim())) {
        items.push(escapedLines[i].trim().replace(/^\d+\.\s+/, ''))
        i++
      }
      out.push(
        `<ol class="md-list">${items.map((it) => `<li>${renderInline(it)}</li>`).join('')}</ol>`,
      )
      continue
    }

    // 普通段落（遇空行或下一个块级语法时截断）
    const pLines: string[] = []
    while (i < escapedLines.length) {
      const cur = escapedLines[i]
      const ct = cur.trim()
      if (!ct) break
      if (
        pLines.length > 0 &&
        (/^(#{1,4})\s+/.test(ct) ||
          /^&gt;(?:\s|$)/.test(ct) ||
          /^[-*+]\s+/.test(ct) ||
          /^\d+\.\s+/.test(ct) ||
          /^(?:-{3,}|\*{3,}|_{3,})$/.test(ct) ||
          (ct.includes('|') &&
            i + 1 < escapedLines.length &&
            escapedLines[i + 1].trim().includes('|') &&
            isTableSeparator(escapedLines[i + 1])))
      ) {
        break
      }
      pLines.push(cur)
      i++
    }
    out.push(`<p class="md-p">${pLines.map((l) => renderInline(l)).join('<br/>')}</p>`)
  }

  return out.join('')
}
