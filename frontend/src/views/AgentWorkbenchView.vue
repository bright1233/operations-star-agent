<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ChatDotRound, Delete, Edit, MagicStick, Promotion, Refresh, UserFilled, VideoPause } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { renderMarkdown } from '../utils/agentFormatting'

type Mode = 'auto' | 'chat' | 'action' | 'task_environment' | 'data_content_analysis' | 'operations_advice'
type Thread = { id: string; title: string; title_source?: 'default' | 'local' | 'model' | 'manual'; title_locked?: boolean; title_generated_at?: string | null; account_scope: string[]; summary: string; context_json?: Record<string, any>; created_at: string; updated_at: string }
type ReportAction = { priority: 'high' | 'medium' | 'low'; title: string; reason: string; path?: string }
type Presentation = { summary?: string; highlights?: string[]; actions?: ReportAction[]; data_quality?: string }
type MemoryCandidate = { id: string; memory_type: string; content: string; account_id?: string | null; status: 'candidate' | 'confirmed' | 'rejected' | 'superseded' | 'expired'; confidence?: number; expires_at?: string | null }
type MemoryRecord = MemoryCandidate & { importance?: number; source_ref?: string; last_used_at?: string | null }
type Result = { thread_id?: string; thread_title?: string; run_id?: string; specialist?: string; intent?: string; flow?: 'insight' | 'content' | 'task' | 'clarify'; capabilities?: string[]; communication_mode?: 'shared_state' | 'message_passing'; resolved_mode?: Mode; graph_version?: string; route_confidence?: number; presentation?: Presentation; cards?: Array<Record<string, unknown>>; table?: Array<Record<string, unknown>>; tables?: Array<{ title: string; rows: Array<Record<string, unknown>> }>; chart?: Record<string, unknown>; coverage?: Record<string, unknown>; task_scope?: Record<string, unknown>; task_filter?: Record<string, unknown>; role_filter?: Record<string, unknown>; sources?: string[]; warnings?: string[]; links?: Array<{ label: string; path: string }>; selected_agents?: string[]; route_trace?: Array<Record<string, any>>; supervisor_decision?: Record<string, any>; memory_candidates?: MemoryCandidate[]; model_analysis?: { provider?: string; model?: string; used?: boolean; fallback?: boolean; reason?: string } }
type ActionDraftPayload = { run_id: string; thread_id: string; graph_version?: string; action: string; task_type: string; role_id: string; role_name: string; account_id: string; profile_id: string; schedule_type: string; schedule_config: Record<string, any>; timezone: string; params: Record<string, any>; missing_fields: string[]; environment: Record<string, any>; card: Record<string, any>; plan: Record<string, any>; error_code: string; message: string }
type ActionCardState = { status: 'pending' | 'confirming' | 'confirmed' | 'rejected'; dryRun: boolean; planHash: string; source?: string; resultMessage?: string }
type Message = { id: string; role: string; content: string; created_at: string; metadata_json: { intent?: string; result?: Result; run_id?: string; action?: string; draft?: boolean; card?: Record<string, any>; error_code?: string; action_draft?: ActionDraftPayload; action_state?: ActionCardState; route?: Record<string, any> } }
type HandoffRecord = { id: string; run_id: string; from_agent: string; to_agent: string; handoff_type: string; payload_json: Record<string, unknown>; confidence: number; source_run_id: string; created_at: string }
type ThreadDetail = Thread & { messages: Message[] }
type ToolItem = { name: string; description: string; prompt: string; mode: Mode }
type AgentGroup = { name: string; mode: Mode; description: string; tools: ToolItem[] }
type CurrentUser = { id: string; email: string; display_name: string }
type SystemCapabilities = {
  agent_actions_enabled: boolean
  agent_write_tools_enabled: boolean
  agent_require_approval_for_write: boolean
  browser_environment_preparation_enabled: boolean
  global_dry_run: boolean
  global_write_enabled: boolean
}

const modes = [
  { value: 'auto' as Mode, label: '自动模式', hint: 'Supervisor 自动路由', placeholder: '描述目标，系统会自动选择智能体；任务操作会先生成方案并等待确认' },
  { value: 'chat' as Mode, label: '通用对话', hint: '通用对话智能体', placeholder: '聊聊你的想法，或提出一个一般问题' },
  { value: 'action' as Mode, label: '任务创建', hint: 'Action 智能体 · 草案确认制', placeholder: '例如：每天晚上10点让 Leah Morgan 发布一条视频' },
  { value: 'task_environment' as Mode, label: '任务与环境', hint: '任务与环境智能体', placeholder: '例如：Tessa 的自动发帖为什么失败？' },
  { value: 'data_content_analysis' as Mode, label: '数据与内容分析', hint: '综合分析智能体', placeholder: '例如：哪些视频素材带来的互动效果最好？' },
  { value: 'operations_advice' as Mode, label: '运营决策建议', hint: '运营决策建议智能体', placeholder: '例如：根据当前任务和数据给出运营建议' },
]

const agentGroups: AgentGroup[] = [
  {
    name: '任务与环境智能体', mode: 'task_environment', description: '检查任务、角色、浏览器和服务健康度',
    tools: [
      { name: '任务执行检查', description: '查看运行、失败和排队任务', prompt: '查询当前所有任务的执行状态和失败原因', mode: 'task_environment' },
      { name: '浏览器环境检查', description: '查看绑定环境与可用状态', prompt: '查询所有角色绑定的浏览器环境状态', mode: 'task_environment' },
      { name: '角色健康检查', description: '汇总角色账号状态', prompt: '查询当前角色账号的健康状态', mode: 'task_environment' },
      { name: '服务健康检查', description: '检查 Redis 与模型配置', prompt: '查询系统服务、Redis 和模型配置状态', mode: 'task_environment' },
    ],
  },
  {
    name: '数据与内容分析智能体', mode: 'data_content_analysis', description: '联合查询账号、指标、内容、素材、互动和竞品数据',
    tools: [
      { name: '近 7 天指标', description: '汇总发帖、评论和互动数据', prompt: '查询最近 7 天账号的发帖、评论、互动和任务数据', mode: 'data_content_analysis' },
      { name: '账号数据概览', description: '按账号查看互动与发帖表现', prompt: '查询各账号近期的发帖、评论和互动数据', mode: 'data_content_analysis' },
      { name: '角色素材清单', description: '查看角色的图片、视频和描述', prompt: '查询 Tessa Morgan 的内容素材清单', mode: 'data_content_analysis' },
      { name: '可用视频素材', description: '统计未使用且可用的视频素材', prompt: 'Tessa Morgan 有多少可用视频素材？', mode: 'data_content_analysis' },
      { name: '内容表现分析', description: '分析内容、素材和互动之间的关系', prompt: '分析当前素材和内容的互动表现，找出高表现素材', mode: 'data_content_analysis' },
      { name: '竞品分析', description: '分析已采集竞品内容表现', prompt: '分析当前已采集的竞品内容表现', mode: 'data_content_analysis' },
      { name: '评论与互动分析', description: '分析评论内容和互动趋势', prompt: '分析当前已采集的评论、互动和趋势数据', mode: 'data_content_analysis' },
    ],
  },
  {
    name: '运营决策建议智能体', mode: 'operations_advice', description: '结合任务状态、数据和内容表现输出可执行建议',
    tools: [
      { name: '运营诊断', description: '根据状态与数据定位优先问题', prompt: '根据当前任务状态和数据给出运营诊断', mode: 'operations_advice' },
      { name: '发帖节奏建议', description: '基于近期表现给出排期建议', prompt: '根据近期发帖和互动数据给出发帖节奏建议', mode: 'operations_advice' },
      { name: '互动优化建议', description: '针对评论和互动给出优化方向', prompt: '根据近期评论和互动数据给出优化建议', mode: 'operations_advice' },
    ],
  },
]

const threads = ref<Thread[]>([])
const activeThread = ref<ThreadDetail | null>(null)
const currentUser = ref<CurrentUser | null>(null)
const capabilities = ref<SystemCapabilities>({
  agent_actions_enabled: false,
  agent_write_tools_enabled: false,
  agent_require_approval_for_write: true,
  browser_environment_preparation_enabled: false,
  global_dry_run: true,
  global_write_enabled: false,
})
const input = ref('')
const mode = ref<Mode>('auto')
const loading = ref(false)
const creating = ref(false)
const sending = ref(false)
const streamingMessageId = ref<string | null>(null)
const activeRequest = ref<AbortController | null>(null)
const lastFailedPrompt = ref('')
const messageScroll = ref<HTMLElement | null>(null)
const toolsOpen = ref(false)
const prepareEnvironment = ref(false)
const actionCheckingEnv = ref<Set<string>>(new Set())
const handoffsByRun = reactive<Record<string, HandoffRecord[]>>({})
const handoffLoading = ref<Set<string>>(new Set())
const handoffOpen = ref<Set<string>>(new Set())
const memoryReviewing = ref<Set<string>>(new Set())
const memoriesOpen = ref(false)
const memories = ref<MemoryRecord[]>([])
const memoriesLoading = ref(false)
const router = useRouter()
const activeMode = computed(() => modes.find(item => item.value === mode.value) || modes[0])
const availableModes = computed(() => modes.filter(item => item.value !== 'action' || capabilities.value.agent_actions_enabled))
const currentUserName = computed(() => currentUser.value?.display_name?.trim() || currentUser.value?.email?.split('@')[0] || '用户')

function resultFor(message: Message) { return message.metadata_json?.result || null }
function memoryCandidatesFor(message: Message) { return resultFor(message)?.memory_candidates || [] }
function memoryStatusLabel(status: MemoryCandidate['status']) { return ({ candidate: '待确认', confirmed: '已确认', rejected: '已拒绝', superseded: '已替换', expired: '已过期' } as Record<string, string>)[status] || status }
async function reviewMemoryCandidate(candidate: MemoryCandidate, approve: boolean) {
  if (!candidate.id || candidate.status !== 'candidate') return
  memoryReviewing.value = new Set([...memoryReviewing.value, candidate.id])
  try {
    const updated = (await api.post(`/agent/memories/${candidate.id}/review`, { approve })).data as MemoryCandidate
    candidate.status = updated.status
    ElMessage.success(approve ? '长期记忆已确认' : '候选记忆已拒绝')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '记忆处理失败')
  } finally {
    const next = new Set(memoryReviewing.value); next.delete(candidate.id); memoryReviewing.value = next
  }
}
async function openMemoryDrawer() {
  memoriesOpen.value = true
  memoriesLoading.value = true
  try { memories.value = (await api.get('/agent/memories', { params: { status: 'confirmed' } })).data as MemoryRecord[] }
  catch (error: any) { ElMessage.error(error.response?.data?.detail || '长期记忆加载失败') }
  finally { memoriesLoading.value = false }
}
async function deleteMemory(memory: MemoryRecord) {
  try {
    await ElMessageBox.confirm(`删除“${memory.content}”后，后续对话不会再使用它。`, '删除长期记忆', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
    await api.delete(`/agent/memories/${memory.id}`)
    memories.value = memories.value.filter(item => item.id !== memory.id)
    ElMessage.success('长期记忆已删除')
  } catch (error: any) { if (error !== 'cancel' && error !== 'close') ElMessage.error(error.response?.data?.detail || '长期记忆删除失败') }
}
function runIdFor(message: Message) { return message.metadata_json?.run_id || resultFor(message)?.run_id || message.metadata_json?.action_draft?.run_id || '' }
function graphVersionFor(message: Message) { return resultFor(message)?.graph_version || message.metadata_json?.action_draft?.graph_version || '' }
function handoffsFor(message: Message) { const runId = runIdFor(message); return runId ? handoffsByRun[runId] || [] : [] }
function handoffPanelOpen(message: Message) { const runId = runIdFor(message); return Boolean(runId && handoffOpen.value.has(runId)) }
function handoffAgentLabel(name: string) { return routeAgentLabel(name) }
function handoffTime(timestamp: string) { return timestamp ? formatTimestamp(timestamp) : '-' }
async function toggleHandoffs(message: Message) {
  const runId = runIdFor(message)
  if (!runId) return
  if (handoffOpen.value.has(runId)) {
    const next = new Set(handoffOpen.value); next.delete(runId); handoffOpen.value = next; return
  }
  if (!Object.prototype.hasOwnProperty.call(handoffsByRun, runId)) {
    handoffLoading.value = new Set([...handoffLoading.value, runId])
    try {
      handoffsByRun[runId] = (await api.get(`/agent/runs/${runId}/handoffs`)).data as HandoffRecord[]
    } catch (error: any) {
      ElMessage.error(error.response?.data?.detail || '协作链路加载失败')
      return
    } finally {
      const next = new Set(handoffLoading.value); next.delete(runId); handoffLoading.value = next
    }
  }
  handoffOpen.value = new Set([...handoffOpen.value, runId])
}
function routeAgentLabel(name: string) {
  return ({
    data_agent: '数据分析', analysis_agent: '运营分析', competitor_agent: '竞品分析',
    status_agent: '任务与环境', content_agent: '内容策划', task_planning_agent: '任务规划',
    browser_environment_agent: '浏览器环境', task_control_agent: '任务控制',
    advice_synthesis_agent: '建议汇总', conversation_agent: '对话助手',
    execution_agent: '任务执行', verification_agent: '结果验证',
  } as Record<string, string>)[name] || name
}
function flowLabel(flow?: Result['flow']) {
  return ({ insight: '洞察流程', content: '内容流程', task: '任务流程', clarify: '澄清流程' } as Record<string, string>)[flow || ''] || ''
}
function communicationLabel(mode?: Result['communication_mode']) {
  return mode === 'shared_state' ? '共享状态协作' : mode === 'message_passing' ? '消息协作' : ''
}
function assistantDisplayName(message: Message) {
  const specialist = resultFor(message)?.specialist?.trim() || ''
  return ['运营智能体', 'Conversation Agent', 'Task & Environment Agent', 'Data & Content Analysis Agent', 'Operations Advice Agent', 'Task Status Agent', 'Data Analysis Agent', 'Content Agent'].includes(specialist) ? '运营小星' : specialist || '运营小星'
}
function presentationFor(message: Message) { return resultFor(message)?.presentation }
function hasPresentation(message: Message) {
  const presentation = presentationFor(message)
  return Boolean(
    presentation?.summary
    || presentation?.data_quality
    || presentation?.highlights?.length
    || presentation?.actions?.length,
  )
}
function resolvedModeLabel(message: Message) {
  const resolvedMode = normalizeResolvedMode(resultFor(message)?.resolved_mode) || ({ chat: 'chat', status: 'task_environment', data: 'data_content_analysis', analysis: 'data_content_analysis', content: 'data_content_analysis', data_content: 'data_content_analysis', advice: 'operations_advice' } as Record<string, Mode>)[message.metadata_json?.intent || '']
  return modes.find(item => item.value === resolvedMode)?.label || ''
}
function columnsFor(result: Result) { return result.table?.[0] ? Object.keys(result.table[0]) : [] }
function columnsForRows(rows: Array<Record<string, unknown>>) { return rows[0] ? Object.keys(rows[0]) : [] }
function resultColumnAlign(column: string): 'left' | 'center' | 'right' {
  const key = column.toLowerCase()
  if (/(count|total|number|amount|rate|percent|views|likes|replies|reposts|posts|impressions|engagement|数量|次数|比例|总量)/.test(key)) return 'right'
  if (/(status|type|state|date|time|状态|类型|日期|时间)/.test(key)) return 'center'
  return 'left'
}
function tablesFor(result: Result) {
  if (result.tables?.length) return result.tables
  return result.table?.length ? [{ title: '', rows: result.table }] : []
}
function modelAnalysisLabel(result: Result) {
  if (!result.model_analysis) return ''
  return result.model_analysis.used && !result.model_analysis.fallback ? 'Qwen 已分析' : '查询摘要'
}
function normalizeResolvedMode(resolvedMode: string | undefined) {
  return ({ task_status: 'task_environment', data_analysis: 'data_content_analysis', content: 'data_content_analysis' } as Record<string, Mode>)[resolvedMode || ''] || (resolvedMode as Mode)
}
function chartEntries(result: Result) { const values = result.chart?.series || result.chart?.totals; return values && typeof values === 'object' ? Object.entries(values as Record<string, unknown>) : [] }
function cardNumber(result: Result, key: string) {
  const card = result.cards?.find(item => item.key === key)
  const parsed = Number(card?.value)
  return Number.isFinite(parsed) ? parsed : 0
}
function isStatusResult(message: Message) {
  const result = resultFor(message)
  return message.metadata_json?.intent === 'status' || normalizeResolvedMode(result?.resolved_mode) === 'task_environment'
}
function hasStatusRisk(result: Result) {
  const scope = result.task_scope || {}
  return cardNumber(result, 'active_tasks') > 0
    || cardNumber(result, 'failed_tasks') > 0
    || cardNumber(result, 'unbound_accounts') > 0
    || Number(scope.unassigned_tasks || 0) > 0
    || Number(scope.unmatched_tasks || 0) > 0
    || Boolean(result.warnings?.length)
}
function cardsFor(message: Message) {
  const result = resultFor(message)
  const cards = result?.cards || []
  if (!result || !isStatusResult(message)) return cards
  const taskCards = cards.filter(item => ['tasks', 'active_tasks', 'paused_tasks', 'failed_tasks', 'successful_tasks'].includes(String(item.key)))
  const environmentCards = cards.filter(item => ['accounts', 'profiles', 'unbound_accounts', 'redis', 'model'].includes(String(item.key)))
  const showTaskCards = cardNumber(result, 'tasks') > 0 || hasStatusRisk(result)
  return [...(showTaskCards ? taskCards : []), ...(hasStatusRisk(result) ? environmentCards : [])]
}
function shouldShowCoverage(message: Message) {
  const result = resultFor(message)
  if (!result) return false
  if (!isStatusResult(message)) return coverageEntries(result).length > 0
  if (result.role_filter?.matched) return false
  const scope = result.task_scope || {}
  const hasScopeData = Number(scope.all_tasks || 0) > 0 || Number(scope.account_related_tasks || 0) > 0 || Number(scope.unassigned_tasks || 0) > 0 || Number(scope.unmatched_tasks || 0) > 0
  return hasScopeData || hasStatusRisk(result)
}
function coverageEntries(result: Result) {
  const entries: Array<[string, string]> = []
  const coverage = result.coverage || {}
  const scope = result.task_scope || {}
  const add = (label: string, key: string, formatter = value) => {
    if (coverage[key] !== undefined && coverage[key] !== null) entries.push([label, formatter(coverage[key])])
  }
  const addScope = (label: string, key: string) => {
    if (scope[key] !== undefined && scope[key] !== null) entries.push([label, value(scope[key])])
  }
  add('数据覆盖率', 'coverage_rate', itemValue => `${value(itemValue)}%`)
  add('实际数据日', 'observed_days')
  add('数据记录', 'metric_rows')
  if (Array.isArray(coverage.missing_dates) && coverage.missing_dates.length) entries.push(['缺失日期', coverage.missing_dates.join('、')])
  addScope('任务总数', 'all_tasks')
  addScope('账号关联任务', 'account_related_tasks')
  addScope('未分配账号', 'unassigned_tasks')
  addScope('未匹配账号', 'unmatched_tasks')
  add('素材记录', 'asset_rows')
  add('可用素材', 'available_assets')
  add('文案记录', 'content_items')
  return entries
}
function value(itemValue: unknown) { return itemValue === null || itemValue === undefined || itemValue === '' ? '-' : typeof itemValue === 'object' ? JSON.stringify(itemValue) : String(itemValue) }
function priorityLabel(priority: ReportAction['priority']) { return ({ high: '高优先级', medium: '中优先级', low: '低优先级' } as const)[priority] }
function parseApiTime(timestamp: string) {
  if (!timestamp) return new Date(Number.NaN)
  const timezonePattern = /(?:Z|[+-]\d{2}:?\d{2})$/i
  return new Date(timezonePattern.test(timestamp) ? timestamp : `${timestamp.replace(' ', 'T')}Z`)
}
function formatTimestamp(timestamp: string) {
  const date = parseApiTime(timestamp)
  if (Number.isNaN(date.getTime())) return timestamp
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(date).replaceAll('/', '-')
}
function formatThreadTime(timestamp: string) {
  if (!timestamp) return '-'
  const date = parseApiTime(timestamp)
  if (Number.isNaN(date.getTime())) return '-'
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(date).replaceAll('/', '-')
}
function setPrompt(prompt: string) { input.value = prompt }
function useTool(tool: ToolItem) {
  if (tool.mode === 'action' && !capabilities.value.agent_actions_enabled) {
    ElMessage.warning('任务创建智能体当前未开放')
    return
  }
  mode.value = tool.mode
  input.value = tool.prompt
  toolsOpen.value = false
}
function openLink(path: string) { router.push(path) }
async function scrollToBottom() { await nextTick(); if (messageScroll.value) messageScroll.value.scrollTop = messageScroll.value.scrollHeight }

async function openAgentStream(body: Record<string, unknown>, retry = true, signal?: AbortSignal, endpoint = '/api/v1/agent/ask/stream'): Promise<Response> {
  const token = localStorage.getItem('x_agent_ops_token')
  const response = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
    signal,
  })
  if (response.status === 401 && retry && !signal?.aborted) {
    const refreshToken = localStorage.getItem('x_agent_ops_refresh_token')
    if (refreshToken) {
      const { data } = await api.post('/auth/refresh', { refresh_token: refreshToken })
      localStorage.setItem('x_agent_ops_token', data.access_token)
      localStorage.setItem('x_agent_ops_refresh_token', data.refresh_token)
      return openAgentStream(body, false, signal, endpoint)
    }
  }
  return response
}

function parseSseBlock(block: string) {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
  }
  return { event, data: dataLines.length ? JSON.parse(dataLines.join('\n')) as Record<string, any> : {} }
}

async function openActionStream(body: Record<string, unknown>, retry = true, signal?: AbortSignal): Promise<Response> {
  const token = localStorage.getItem('x_agent_ops_token')
  const response = await fetch('/api/v1/agent/actions/preview/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
    signal,
  })
  if (response.status === 401 && retry && !signal?.aborted) {
    const refreshToken = localStorage.getItem('x_agent_ops_refresh_token')
    if (refreshToken) {
      const { data } = await api.post('/auth/refresh', { refresh_token: refreshToken })
      localStorage.setItem('x_agent_ops_token', data.access_token)
      localStorage.setItem('x_agent_ops_refresh_token', data.refresh_token)
      return openActionStream(body, false, signal)
    }
  }
  return response
}

async function streamSse(response: Response, onEvent: (event: string, data: Record<string, any>) => Promise<void>) {
  if (!response.ok || !response.body) {
    let detail = `请求失败：${response.status}`
    try { const body = await response.json(); detail = String(body.detail || detail) } catch { /* keep status text */ }
    throw new Error(detail)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value: chunk } = await reader.read()
    if (done) break
    buffer += decoder.decode(chunk, { stream: true }).replaceAll('\r\n', '\n')
    let boundary = buffer.indexOf('\n\n')
    while (boundary >= 0) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      if (block.trim()) {
        const streamEvent = parseSseBlock(block)
        await onEvent(streamEvent.event, streamEvent.data)
      }
      boundary = buffer.indexOf('\n\n')
    }
  }
}

async function sendAction(message: string) {
  const originalThreadId = activeThread.value?.id.startsWith('stream-') ? null : activeThread.value?.id
  const temporaryId = `stream-${Date.now()}`
  const userMessage: Message = { id: `${temporaryId}-user`, role: 'user', content: message, created_at: new Date().toISOString(), metadata_json: {} }
  const assistantMessage = reactive<Message>({ id: `${temporaryId}-assistant`, role: 'assistant', content: '', created_at: new Date().toISOString(), metadata_json: { result: { specialist: '任务规划智能体' } } })
  sending.value = true
  activeRequest.value = new AbortController()
  lastFailedPrompt.value = ''
  streamingMessageId.value = assistantMessage.id
  input.value = ''
  if (activeThread.value) activeThread.value.messages.push(userMessage, assistantMessage)
  else { const now = new Date().toISOString(); activeThread.value = { id: temporaryId, title: '任务规划', title_source: 'default', title_locked: false, account_scope: [], summary: '', created_at: now, updated_at: now, messages: [userMessage, assistantMessage] } }
  await scrollToBottom()
  let completedThreadId = ''
  let sawDraft = false
  try {
    const response = await openActionStream({ thread_id: originalThreadId, message, prepare_environment: prepareEnvironment.value, dry_run: null }, true, activeRequest.value.signal)
    await streamSse(response, async (event, data) => {
      if (event === 'status') {
        assistantMessage.content = String(data.message || '正在处理')
        await scrollToBottom()
      } else if (event === 'environment') {
        const notice = String(data.notice || '')
        if (notice) assistantMessage.content = `${assistantMessage.content ? `${assistantMessage.content}\n` : ''}${notice}`
        await scrollToBottom()
      } else if (event === 'draft') {
        sawDraft = true
        const draft = data as unknown as ActionDraftPayload
        assistantMessage.metadata_json.action_draft = draft
        assistantMessage.metadata_json.action_state = { status: 'pending', dryRun: Boolean(draft.plan?.dry_run), planHash: String(draft.plan?.plan_hash || ''), source: message, resultMessage: '' }
        assistantMessage.content = draft.message || '已生成任务草案，请确认卡片内容后创建正式任务。'
        completedThreadId = draft.thread_id || completedThreadId
        await scrollToBottom()
      } else if (event === 'done') {
        completedThreadId = String(data.thread_id || completedThreadId)
      } else if (event === 'error') {
        throw new Error(String(data.message || '任务方案生成失败'))
      }
    })
    if (!completedThreadId) throw new Error('SSE stream ended without completion')
    if (activeThread.value?.id.startsWith('stream-')) activeThread.value.id = completedThreadId
    if (!sawDraft) throw new Error('未能生成任务草案，请调整描述后重试')
    await loadThreads() // refresh the sidebar; keep local thread state so the card stays interactive
  } catch (error) {
    input.value = message
    lastFailedPrompt.value = message
    const aborted = error instanceof DOMException && error.name === 'AbortError'
      || error instanceof Error && error.name === 'AbortError'
    if (aborted) {
      ElMessage.info('已停止生成，可点击重试')
    } else {
      if (originalThreadId) await selectThread({ id: originalThreadId, title: '', account_scope: [], summary: '', created_at: '', updated_at: '' })
      else activeThread.value = null
      ElMessage.error(error instanceof Error ? error.message : '任务方案生成失败，请稍后重试')
    }
  } finally {
    sending.value = false
    streamingMessageId.value = null
    activeRequest.value = null
  }
}

function actionDraftFor(message: Message): ActionDraftPayload | null { return message.metadata_json?.action_draft || null }
function historicalCardFor(message: Message): Record<string, any> | null {
  return message.metadata_json?.draft ? (message.metadata_json?.card || null) : null
}
function actionCardEntries(card: Record<string, any> | null) { return Object.entries(card || {}).filter(([key]) => key !== 'missing_fields') }
function actionStateFor(message: Message): ActionCardState | null { return message.metadata_json?.action_state || null }
function actionEnvSummary(draft: ActionDraftPayload | null): string {
  const environment = draft?.environment || {}
  if (!Object.keys(environment).length) return ''
  return environment.ready ? `已就绪（${environment.cdp_ready ? 'CDP 正常' : 'CDP 未确认'}，尝试 ${environment.attempts ?? '-'} 次）` : String(environment.message || '未就绪')
}
async function confirmActionDraft(message: Message) {
  const draft = actionDraftFor(message)
  const state = actionStateFor(message)
  if (!draft || !state || state.status === 'confirming' || state.status === 'confirmed') return
  state.status = 'confirming'
  try {
    const response = (await api.post(`/agent/actions/${draft.run_id}/confirm`, { plan_hash: state.planHash, dry_run: state.dryRun })).data as { message?: string }
    state.status = 'confirmed'
    state.resultMessage = response.message || '任务已创建'
    ElMessage.success(state.resultMessage)
  } catch (error: any) {
    state.status = 'pending'
    ElMessage.error(error.response?.data?.detail || '任务创建失败，请重新生成草案')
  }
}
async function rejectActionDraft(message: Message) {
  const draft = actionDraftFor(message)
  const state = actionStateFor(message)
  if (!draft || !state || state.status === 'confirming' || state.status === 'confirmed') return
  try {
    await api.post(`/agent/actions/${draft.run_id}/reject`, { note: '' })
    state.status = 'rejected'
    state.resultMessage = '已取消，未创建任何任务'
    ElMessage.info('已取消本次任务创建')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '取消失败，请重试')
  }
}
async function recheckActionEnvironment(message: Message) {
  const draft = actionDraftFor(message)
  if (!draft?.role_id || actionCheckingEnv.value.has(message.id)) return
  actionCheckingEnv.value = new Set([...actionCheckingEnv.value, message.id])
  try {
    const environment = (await api.post(`/roles/${draft.role_id}/environment/prepare`, {})).data as Record<string, any>
    message.metadata_json.action_draft = { ...draft, environment }
    if (environment?.ready) ElMessage.success('浏览器环境已就绪，尚未执行任何发布操作')
    else ElMessage.warning(String(environment?.message || '浏览器环境未就绪'))
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '浏览器环境检测失败')
  } finally {
    const next = new Set(actionCheckingEnv.value); next.delete(message.id); actionCheckingEnv.value = next
  }
}
function modifyActionDraft(message: Message) {
  input.value = actionStateFor(message)?.source || ''
  mode.value = 'action'
}
function retryActionEnvironment(message: Message) {
  prepareEnvironment.value = true
  modifyActionDraft(message)
}

async function selectThread(thread: Thread) {
  try { activeThread.value = (await api.get(`/agent/threads/${thread.id}`)).data; await scrollToBottom() }
  catch { ElMessage.error('会话详情加载失败') }
}
function applyStreamTitle(threadId: string, title: string) {
  if (!title) return
  const index = threads.value.findIndex(item => item.id === threadId)
  if (index >= 0) threads.value[index] = { ...threads.value[index], title }
  if (activeThread.value && (activeThread.value.id === threadId || activeThread.value.id.startsWith('stream-'))) {
    activeThread.value.title = title
  }
}
async function loadThreads() {
  loading.value = true
  try { threads.value = (await api.get('/agent/threads')).data; if (!activeThread.value && threads.value.length) await selectThread(threads.value[0]) }
  catch { ElMessage.error('会话加载失败') }
  finally { loading.value = false }
}
async function loadCurrentUser() {
  try { currentUser.value = (await api.get('/auth/me')).data }
  catch { ElMessage.error('当前用户信息加载失败') }
}
async function loadCapabilities() {
  try {
    capabilities.value = (await api.get('/system/capabilities')).data as SystemCapabilities
    if (!capabilities.value.agent_actions_enabled && mode.value === 'action') mode.value = 'auto'
    prepareEnvironment.value = capabilities.value.browser_environment_preparation_enabled
  } catch {
    // Safe defaults keep the action controls hidden until the server opts in.
    if (mode.value === 'action') mode.value = 'auto'
  }
}
async function createThread() {
  creating.value = true
  try {
    const thread = (await api.post('/agent/threads', { title: '新会话', account_ids: [] })).data as Thread
    threads.value = [thread, ...threads.value.filter(item => item.id !== thread.id)]
    await selectThread(thread)
  } catch { ElMessage.error('新建会话失败') }
  finally { creating.value = false }
}
async function renameThread(thread: Thread) {
  const result = await ElMessageBox.prompt('请输入新的会话名称', '重命名会话', { inputValue: thread.title, inputValidator: value => value.trim().length > 0 || '会话名称不能为空' }).catch(() => null)
  if (!result) return
  try {
    const updated = (await api.patch(`/agent/threads/${thread.id}`, { title: result.value.trim() })).data as Thread
    const index = threads.value.findIndex(item => item.id === updated.id)
    if (index >= 0) threads.value[index] = updated
    if (activeThread.value?.id === updated.id) activeThread.value.title = updated.title
    ElMessage.success('会话已重命名')
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '会话重命名失败') }
}
async function deleteThread(thread: Thread) {
  try {
    await ElMessageBox.confirm(`删除“${thread.title}”后，会话消息和运行记录将一并删除，业务任务不会受影响。`, '确认删除会话', { confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger', type: 'warning' })
    const wasActive = activeThread.value?.id === thread.id
    await api.delete(`/agent/threads/${thread.id}`)
    threads.value = threads.value.filter(item => item.id !== thread.id)
    if (wasActive) {
      activeThread.value = null
      if (threads.value.length) await selectThread(threads.value[0])
    }
    ElMessage.success('会话已删除')
  } catch (error: any) { if (error !== 'cancel' && error !== 'close') ElMessage.error(error.response?.data?.detail || '会话删除失败') }
}
async function clearMemory() {
  if (!activeThread.value || activeThread.value.id.startsWith('stream-')) return
  try {
    const updated = (await api.post(`/agent/threads/${activeThread.value.id}/context/clear`)).data as Thread
    activeThread.value.context_json = updated.context_json || {}
    ElMessage.success('当前会话上下文已清除')
  } catch { ElMessage.error('会话上下文清除失败') }
}
function stopSending() {
  activeRequest.value?.abort()
}
function retryLast() {
  if (!lastFailedPrompt.value || sending.value) return
  input.value = lastFailedPrompt.value
  lastFailedPrompt.value = ''
  void send()
}
async function send() {
  const message = input.value.trim()
  if (!message) return
  if (mode.value === 'action' && !capabilities.value.agent_actions_enabled) {
    ElMessage.warning('任务创建智能体当前未开放')
    mode.value = 'auto'
    return
  }
  if (mode.value === 'action') { await sendAction(message); return }
  const originalThreadId = activeThread.value?.id
  const temporaryId = `stream-${Date.now()}`
  const userMessage: Message = { id: `${temporaryId}-user`, role: 'user', content: message, created_at: new Date().toISOString(), metadata_json: {} }
  const assistantMessage = reactive<Message>({ id: `${temporaryId}-assistant`, role: 'assistant', content: '', created_at: new Date().toISOString(), metadata_json: { result: { specialist: '运营小星' } } })
  sending.value = true
  activeRequest.value = new AbortController()
  lastFailedPrompt.value = ''
  streamingMessageId.value = assistantMessage.id
  input.value = ''
  if (activeThread.value) activeThread.value.messages.push(userMessage, assistantMessage)
  else { const now = new Date().toISOString(); activeThread.value = { id: temporaryId, title: '新会话', title_source: 'default', title_locked: false, account_scope: [], summary: '', created_at: now, updated_at: now, messages: [userMessage, assistantMessage] } }
  await scrollToBottom()
  let completedThreadId = ''
  let sawDraft = false
  try {
    const endpoint = mode.value === 'auto' ? '/api/v1/agent/auto/stream' : '/api/v1/agent/ask/stream'
    const response = await openAgentStream({ thread_id: originalThreadId, message, account_ids: [], mode: mode.value }, true, activeRequest.value.signal, endpoint)
    if (!response.ok || !response.body) throw new Error(`SSE request failed: ${response.status}`)
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value: chunk } = await reader.read()
      if (done) break
      buffer += decoder.decode(chunk, { stream: true }).replaceAll('\r\n', '\n')
      let boundary = buffer.indexOf('\n\n')
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        if (block.trim()) {
          const streamEvent = parseSseBlock(block)
          if (streamEvent.event === 'route') {
            assistantMessage.metadata_json.route = streamEvent.data
            assistantMessage.metadata_json.result = {
              ...assistantMessage.metadata_json.result,
              specialist: 'Supervisor Agent',
              selected_agents: Array.isArray(streamEvent.data.selected_agents) ? streamEvent.data.selected_agents : [],
              supervisor_decision: streamEvent.data,
            }
          } else if (streamEvent.event === 'meta') {
            completedThreadId = String(streamEvent.data.thread_id || '')
            assistantMessage.metadata_json.result = { ...assistantMessage.metadata_json.result, specialist: String(streamEvent.data.specialist || '运营小星'), resolved_mode: streamEvent.data.resolved_mode as Mode }
          } else if (streamEvent.event === 'draft') {
            sawDraft = true
            const draft = streamEvent.data as unknown as ActionDraftPayload
            assistantMessage.metadata_json.action_draft = draft
            assistantMessage.metadata_json.action_state = { status: 'pending', dryRun: Boolean(draft.plan?.dry_run), planHash: String(draft.plan?.plan_hash || ''), source: message, resultMessage: '' }
            assistantMessage.content = draft.message || '已生成任务草案，请确认卡片内容后创建正式任务。'
            completedThreadId = draft.thread_id || completedThreadId
          } else if (streamEvent.event === 'delta') {
            assistantMessage.content += String(streamEvent.data.content || '')
            await scrollToBottom()
          } else if (streamEvent.event === 'title') {
            const threadId = String(streamEvent.data.thread_id || completedThreadId)
            completedThreadId = threadId || completedThreadId
            applyStreamTitle(threadId, String(streamEvent.data.title || ''))
          } else if (streamEvent.event === 'result') {
            const finalAnswer = String(streamEvent.data.answer || '')
            if (finalAnswer) assistantMessage.content = finalAnswer
            assistantMessage.metadata_json.result = { ...streamEvent.data, specialist: streamEvent.data.specialist, resolved_mode: streamEvent.data.resolved_mode }
            applyStreamTitle(String(streamEvent.data.thread_id || completedThreadId), String(streamEvent.data.thread_title || ''))
          } else if (streamEvent.event === 'done') {
            completedThreadId = String(streamEvent.data.thread_id || completedThreadId)
          } else if (streamEvent.event === 'error') {
            throw new Error(String(streamEvent.data.message || '智能体响应失败'))
          }
        }
        boundary = buffer.indexOf('\n\n')
      }
    }
    if (!completedThreadId) throw new Error('SSE stream ended without completion')
    if (activeThread.value?.id.startsWith('stream-')) activeThread.value.id = completedThreadId
    await loadThreads()
    if (!sawDraft) await selectThread({ id: completedThreadId, title: '', account_scope: [], summary: '', created_at: '', updated_at: '' })
  } catch (error) {
    input.value = message
    lastFailedPrompt.value = message
    const aborted = error instanceof DOMException && error.name === 'AbortError'
      || error instanceof Error && error.name === 'AbortError'
    if (aborted) {
      ElMessage.info('已停止生成，可点击重试')
    } else {
      if (originalThreadId) await selectThread({ id: originalThreadId, title: '', account_scope: [], summary: '', created_at: '', updated_at: '' })
      else activeThread.value = null
      ElMessage.error(error instanceof Error ? error.message : '查询失败，请稍后重试')
    }
  } finally {
    sending.value = false
    streamingMessageId.value = null
    activeRequest.value = null
  }
}
onMounted(() => { void Promise.all([loadThreads(), loadCurrentUser(), loadCapabilities()]) })
</script>

<template>
  <div class="workbench agent-workbench">
    <div class="agent-workspace">
      <aside class="panel agent-sidebar">
        <div class="agent-sidebar-head"><span>会话</span><el-button size="small" type="primary" :loading="creating" @click="createThread">新建会话</el-button></div>
        <div class="agent-thread-scroll"><div v-if="!threads.length && !loading" class="plan-empty">暂无会话</div><article v-for="thread in threads" :key="thread.id" class="thread-item" :class="{ active: activeThread?.id === thread.id }"><button class="thread-main" @click="selectThread(thread)"><strong>{{ thread.title }}</strong><span class="thread-summary">{{ thread.summary || '尚未查询' }}</span><time class="thread-time">{{ formatThreadTime(thread.updated_at || thread.created_at) }}</time></button><div class="thread-actions"><el-tooltip content="重命名" placement="top"><el-button text circle size="small" aria-label="重命名会话" @click.stop="renameThread(thread)"><el-icon><Edit /></el-icon></el-button></el-tooltip><el-tooltip content="删除" placement="top"><el-button text circle size="small" type="danger" aria-label="删除会话" @click.stop="deleteThread(thread)"><el-icon><Delete /></el-icon></el-button></el-tooltip></div></article></div>
      </aside>
      <section class="panel agent-chat-panel">
        <div class="agent-chat-head"><div><strong>{{ activeThread?.title || '新的对话' }}</strong><small>{{ mode === 'action' ? 'Action 智能体只生成任务草案，确认后才会创建任务' : activeMode.value === 'chat' ? '普通对话不读取运营数据' : '运营查询只读取授权范围内的数据' }}</small></div><div class="agent-head-actions"><el-tag type="info">{{ activeMode.hint }}</el-tag><el-tooltip content="清除当前会话上下文" placement="top"><el-button text circle size="small" aria-label="清除当前会话上下文" :disabled="!activeThread || activeThread.id.startsWith('stream-')" @click="clearMemory"><el-icon><Delete /></el-icon></el-button></el-tooltip><el-button size="small" @click="openMemoryDrawer">长期记忆</el-button><el-button size="small" @click="toolsOpen = true">工具库</el-button></div></div>
        <div ref="messageScroll" class="agent-message-scroll">
          <article v-for="message in activeThread?.messages || []" :key="message.id" class="agent-message-row" :class="message.role">
            <div class="message-avatar" :title="message.role === 'user' ? currentUserName : '运营小星'"><el-icon><UserFilled v-if="message.role === 'user'"/><ChatDotRound v-else/></el-icon></div>
            <div class="agent-message-stack">
            <div class="message-meta" :class="{ user: message.role === 'user' }"><div class="message-role">{{ message.role === 'user' ? currentUserName : assistantDisplayName(message) }}</div><time>{{ formatTimestamp(message.created_at) }}</time><el-tag v-if="message.role !== 'user' && resolvedModeLabel(message)" size="small" effect="plain">{{ resolvedModeLabel(message) }}</el-tag><el-tag v-if="message.role !== 'user' && modelAnalysisLabel(resultFor(message) || {})" size="small" :type="resultFor(message)?.model_analysis?.fallback ? 'warning' : 'success'" effect="plain">{{ modelAnalysisLabel(resultFor(message) || {}) }}</el-tag></div>
            <div v-if="message.role !== 'user' && message.metadata_json?.route?.selected_agents?.length" class="agent-route-summary"><span>Supervisor 自动路由：</span><el-tag v-for="agent in message.metadata_json.route.selected_agents" :key="String(agent)" size="small" effect="plain">{{ routeAgentLabel(String(agent)) }}</el-tag></div>
            <div v-if="message.role !== 'user' && (graphVersionFor(message) || runIdFor(message))" class="agent-run-meta">
              <span v-if="graphVersionFor(message)">Graph：{{ graphVersionFor(message) }}</span>
              <el-tag v-if="flowLabel(resultFor(message)?.flow)" size="small" effect="plain">{{ flowLabel(resultFor(message)?.flow) }}</el-tag>
              <el-tag v-if="communicationLabel(resultFor(message)?.communication_mode)" size="small" effect="plain">{{ communicationLabel(resultFor(message)?.communication_mode) }}</el-tag>
              <span v-if="typeof resultFor(message)?.route_confidence === 'number'">路由置信度：{{ Math.round(Number(resultFor(message)?.route_confidence) * 100) }}%</span>
              <el-button v-if="runIdFor(message)" text size="small" :loading="handoffLoading.has(runIdFor(message))" @click="toggleHandoffs(message)">{{ handoffPanelOpen(message) ? '收起协作轨迹' : '查看协作轨迹' }}</el-button>
            </div>
            <div v-if="handoffPanelOpen(message)" class="agent-handoff-panel">
              <span v-if="!handoffsFor(message).length" class="agent-handoff-empty">本次运行通过共享 Graph State 协作，没有独立 Handoff 记录。</span>
              <div v-for="handoff in handoffsFor(message)" :key="handoff.id" class="agent-handoff-item">
                <span>{{ handoffAgentLabel(handoff.from_agent) }} → {{ handoffAgentLabel(handoff.to_agent) }}</span>
                <small>{{ handoff.handoff_type }} · 置信度 {{ Math.round(Number(handoff.confidence || 0) * 100) }}% · {{ handoffTime(handoff.created_at) }}</small>
              </div>
            </div>
            <div class="agent-message">
            <div v-if="message.role !== 'user' && (resultFor(message)?.role_filter?.matched || resultFor(message)?.task_filter?.label)" class="agent-result-context"><el-tag v-if="resultFor(message)?.role_filter?.matched" size="small" effect="plain">角色：{{ value(resultFor(message)?.role_filter?.name) }}</el-tag><el-tag v-if="resultFor(message)?.task_filter?.label" size="small" effect="plain">任务：{{ value(resultFor(message)?.task_filter?.label) }}</el-tag></div>
            <section v-if="message.role !== 'user' && hasPresentation(message)" class="agent-report">
              <div v-if="presentationFor(message)?.summary" class="agent-report-summary">{{ presentationFor(message)?.summary }}</div>
              <ul v-if="presentationFor(message)?.highlights?.length" class="agent-report-highlights"><li v-for="highlight in presentationFor(message)?.highlights" :key="highlight">{{ highlight }}</li></ul>
              <div v-if="presentationFor(message)?.actions?.length" class="agent-report-actions"><div v-for="action in presentationFor(message)?.actions" :key="`${action.priority}-${action.title}`" class="agent-report-action" :class="action.priority"><el-tag size="small" :type="action.priority === 'high' ? 'danger' : action.priority === 'medium' ? 'warning' : 'info'">{{ priorityLabel(action.priority) }}</el-tag><div><strong>{{ action.title }}</strong><small>{{ action.reason }}</small></div><el-button v-if="action.path" text size="small" @click="openLink(action.path)">处理</el-button></div></div>
              <small v-if="presentationFor(message)?.data_quality" class="agent-report-quality">{{ presentationFor(message)?.data_quality }}</small>
            </section>
            <div v-if="shouldShowCoverage(message)" class="agent-coverage">
              <span v-for="([label, itemValue]) in coverageEntries(resultFor(message) || {})" :key="label"><small>{{ label }}</small><strong :title="itemValue">{{ itemValue }}</strong></span>
            </div>
            <div v-if="message.content" class="message-copy markdown-content" v-html="renderMarkdown(message.content)"></div><p v-else-if="message.id === streamingMessageId" class="stream-thinking">正在思考</p><span v-if="message.id === streamingMessageId && message.content" class="stream-cursor"></span>
            <template v-for="result in [resultFor(message)]" :key="`${message.id}-result`"><template v-if="result"><el-alert v-if="result.model_analysis?.fallback" :title="result.model_analysis.reason || 'Qwen 分析未完成，以下为查询结果摘要'" type="warning" :closable="false" show-icon/><div v-if="cardsFor(message).length" class="agent-card-grid"><div v-for="card in cardsFor(message)" :key="String(card.key || card.label)" class="agent-result-card"><small>{{ card.label || card.key }}</small><strong>{{ value(card.value) }}</strong></div></div><section v-for="table in tablesFor(result)" :key="table.title || JSON.stringify(table.rows[0])" class="agent-result-table-block"><strong v-if="table.title" class="agent-result-table-title">{{ table.title }}</strong><el-table :data="table.rows" size="small" border class="agent-result-table" table-layout="fixed"><el-table-column v-for="column in columnsForRows(table.rows)" :key="column" :prop="column" :label="column" :align="resultColumnAlign(column)" :header-align="resultColumnAlign(column)" min-width="100"><template #default="scope">{{ value(scope.row[column]) }}</template></el-table-column></el-table></section><div v-if="chartEntries(result).length" class="agent-chart-summary"><small>趋势摘要</small><div v-for="([key, itemValue]) in chartEntries(result)" :key="key" class="chart-line"><span>{{ key }}</span><strong>{{ value(itemValue) }}</strong></div></div><el-alert v-for="warning in result.warnings || []" :key="warning" :title="warning" type="warning" :closable="false" show-icon/><div class="result-footer"><span v-if="result.sources?.length">数据来源：{{ result.sources.join('、') }}</span><el-button v-for="link in result.links || []" :key="link.path" text size="small" @click="openLink(link.path)">{{ link.label }}</el-button></div></template></template>
            <section v-if="message.role !== 'user' && memoryCandidatesFor(message).length" class="agent-memory-candidates"><div class="agent-memory-candidates-head"><strong>发现可能的长期偏好</strong><small>确认后才会用于后续会话</small></div><div v-for="candidate in memoryCandidatesFor(message)" :key="candidate.id" class="agent-memory-candidate"><div><span>{{ candidate.content }}</span><small>可信度 {{ Math.round(Number(candidate.confidence || 0) * 100) }}%</small></div><div class="agent-memory-candidate-actions"><el-tag size="small" effect="plain" :type="candidate.status === 'confirmed' ? 'success' : candidate.status === 'candidate' ? 'warning' : 'info'">{{ memoryStatusLabel(candidate.status) }}</el-tag><template v-if="candidate.status === 'candidate'"><el-button size="small" type="primary" :loading="memoryReviewing.has(candidate.id)" @click="reviewMemoryCandidate(candidate, true)">确认记住</el-button><el-button size="small" :disabled="memoryReviewing.has(candidate.id)" @click="reviewMemoryCandidate(candidate, false)">忽略</el-button></template></div></div></section>
            <section v-if="message.role !== 'user' && (actionDraftFor(message) || (historicalCardFor(message) && actionCardEntries(historicalCardFor(message)).length))" class="agent-action-card">
              <div class="agent-action-card-head"><strong>任务草案确认</strong><el-tag size="small" effect="plain" :type="actionDraftFor(message) ? 'warning' : 'info'">{{ actionDraftFor(message) ? '待确认' : '历史草案' }}</el-tag></div>
              <div class="agent-action-grid"><div v-for="([label, itemValue]) in actionCardEntries(actionDraftFor(message)?.card || historicalCardFor(message))" :key="label" class="agent-action-item"><small>{{ label }}</small><strong :title="value(itemValue)">{{ value(itemValue) }}</strong></div></div>
              <el-alert v-if="actionDraftFor(message)?.missing_fields?.length" :title="`方案缺少必要信息：${actionDraftFor(message)!.missing_fields.join('、')}，请补充后重新描述。`" type="warning" :closable="false" show-icon/>
              <el-alert v-if="actionDraftFor(message)?.missing_fields?.includes('browser_environment') && actionDraftFor(message)?.message" :title="`浏览器环境准备失败：${actionDraftFor(message)!.message}。可重新检测并生成新方案。`" type="error" :closable="false" show-icon/>
              <el-button v-if="actionDraftFor(message)?.missing_fields?.includes('browser_environment')" size="small" :disabled="sending" @click="retryActionEnvironment(message)">重新检测浏览器环境</el-button>
              <el-alert v-else-if="actionDraftFor(message)?.error_code" :title="actionDraftFor(message)!.message || '未能生成有效草案，请调整描述。'" type="error" :closable="false" show-icon/>
              <el-alert v-if="actionDraftFor(message)?.environment?.notice" :title="String(actionDraftFor(message)!.environment.notice)" type="info" :closable="false" show-icon/>
              <div v-if="actionEnvSummary(actionDraftFor(message))" class="agent-action-env"><small>浏览器环境：{{ actionEnvSummary(actionDraftFor(message)) }}</small></div>
              <div v-if="actionDraftFor(message) && !actionDraftFor(message)!.error_code && !actionDraftFor(message)!.missing_fields?.length && (!actionStateFor(message) || actionStateFor(message)!.status === 'pending' || actionStateFor(message)!.status === 'confirming')" class="agent-action-controls">
                <div class="agent-action-dryrun"><span>Dry Run 预演</span><el-switch v-model="actionStateFor(message)!.dryRun" size="small" :disabled="actionStateFor(message)!.status === 'confirming'"/></div>
                <div class="agent-action-buttons">
                  <el-button size="small" :loading="actionCheckingEnv.has(message.id)" :disabled="!actionDraftFor(message)!.role_id || actionStateFor(message)!.status === 'confirming'" @click="recheckActionEnvironment(message)">重新检测浏览器</el-button>
                  <el-button size="small" :disabled="actionStateFor(message)!.status === 'confirming'" @click="modifyActionDraft(message)">修改描述</el-button>
                  <el-button size="small" :disabled="actionStateFor(message)!.status === 'confirming'" @click="rejectActionDraft(message)">取消</el-button>
                  <el-button size="small" type="primary" :loading="actionStateFor(message)!.status === 'confirming'" @click="confirmActionDraft(message)">确认创建</el-button>
                </div>
              </div>
              <el-alert v-if="actionStateFor(message)?.status === 'confirmed'" :title="actionStateFor(message)?.resultMessage || '任务已创建'" type="success" :closable="false" show-icon/>
              <el-alert v-else-if="actionStateFor(message)?.status === 'rejected'" :title="actionStateFor(message)?.resultMessage || '已取消'" type="info" :closable="false" show-icon/>
              <p v-else-if="historicalCardFor(message) && !actionDraftFor(message)" class="agent-action-history-note">该草案生成于历史会话；如需创建任务请重新描述。</p>
            </section>
            </div>
            </div>
          </article>
          <div v-if="!activeThread?.messages?.length" class="agent-welcome"><strong>{{ activeMode.label }}</strong><span>{{ activeMode.placeholder }}</span><div class="agent-prompts"><template v-if="mode === 'action'"><el-button size="small" @click="setPrompt('每天晚上10点让 Leah Morgan 发布一条视频')">每日视频发帖</el-button><el-button size="small" @click="setPrompt('每周五晚上8点让 Tessa Morgan 自动回复评论')">每周自动回复</el-button><el-button size="small" @click="setPrompt('每隔30分钟浏览互动一次')">间隔浏览互动</el-button></template><template v-else><el-button size="small" @click="setPrompt('查询当前所有任务的执行状态和失败原因')">任务执行情况</el-button><el-button size="small" @click="setPrompt('分析最近 7 天账号的发帖、评论和互动数据')">近 7 天数据</el-button><el-button size="small" @click="setPrompt('分析当前素材与内容的互动表现，找出高表现素材')">数据与内容</el-button><el-button size="small" @click="setPrompt('根据当前任务状态和数据给出运营建议')">运营建议</el-button></template></div><el-button text type="primary" class="agent-tools-link" @click="toolsOpen = true">查看智能体工具</el-button></div>
        </div>
        <div class="agent-composer agent-composer-card">
          <div class="agent-input-shell">
            <el-input
              v-model="input"
              class="agent-prompt-input"
              type="textarea"
              :rows="3"
              maxlength="10000"
              show-word-limit
              :disabled="sending"
              :placeholder="activeMode.placeholder"
              @keydown.ctrl.enter="send"
            />
            <div class="composer-actions">
              <div class="composer-context-actions">
                <el-select
                  v-model="mode"
                  class="agent-mode-select"
                  size="small"
                  :disabled="sending"
                  aria-label="选择智能体模式"
                >
                  <template #prefix><el-icon><MagicStick /></el-icon></template>
                  <el-option
                    v-for="item in availableModes"
                    :key="item.value"
                    :label="item.label"
                    :value="item.value"
                  />
                </el-select>
                <el-tooltip v-if="mode === 'action'" content="生成草案前自动打开角色浏览器环境，仅做预检，不会执行任何发布操作" placement="top">
                  <el-checkbox v-model="prepareEnvironment" size="small" :disabled="sending">自动准备浏览器</el-checkbox>
                </el-tooltip>
                <span class="composer-shortcut">Ctrl + Enter 发送</span>
              </div>
              <div class="composer-command-actions">
                <el-button v-if="sending" type="warning" @click="stopSending">
                  <el-icon><VideoPause /></el-icon>停止生成
                </el-button>
                <el-button v-else type="primary" :disabled="!input.trim()" aria-label="发送" @click="send">
                  <el-icon><Promotion /></el-icon>发送
                </el-button>
                <el-button v-if="!sending && lastFailedPrompt" text type="primary" @click="retryLast">
                  <el-icon><Refresh /></el-icon>重试
                </el-button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
    <el-drawer v-model="toolsOpen" title="智能体工具库" size="560px" class="agent-tools-drawer"><p class="agent-tools-intro">选择工具后将填入标准查询，并切换到对应的专项智能体。所有工具只读取授权范围内的数据。</p><section v-for="group in agentGroups" :key="group.name" class="agent-tool-group"><div class="agent-tool-group-head"><strong>{{ group.name }}</strong><span>{{ group.description }}</span></div><button v-for="tool in group.tools" :key="tool.name" class="agent-tool-item" @click="useTool(tool)"><span><strong>{{ tool.name }}</strong><small>{{ tool.description }}</small></span><el-tag size="small" effect="plain">{{ modes.find(item => item.value === tool.mode)?.label }}</el-tag></button></section></el-drawer>
    <el-drawer v-model="memoriesOpen" title="长期记忆管理" size="520px"><p class="agent-tools-intro">已确认的用户和账号偏好会参与后续对话。任务状态、权限和浏览器状态仍以业务系统实时数据为准。</p><div v-loading="memoriesLoading" class="agent-memory-list"><div v-if="!memories.length && !memoriesLoading" class="agent-memory-empty">暂无已确认的长期记忆</div><div v-for="memory in memories" :key="memory.id" class="agent-memory-record"><div><strong>{{ memory.content }}</strong><small>{{ memory.account_id ? `账号：${memory.account_id}` : '用户级偏好' }} · {{ memory.memory_type }}</small></div><el-button text type="danger" size="small" @click="deleteMemory(memory)">删除</el-button></div></div></el-drawer>
  </div>
</template>
