export function escapeHtml(value: string) {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#039;')
}

function renderInline(value: string) {
  return escapeHtml(value)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
}

export function renderMarkdown(value: string) {
  const output: string[] = []
  let listType = ''
  const closeList = () => {
    if (listType) {
      output.push(`</${listType}>`)
      listType = ''
    }
  }
  for (const rawLine of value.split('\n')) {
    const line = rawLine.trim()
    const unordered = line.match(/^[-*]\s+(.+)/)
    const ordered = line.match(/^\d+\.\s+(.+)/)
    if (unordered || ordered) {
      const nextType = unordered ? 'ul' : 'ol'
      if (listType && listType !== nextType) closeList()
      if (!listType) {
        output.push(`<${nextType}>`)
        listType = nextType
      }
      output.push(`<li>${renderInline((unordered || ordered)?.[1] || '')}</li>`)
      continue
    }
    closeList()
    if (!line) continue
    const heading = line.match(/^(#{1,3})\s+(.+)/)
    if (heading) output.push(`<h4>${renderInline(heading[2])}</h4>`)
    else output.push(`<p>${renderInline(line)}</p>`)
  }
  closeList()
  return output.join('')
}
