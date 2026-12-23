/** Zero-dependency XSS-safe Markdown renderer for structured QA answers. */

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function renderInline(escaped: string): string {
  // 1. Protect inline code spans first so **, ==, [n] inside code stay literal
  const codeTokens: string[] = []
  let s = escaped.replace(/`([^`\n]+)`/g, (_m, code) => {
    const idx = codeTokens.length
    codeTokens.push(`<code class="md-code">${code}</code>`)
    return `\u0000CODE${idx}\u0000`
  })

  // 2. Highlight ==text==
  s = s.replace(/==([^=\n]+)==/g, '<mark class="md-mark">$1</mark>')

  // 3. Bold **text** and __text__
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong class="md-strong">$1</strong>')
  s = s.replace(/__([^_\n]+)__/g, '<strong class="md-strong">$1</strong>')

  // 4. Traceable citation superscripts [n]
  s = s.replace(
    /\[(\d+)\]/g,
    '<button type="button" class="cite-sup" data-cite-idx="$1">[$1]</button>',
  )

  // 5. Restore inline code spans
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_m, i) => codeTokens[Number(i)] || '')
  return s
}

function splitTableCells(line: string): string[] {
  let trimmed = line.trim()
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1)
  if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1)
  return trimmed.split('|').map((c) => c.trim())
}

function isTableSeparator(line: string): boolean {
  const cells = splitTableCells(line)
  if (cells.length === 0) return false
  return cells.every((c) => /^:?-{2,}:?$/.test(c))
}

function parseTableAlign(sepLine: string): Array<'left' | 'center' | 'right'> {
  return splitTableCells(sepLine).map((c) => {
    const left = c.startsWith(':')
    const right = c.endsWith(':')
    if (left && right) return 'center'
    if (right) return 'right'
    return 'left'
  })
}

export function renderMarkdownHtml(raw: string): string {
  if (!raw) return ''
  const escapedLines = escapeHtml(raw.replace(/\r\n/g, '\n')).split('\n')
  const out: string[] = []
  let i = 0

  while (i < escapedLines.length) {
    const line = escapedLines[i]
    const trimmed = line.trim()

    // Blank line
    if (!trimmed) {
      i++
      continue
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push('<hr class="md-hr" />')
      i++
      continue
    }

    // Headings (# to ####)
    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/)
    if (hMatch) {
      const level = hMatch[1].length
      const tag = level === 1 ? 'h2' : level === 2 ? 'h3' : level === 3 ? 'h4' : 'h5'
      out.push(`<${tag} class="md-h${level}">${renderInline(hMatch[2].trim())}</${tag}>`)
      i++
      continue
    }

    // GFM Table: header row + separator row + body rows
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

    // Blockquote ("> " — escaped as "&gt; " or "&gt;")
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

    // Unordered list (- / * )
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

    // Ordered list (1. )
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

    // Regular paragraph (stop before blank line or next block construct)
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
