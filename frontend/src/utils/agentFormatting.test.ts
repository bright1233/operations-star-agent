import { describe, expect, it } from 'vitest'
import { escapeHtml, renderMarkdown } from './agentFormatting'

describe('agent formatting', () => {
  it('escapes HTML before applying supported inline markup', () => {
    expect(renderMarkdown('**结论** <script>alert(1)</script>')).toBe(
      '<p><strong>结论</strong> &lt;script&gt;alert(1)&lt;/script&gt;</p>',
    )
  })

  it('renders headings and closes lists when the block changes', () => {
    expect(renderMarkdown('# 标题\n- 第一项\n- 第二项\n正文')).toBe(
      '<h4>标题</h4><ul><li>第一项</li><li>第二项</li></ul><p>正文</p>',
    )
  })

  it('escapes standalone user content', () => {
    expect(escapeHtml('"<x>&\'')).toBe('&quot;&lt;x&gt;&amp;&#039;')
  })
})
