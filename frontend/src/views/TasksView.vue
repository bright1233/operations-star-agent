<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'

type Role = { id: string; name: string; role_id: string; account_id: string | null; sync_status: string }
type Template = { id: string; name: string; type: string; target_accounts: string[]; params: Record<string, any>; schedule_config: Record<string, any>; last_run_at: string | null; next_run_at: string | null; enabled: boolean; pause_reason?: string | null; paused_at?: string | null }
type Event = { id: string; time: string; action: string; resourceId: string | null; templateId?: string; taskType?: string; accountId?: string | null; collectionKind?: string; competitorHandle?: string | null; details: Record<string, any> }
type Task = { id: string; type: string; status: string; params: Record<string, any>; created_at: string; updated_at: string; last_error: string | null }
type RuntimeProgress = { task_id: string; status: string; runtime_active: boolean; runtime_status?: string; stage: string; progress: number; published: number; published_comment_count?: number; total: number; draft_count: number; updated_at: string | null; can_cancel?: boolean; cancel_risk?: string | null; events: Array<{ time: string; action: string; details: Record<string, any> }> }
const roles = ref<Role[]>([]); const templates = ref<Template[]>([]); const events = ref<Event[]>([]); const tasks = ref<Task[]>([])
const runtimeProgress = ref<Record<string, RuntimeProgress>>({}); const runtimeEvents = ref<Event[]>([])
const startingTemplateIds = ref<Set<string>>(new Set())
const cancellingTaskIds = ref<Set<string>>(new Set())
const pausingTaskIds = ref<Set<string>>(new Set())
const togglingTemplateIds = ref<Set<string>>(new Set())
const roleFilter = ref('all'); const taskTypeFilter = ref('all'); const logRoleFilter = ref('all'); const logTypeFilter = ref('all'); const logTimeFilter = ref('all')
const dialog = ref(false); const editing = ref<Template | null>(null); const saving = ref(false)
const taskPage = ref(1); const taskPageSize = 10; const logPage = ref(1); const logPageSize = 10
const form = reactive({ role_id: '', type: 'x.post.publish', name: '', start: '09:00', end: '18:00', daily_limit: 1, min_gap: 30, max_gap: 45, like_probability: 15, session_duration_min_seconds: 90, session_duration_max_seconds: 180, scrolls_per_session_min: 4, scrolls_per_session_max: 8, dwell_min_seconds: 4, dwell_max_seconds: 12, open_detail_probability: 0, excluded_text_patterns: 'giveaway, airdrop, crypto signal', follow_enabled: false, follow_probability: 5 })
const typeLabel: Record<string, string> = { 'x.post.publish': '发帖', 'x.reply.draft': '自动评论', 'x.engagement.run': '浏览互动', 'analytics.collection': '数据采集' }
const timezonePattern = /(Z|[+-]\d{2}:?\d{2})$/i
function parseApiTime(value: string) {
  return new Date(timezonePattern.test(value) ? value : `${value.replace(' ', 'T')}Z`)
}
function formatTime(value: string) {
  return parseApiTime(value).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' })
}
const visible = computed(() => templates.value.filter((item) =>
  (roleFilter.value === 'all' || item.params.role_id === roleFilter.value)
  && (taskTypeFilter.value === 'all' || item.type === taskTypeFilter.value)
))
const pagedVisible = computed(() => visible.value.slice((taskPage.value - 1) * taskPageSize, taskPage.value * taskPageSize))
const activeRuntimeTaskIds = computed(() => new Set(Object.values(runtimeProgress.value).filter((item) => item.runtime_active).map((item) => item.task_id)))
const running = computed(() => tasks.value.filter((item) => ['queued', 'running'].includes(item.status) || activeRuntimeTaskIds.value.has(item.id)).length); const paused = computed(() => templates.value.filter((item) => !item.enabled).length); const executingCount = computed(() => tasks.value.filter((item) => item.status === 'running' || activeRuntimeTaskIds.value.has(item.id)).length); const failed = computed(() => tasks.value.filter((item) => item.status === 'failed').length)
const filteredEvents = computed(() => [...runtimeEvents.value, ...events.value].sort((left, right) => parseApiTime(right.time).getTime() - parseApiTime(left.time).getTime()).filter((event) => {
  const template = eventTemplate(event)
  const hours = logTimeFilter.value === '1h' ? 1 : logTimeFilter.value === '24h' ? 24 : logTimeFilter.value === '7d' ? 168 : 0
  const eventRoleId = template ? role(template)?.id : roles.value.find((item) => item.account_id === event.accountId)?.id
  const eventType = event.taskType || template?.type
  return (logRoleFilter.value === 'all' || eventRoleId === logRoleFilter.value) && (logTypeFilter.value === 'all' || eventType === logTypeFilter.value) && (!hours || Date.now() - parseApiTime(event.time).getTime() <= hours * 3600000)
}))
const pagedFilteredEvents = computed(() => filteredEvents.value.slice((logPage.value - 1) * logPageSize, logPage.value * logPageSize))
watch([roleFilter, taskTypeFilter], () => { taskPage.value = 1 })
watch([logRoleFilter, logTypeFilter, logTimeFilter], () => { logPage.value = 1 })
function role(template: Template) { const roleId = String(template.params.role_id || ''); const targetAccounts = Array.isArray(template.target_accounts) ? template.target_accounts : []; return roles.value.find((item) => item.id === roleId || item.role_id === roleId || (!!item.account_id && targetAccounts.includes(item.account_id))) }
function eventFor(template: Template) { return events.value.find((item) => item.resourceId === template.id) }
function eventTemplate(event: Event) { const templateId = event.templateId || event.resourceId || ''; return templates.value.find((item) => item.id === templateId) || templates.value.find((item) => item.id === tasks.value.find((task) => task.id === event.resourceId)?.params.template_id) }
function latestTask(template: Template) { const candidates = tasks.value.filter((item) => item.params.template_id === template.id); const active = candidates.filter((item) => ['pending', 'pending_approval', 'approved', 'paused', 'queued', 'running'].includes(item.status)); const source = active.length ? active : candidates; return source.sort((left, right) => { const leftTime = runtimeProgress.value[left.id]?.updated_at || left.updated_at || left.created_at; const rightTime = runtimeProgress.value[right.id]?.updated_at || right.updated_at || right.created_at; return parseApiTime(rightTime).getTime() - parseApiTime(leftTime).getTime() })[0] }
function taskStatusLabel(status: string) { const labels: Record<string, string> = { pending: '待执行', pending_approval: '待审批', approved: '已批准', paused: '已暂停', pause_requested: '暂停请求中', queued: '排队中', running: '执行中', needs_review: '待确认', success: '执行成功', partial_success: '部分完成', failed: '执行失败', cancelled: '已取消', rejected: '已拒绝' }; return labels[status] || status }
function taskErrorSummary(error: string | null) { const value = String(error || '').trim(); if (!value) return '未知原因'; if (/copy model configuration is missing.*apiKey/i.test(value)) return '文案模型 API Key 未传入，请重试'; const lines = value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean); const last = lines[lines.length - 1] || value; const summary = last.replace(/^[\w.]+(?:Error|Exception):\s*/, ''); return summary.length > 180 ? `${summary.slice(0, 177)}...` : summary }
function executionStatus(template: Template) { const task = latestTask(template); return task ? taskStatusLabel(task.status) : '暂无执行' }
function executionActive(template: Template) { const task = latestTask(template); return startingTemplateIds.value.has(template.id) || Boolean(task && ['pending', 'pending_approval', 'approved', 'paused', 'queued', 'running'].includes(task.status)) }
function taskPausable(task: Task | undefined) { return Boolean(task && ['pending', 'pending_approval', 'approved', 'queued'].includes(task.status)) }
function taskPaused(task: Task | undefined) { return task?.status === 'paused' }
function stopRisk(template: Template) { const task = latestTask(template); const runtime = task ? runtimeProgress.value[task.id] : undefined; return runtime?.runtime_status || '' }
function stopDisabled(template: Template) { const task = latestTask(template); const runtime = task ? runtimeProgress.value[task.id] : undefined; return startingTemplateIds.value.has(template.id) || runtime?.can_cancel === false || ['publishing', 'published', 'needs_review'].includes(stopRisk(template)) }
function stopLabel(template: Template) { if (startingTemplateIds.value.has(template.id)) return '提交中'; return stopDisabled(template) ? '正在确认发布' : '终止执行' }
function scheduleHint(template: Template) { if (template.enabled && template.next_run_at) return `下次 ${formatTime(template.next_run_at)}`; if (template.enabled) return '等待调度'; if (!template.enabled && template.paused_at && template.next_run_at) return `已暂停，原计划下次 ${formatTime(template.next_run_at)} 保留`; return '调度已暂停' }
function latest(template: Template) { const task = latestTask(template); if (task) { const progress = runtimeProgress.value[task.id]; if (progress?.updated_at && ['queued', 'running', 'partial_success'].includes(task.status)) return `${formatTime(progress.updated_at)} ${progress.stage}`; const label = task.status === 'failed' ? `执行失败：${taskErrorSummary(task.last_error)}` : task.status === 'partial_success' ? `部分完成：已发布 ${task.params.execution_summary?.published || progress?.published || 0}/${task.params.execution_summary?.total || progress?.total || 0} 条评论` : task.status === 'needs_review' ? `待人工确认：${taskErrorSummary(task.last_error || '请在 X 中核验发布结果')}` : task.status === 'cancelled' && task.last_error ? `已取消：${taskErrorSummary(task.last_error)}` : taskStatusLabel(task.status); return `${formatTime(task.updated_at)} ${label}` } const event = eventFor(template); return event ? `${formatTime(event.time)} ${event.action}` : '尚未执行' }
function progressText(template: Template) { if (startingTemplateIds.value.has(template.id)) return '正在提交执行任务'; const task = latestTask(template); const progress = task ? runtimeProgress.value[task.id] : undefined; if (!progress?.updated_at || !task || !['queued', 'running', 'partial_success'].includes(task.status)) return executionStatus(template); return progress.total ? `${progress.stage} (${progress.published}/${progress.total})` : progress.stage }
function eventTaskName(event: Event) { return event.taskType === 'analytics.collection' ? event.collectionKind === 'competitor' ? `竞品采集 · @${event.competitorHandle || '-'}` : `自动数据采集 · ${event.collectionKind === 'reply' ? '评论' : '主帖'}` : eventTemplate(event)?.name || event.resourceId || '-' }
const runtimeEventLabels: Record<string, string> = { runner_started: '评论运行器已启动', bitbrowser_profile_opened: '浏览器环境已启动', bitbrowser_cdp_available: '浏览器已连接', cycle_start: '开始执行评论轮次', scan_result: '已扫描时间线', vision_batch_start: '正在分析图片', vision_description: '图片分析完成', vision_exception: '图片分析超时', selection_request: '正在筛选评论目标', api_retry_wait: '模型响应异常，准备重试', api_empty_content: '模型返回空内容', api_failed: '本轮模型筛选失败', selection_empty_response: '本轮未筛选出目标', draft_request: '正在生成评论文案', draft_result: '已生成评论文案', drafts_saved: '评论文案已保存', publish_attempt: '正在发布评论', publish_confirmed: '已确认评论已发布', publish_result: '评论发布结果', wait: '等待下一个执行节点', browser_starting: '正在启动发帖浏览器', composing: '正在填写发帖内容', uploading: '正在上传视频素材', publishing: '正在提交帖子', published: '发帖已完成', needs_review: '等待确认发帖结果', retry_scheduled: '等待重试' }
async function refreshRuntimeProgress() { const candidates = tasks.value.filter((task) => ['x.reply.draft', 'x.post.publish'].includes(task.type) && ['queued', 'running', 'failed', 'partial_success'].includes(task.status)); if (!candidates.length) { runtimeProgress.value = {}; runtimeEvents.value = []; return }; const results = await Promise.all(candidates.map(async (task) => { try { return (await api.get(`/tasks/${task.id}/progress`)).data as RuntimeProgress } catch { return null } })); const next: Record<string, RuntimeProgress> = {}; const nextEvents: Event[] = []; for (const item of results) { if (!item) continue; next[item.task_id] = item; const task = tasks.value.find((entry) => entry.id === item.task_id); if (task) task.status = item.status; for (const [index, event] of item.events.entries()) { if (!event.time) continue; nextEvents.push({ id: `${item.task_id}-${event.time}-${index}`, time: event.time, action: runtimeEventLabels[event.action] || event.action, resourceId: item.task_id, templateId: task?.params.template_id, details: event.details }) } }; runtimeProgress.value = next; runtimeEvents.value = nextEvents }
let refreshPromise: Promise<void> | null = null
async function load(silent = false) {
  if (refreshPromise) return refreshPromise
  refreshPromise = (async () => {
    try {
      const [roleResponse, templateResponse, eventResponse, taskResponse] = await Promise.all([api.get('/roles'), api.get('/task-templates'), api.get('/tasks/activity'), api.get('/tasks')])
      roles.value = roleResponse.data
      templates.value = templateResponse.data
      events.value = eventResponse.data
      tasks.value = taskResponse.data
      await refreshRuntimeProgress()
      taskPage.value = Math.min(taskPage.value, Math.max(1, Math.ceil(visible.value.length / taskPageSize)))
      logPage.value = Math.min(logPage.value, Math.max(1, Math.ceil(filteredEvents.value.length / logPageSize)))
    } catch {
      if (!silent) ElMessage.error('任务中心加载失败')
    }
  })()
  try { await refreshPromise } finally { refreshPromise = null }
}
async function loadAfterMutation() { const activeRefresh = refreshPromise; if (activeRefresh) await activeRefresh; await load() }
function openNewType(type = 'x.post.publish') { editing.value = null; Object.assign(form, { role_id: roles.value.find((item) => item.account_id && item.sync_status === 'ready')?.id || '', type, name: '', start: '09:00', end: '18:00', daily_limit: 1, min_gap: 30, max_gap: 45, like_probability: 15, session_duration_min_seconds: 90, session_duration_max_seconds: 180, scrolls_per_session_min: 4, scrolls_per_session_max: 8, dwell_min_seconds: 4, dwell_max_seconds: 12, open_detail_probability: 0, excluded_text_patterns: 'giveaway, airdrop, crypto signal', follow_enabled: false, follow_probability: 5 }); dialog.value = true }
function openEdit(template: Template) { if (template.enabled) { ElMessage.warning('请先暂停任务，再进行配置'); return }; editing.value = template; Object.assign(form, { role_id: template.params.role_id || '', type: template.type, name: template.name, start: template.params.window_start || template.schedule_config.time || '09:00', end: template.params.window_end || '18:00', daily_limit: template.params.daily_limit || 1, min_gap: Math.round((template.params.interval_min_seconds || 1800) / 60), max_gap: Math.round((template.params.interval_max_seconds || 2700) / 60), like_probability: Math.round(Number(template.params.like_probability ?? 0.15) * 100), session_duration_min_seconds: Number(template.params.session_duration_min_seconds ?? 90), session_duration_max_seconds: Number(template.params.session_duration_max_seconds ?? 180), scrolls_per_session_min: Number(template.params.scrolls_per_session_min ?? 4), scrolls_per_session_max: Number(template.params.scrolls_per_session_max ?? 8), dwell_min_seconds: Number(template.params.dwell_min_seconds ?? 4), dwell_max_seconds: Number(template.params.dwell_max_seconds ?? 12), open_detail_probability: Math.round(Number(template.params.open_detail_probability ?? 0) * 100), excluded_text_patterns: Array.isArray(template.params.excluded_text_patterns) ? template.params.excluded_text_patterns.join(', ') : String(template.params.excluded_text_patterns ?? 'giveaway, airdrop, crypto signal'), follow_enabled: Boolean(template.params.follow_enabled), follow_probability: Math.round(Number(template.params.follow_probability ?? 0.05) * 100) }); dialog.value = true }
function payload() { const selected = roles.value.find((item) => item.id === form.role_id); if (!selected?.account_id) throw new Error('请选择已同步并关联 X 账号的角色'); if (form.type === 'x.engagement.run') { for (const [label, minimum, maximum] of [['浏览时长', form.session_duration_min_seconds, form.session_duration_max_seconds], ['滚动次数', form.scrolls_per_session_min, form.scrolls_per_session_max], ['停留时长', form.dwell_min_seconds, form.dwell_max_seconds]] as const) if (minimum > maximum) throw new Error(`${label}的最小值不能大于最大值`) }; const params: Record<string, any> = { role_id: selected.id, window_start: form.start, window_end: form.end, daily_limit: form.daily_limit }; if (form.type === 'x.post.publish') Object.assign(params, { media_type: 'video' }); if (form.type === 'x.reply.draft') Object.assign(params, { account_ids: [selected.account_id], interval_min_seconds: form.min_gap * 60, interval_max_seconds: form.max_gap * 60, candidate_limit: 10, max_scrolls: 5 }); if (form.type === 'x.engagement.run') Object.assign(params, { account_ids: [selected.account_id], like_probability: form.like_probability / 100, session_duration_min_seconds: form.session_duration_min_seconds, session_duration_max_seconds: form.session_duration_max_seconds, scrolls_per_session_min: form.scrolls_per_session_min, scrolls_per_session_max: form.scrolls_per_session_max, dwell_min_seconds: form.dwell_min_seconds, dwell_max_seconds: form.dwell_max_seconds, open_detail_probability: form.open_detail_probability / 100, excluded_text_patterns: form.excluded_text_patterns, follow_enabled: form.follow_enabled, follow_probability: form.follow_probability / 100 }); return { name: form.name.trim() || `${selected.name} 自动${typeLabel[form.type]}`, type: form.type, target_accounts: [selected.account_id], params, schedule_type: 'daily', schedule_config: { time: form.start }, enabled: editing.value ? editing.value.enabled : false } }
async function save() { saving.value = true; try { const body = payload(); editing.value ? await api.patch(`/task-templates/${editing.value.id}`, body) : await api.post('/task-templates', body); dialog.value = false; await loadAfterMutation(); ElMessage.success('任务配置已保存') } catch (error: any) { ElMessage.error(error.message || error.response?.data?.detail || '保存失败') } finally { saving.value = false } }
async function toggle(template: Template) {
  if (togglingTemplateIds.value.has(template.id)) return
  togglingTemplateIds.value = new Set([...togglingTemplateIds.value, template.id])
  try {
    if (template.enabled) {
      const result = await ElMessageBox.prompt('暂停后调度器不再生成新任务，原计划和已保留的下次执行时间不受影响。', '确认暂停调度', { confirmButtonText: '暂停调度', cancelButtonText: '取消', inputPlaceholder: '暂停原因（可选）', type: 'warning' }).catch(() => null)
      if (!result) return
      await api.post(`/task-templates/${template.id}/pause`, { reason: result.value || '' })
      await loadAfterMutation()
      ElMessage.success('定时调度已暂停，恢复时将继续原计划')
    } else {
      await api.post(`/task-templates/${template.id}/resume`, { run_now: false })
      await loadAfterMutation()
      ElMessage.success('定时调度已恢复')
    }
  } catch (error: any) {
    await loadAfterMutation()
    ElMessage.error(error.response?.data?.detail || '任务调度状态更新失败')
  } finally {
    const next = new Set(togglingTemplateIds.value); next.delete(template.id); togglingTemplateIds.value = next
  }
}
async function pauseLatestTask(template: Template) {
  const task = latestTask(template)
  if (!task || !taskPausable(task) || pausingTaskIds.value.has(task.id)) return
  try {
    const result = await ElMessageBox.prompt('暂停会保留任务的全部计划与审批状态，恢复后按原时间继续。', '确认暂停任务', { confirmButtonText: '暂停任务', cancelButtonText: '取消', inputPlaceholder: '暂停原因（可选）', type: 'warning' }).catch(() => null)
    if (!result) return
    pausingTaskIds.value = new Set([...pausingTaskIds.value, task.id])
    const paused = (await api.post(`/tasks/${task.id}/pause`, { reason: result.value || '' })).data as Task
    tasks.value = tasks.value.map((item) => item.id === paused.id ? paused : item)
    await loadAfterMutation()
    ElMessage.success('任务已暂停，可随时恢复')
  } catch (error: any) {
    await loadAfterMutation()
    ElMessage.error(error.response?.data?.detail || '任务暂停失败')
  } finally {
    if (task) { const next = new Set(pausingTaskIds.value); next.delete(task.id); pausingTaskIds.value = next }
  }
}
async function resumeLatestTask(template: Template, runNow = false) {
  const task = latestTask(template)
  if (!task || !taskPaused(task) || pausingTaskIds.value.has(task.id)) return
  try {
    pausingTaskIds.value = new Set([...pausingTaskIds.value, task.id])
    const resumed = (await api.post(`/tasks/${task.id}/resume`, { run_now: runNow })).data as Task
    tasks.value = tasks.value.map((item) => item.id === resumed.id ? resumed : item)
    await loadAfterMutation()
    ElMessage.success(runNow ? '任务已恢复，将立即进入队列' : '任务已恢复，按原计划时间执行')
  } catch (error: any) {
    await loadAfterMutation()
    ElMessage.error(error.response?.data?.detail || '任务恢复失败')
  } finally {
    const next = new Set(pausingTaskIds.value); next.delete(task.id); pausingTaskIds.value = next
  }
}
async function start(template: Template) { try { await ElMessageBox.confirm(`将立即以 Live 模式执行“${template.name}”，可能会在 X 上产生实际操作。`, '确认立即执行', { confirmButtonText: '立即执行', cancelButtonText: '取消', type: 'warning' }); startingTemplateIds.value = new Set([...startingTemplateIds.value, template.id]); const task = (await api.post(`/task-templates/${template.id}/run`)).data as Task; tasks.value = [task, ...tasks.value.filter((item) => item.id !== task.id)]; const dispatched = (await api.post(`/tasks/${task.id}/dispatch`)).data as Task; tasks.value = tasks.value.map((item) => item.id === dispatched.id ? dispatched : item); await loadAfterMutation(); ElMessage.success('执行任务已提交，状态将自动更新') } catch (error: any) { if (error !== 'cancel' && error !== 'close') { await loadAfterMutation(); ElMessage.error(error.response?.data?.detail || '立即执行失败') } } finally { const next = new Set(startingTemplateIds.value); next.delete(template.id); startingTemplateIds.value = next } }
async function stop(template: Template) { const task = latestTask(template); if (!task || !executionActive(template) || stopDisabled(template)) return; try { await ElMessageBox.confirm(`将终止“${template.name}”的本次执行。若任务已进入提交阶段，系统会要求核验 X 的实际结果。`, '确认终止执行', { confirmButtonText: '终止执行', cancelButtonText: '继续执行', confirmButtonClass: 'el-button--danger', type: 'warning' }); cancellingTaskIds.value = new Set([...cancellingTaskIds.value, task.id]); const cancelled = (await api.post(`/tasks/${task.id}/cancel`)).data as Task; tasks.value = tasks.value.map((item) => item.id === cancelled.id ? cancelled : item); await loadAfterMutation(); ElMessage.success('终止请求已提交，正在清理浏览器任务') } catch (error: any) { if (error !== 'cancel' && error !== 'close') { await loadAfterMutation(); ElMessage.error(error.response?.data?.detail || '终止执行失败') } } finally { const next = new Set(cancellingTaskIds.value); next.delete(task.id); cancellingTaskIds.value = next } }
async function confirmPost(task: Task) { try { await ElMessageBox.confirm('请仅在已确认 X 中确实出现该帖后继续，确认后不会再次发布。', '确认发布结果', { confirmButtonText: '确认已发布', cancelButtonText: '取消', type: 'warning' }); await api.post(`/tasks/${task.id}/confirm`, { note: 'Verified manually in X profile' }); await load(); ElMessage.success('已确认发布结果') } catch (error: any) { if (error !== 'cancel' && error !== 'close') ElMessage.error(error.response?.data?.detail || '确认发布失败') } }
async function remove(template: Template) { try { await ElMessageBox.confirm(`删除“${template.name}”将同时取消尚未完成的执行任务。`, '确认删除任务', { confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger', type: 'warning' }); await api.delete(`/task-templates/${template.id}`); await load(); ElMessage.success('任务已删除') } catch (error: any) { if (error !== 'cancel' && error !== 'close') ElMessage.error('删除任务失败') } }
let refreshTimer: number | undefined
onMounted(async () => { await load(); refreshTimer = window.setInterval(() => { void load(true) }, 3000) })
onUnmounted(() => { if (refreshTimer) window.clearInterval(refreshTimer) })
</script>

<template>
  <div class="task-console page-grid">
    <section class="task-hero"><div><h2>任务自动执行中心</h2><p>按角色管理自动发帖 / 自动回复 / 自动浏览互动任务；定时调度与立即执行相互独立。</p></div><div class="task-health"><span>调度器：正常</span><div><el-tag type="success">当前实际执行 {{ executingCount }}</el-tag><el-tag type="success">运行中 {{ running }}</el-tag><el-tag type="info">已暂停 {{ paused }}</el-tag><el-tag :type="failed ? 'danger' : 'info'">失败记录 {{ failed }}</el-tag><el-button plain size="small" @click="$router.push('/analysis')">数据可视化</el-button><el-button size="small" @click="load">刷新</el-button></div></div></section>
    <section class="panel"><div class="task-section-title"><h2>任务显示</h2><div class="analysis-inline-fields task-filter-bar"><div class="toolbar-field"><span class="toolbar-label">角色筛选</span><el-select v-model="roleFilter" style="width: 160px"><el-option label="全部角色" value="all"/><el-option v-for="item in roles" :key="item.id" :label="item.name" :value="item.id"/></el-select></div><div class="toolbar-field"><span class="toolbar-label">任务类型</span><el-select v-model="taskTypeFilter" style="width: 130px"><el-option label="全部类型" value="all"/><el-option v-for="(label, type) in typeLabel" :key="type" :label="label" :value="type"/></el-select></div><el-dropdown trigger="click" @command="openNewType"><el-button type="primary">+ 新增任务</el-button><template #dropdown><el-dropdown-menu><el-dropdown-item command="x.post.publish">新增发帖任务</el-dropdown-item><el-dropdown-item command="x.reply.draft">新增评论任务</el-dropdown-item><el-dropdown-item command="x.engagement.run">新增浏览互动任务</el-dropdown-item></el-dropdown-menu></template></el-dropdown></div></div>
      <el-table :data="pagedVisible" class="data-table task-reference-table" table-layout="fixed">
        <el-table-column label="角色" width="170" align="left" header-align="left"><template #default="scope"><strong>{{ role(scope.row)?.name || '未关联角色' }}</strong><small class="health-note">{{ role(scope.row) ? (role(scope.row)?.sync_status === 'ready' ? '角色已同步' : '待同步') : '请重新配置任务' }}</small></template></el-table-column>
        <el-table-column label="任务名称" min-width="210" align="left" header-align="left"><template #default="scope"><strong>{{ scope.row.name }}</strong><small class="health-note">ID: {{ scope.row.id }}</small></template></el-table-column>
        <el-table-column label="类型" width="100" align="center" header-align="center"><template #default="scope">{{ typeLabel[scope.row.type] }}</template></el-table-column>
        <el-table-column label="调度状态" width="175" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><el-tag :type="scope.row.enabled ? 'success' : 'info'">{{ scope.row.enabled ? '已启用' : '已暂停' }}</el-tag><small class="health-note">{{ scheduleHint(scope.row) }}</small></template></el-table-column>
        <el-table-column label="执行时间" width="145" align="center" header-align="center"><template #default="scope">{{ scope.row.params.window_start || '-' }} - {{ scope.row.params.window_end || '-' }}</template></el-table-column>
        <el-table-column label="每日上限" width="100" align="right" header-align="right"><template #default="scope">{{ scope.row.params.daily_limit || '-' }} / 天</template></el-table-column>
        <el-table-column label="评论间隔" width="110" align="center" header-align="center"><template #default="scope">{{ scope.row.type === 'x.reply.draft' ? `${Math.round((scope.row.params.interval_min_seconds || 1800) / 60)}-${Math.round((scope.row.params.interval_max_seconds || 2700) / 60)} 分钟` : '-' }}</template></el-table-column>
        <el-table-column label="运行进度" min-width="220" align="left" header-align="left"><template #default="scope">{{ progressText(scope.row) }}</template></el-table-column>
        <el-table-column label="最近执行" min-width="190" align="left" header-align="left"><template #default="scope"><el-tooltip :content="latest(scope.row)" placement="top" :show-after="300"><span class="task-recent">{{ latest(scope.row) }}</span></el-tooltip></template></el-table-column>
        <el-table-column label="操作" width="500" align="center" header-align="center"><template #default="scope"><div class="table-action-group"><el-button size="small" @click="openEdit(scope.row)">配置</el-button><el-button v-if="executionActive(scope.row)" size="small" type="danger" plain :loading="cancellingTaskIds.has(latestTask(scope.row)?.id || '')" :disabled="stopDisabled(scope.row)" @click="stop(scope.row)">{{ stopLabel(scope.row) }}</el-button><el-button v-else size="small" type="primary" plain :loading="startingTemplateIds.has(scope.row.id)" @click="start(scope.row)">立即执行</el-button><el-button v-if="taskPausable(latestTask(scope.row))" size="small" type="warning" plain :loading="pausingTaskIds.has(latestTask(scope.row)?.id || '')" @click="pauseLatestTask(scope.row)">暂停任务</el-button><el-button v-if="taskPaused(latestTask(scope.row))" size="small" type="success" plain :loading="pausingTaskIds.has(latestTask(scope.row)?.id || '')" @click="resumeLatestTask(scope.row)">恢复任务</el-button><el-button size="small" :type="scope.row.enabled ? 'warning' : 'success'" :loading="togglingTemplateIds.has(scope.row.id)" @click="toggle(scope.row)">{{ scope.row.enabled ? '暂停调度' : '恢复调度' }}</el-button><el-button v-if="latestTask(scope.row)?.status === 'needs_review'" size="small" type="primary" plain @click="confirmPost(latestTask(scope.row)!)">确认发布</el-button><el-button size="small" type="danger" plain @click="remove(scope.row)">删除</el-button></div></template></el-table-column>
      </el-table>
      <div v-if="visible.length" class="table-pagination"><el-pagination v-model:current-page="taskPage" :page-size="taskPageSize" :total="visible.length" layout="total, prev, pager, next" background/></div>
      <p class="task-note">说明：“启用调度”按设定时间自动运行；“立即执行”会在确认后提交一次 Live 任务。同一 Profile 不会并发执行多个自动化任务。</p>
    </section>
    <section class="panel task-logs"><div class="task-section-title"><h2>日志记录</h2><div class="analysis-inline-fields task-filter-bar"><div class="toolbar-field"><span class="toolbar-label">角色</span><el-select v-model="logRoleFilter" style="width: 180px"><el-option label="全部角色" value="all"/><el-option v-for="item in roles" :key="item.id" :label="item.name" :value="item.id"/></el-select></div><div class="toolbar-field"><span class="toolbar-label">类型</span><el-select v-model="logTypeFilter" style="width: 120px"><el-option label="全部" value="all"/><el-option v-for="(label, type) in typeLabel" :key="type" :label="label" :value="type"/></el-select></div><div class="toolbar-field"><span class="toolbar-label">时间</span><el-select v-model="logTimeFilter" style="width: 130px"><el-option label="全部时间" value="all"/><el-option label="最近 1 小时" value="1h"/><el-option label="最近 24 小时" value="24h"/><el-option label="最近 7 天" value="7d"/></el-select></div></div></div><el-table :data="pagedFilteredEvents" class="data-table task-log-table" table-layout="fixed" max-height="300"><el-table-column label="时间" width="190" align="center" header-align="center"><template #default="scope">{{ formatTime(scope.row.time) }}</template></el-table-column><el-table-column prop="action" label="事件" width="210" align="left" header-align="left"/><el-table-column label="任务" min-width="260" align="left" header-align="left"><template #default="scope">{{ eventTaskName(scope.row) }}</template></el-table-column><el-table-column label="详情" min-width="280" align="left" header-align="left"><template #default="scope">{{ JSON.stringify(scope.row.details) }}</template></el-table-column></el-table><div v-if="filteredEvents.length" class="table-pagination"><el-pagination v-model:current-page="logPage" :page-size="logPageSize" :total="filteredEvents.length" layout="total, prev, pager, next" background/></div></section>
    <el-dialog v-model="dialog" :title="editing ? '配置任务' : '新增任务'" width="760px"><p class="task-form-note">保存只更新任务配置。保存后可选择“启用调度”按时运行，或“立即执行”提交一次任务。</p><el-form label-position="top" class="task-form-grid"><el-form-item label="角色"><el-select v-model="form.role_id" class="full-width"><el-option v-for="item in roles.filter((role) => role.account_id && role.sync_status === 'ready')" :key="item.id" :label="`${item.name} · ${item.role_id}`" :value="item.id"/></el-select></el-form-item><el-form-item label="任务类型"><el-select v-model="form.type" class="full-width"><el-option label="自动发帖" value="x.post.publish"/><el-option label="自动评论" value="x.reply.draft"/><el-option label="自动浏览互动" value="x.engagement.run"/></el-select></el-form-item><el-form-item label="任务名称"><el-input v-model="form.name" placeholder="留空自动生成"/></el-form-item><el-form-item label="开始时间"><el-time-picker v-model="form.start" value-format="HH:mm" class="full-width"/></el-form-item><el-form-item label="结束时间"><el-time-picker v-model="form.end" value-format="HH:mm" class="full-width"/></el-form-item><el-form-item v-if="form.type !== 'x.engagement.run'" label="每日上限"><el-input-number v-model="form.daily_limit" :min="1" :max="100"/></el-form-item><el-form-item v-if="form.type === 'x.reply.draft'" label="评论间隔"><div class="number-range"><el-input-number v-model="form.min_gap" :min="1"/><span>至</span><el-input-number v-model="form.max_gap" :min="1"/><span>分钟</span></div></el-form-item><template v-if="form.type === 'x.engagement.run'"><el-form-item label="点赞概率"><div class="number-range"><el-input-number v-model="form.like_probability" :min="0" :max="100" :step="1"/><span>%</span></div></el-form-item><el-form-item label="浏览时长"><div class="number-range"><el-input-number v-model="form.session_duration_min_seconds" :min="30" :max="1800"/><span>至</span><el-input-number v-model="form.session_duration_max_seconds" :min="30" :max="1800"/><span>秒</span></div></el-form-item><el-form-item label="滚动次数"><div class="number-range"><el-input-number v-model="form.scrolls_per_session_min" :min="1" :max="100"/><span>至</span><el-input-number v-model="form.scrolls_per_session_max" :min="1" :max="100"/><span>次</span></div></el-form-item><el-form-item label="停留时长"><div class="number-range"><el-input-number v-model="form.dwell_min_seconds" :min="1" :max="120"/><span>至</span><el-input-number v-model="form.dwell_max_seconds" :min="1" :max="120"/><span>秒</span></div></el-form-item><el-form-item label="进入详情页概率"><div class="number-range"><el-input-number v-model="form.open_detail_probability" :min="0" :max="100" :step="1"/><span>%</span></div></el-form-item><el-form-item label="开启自动关注"><el-switch v-model="form.follow_enabled" active-text="开启" inactive-text="关闭"/></el-form-item><el-form-item label="关注概率"><div class="number-range"><el-input-number v-model="form.follow_probability" :min="0" :max="100" :step="1" :disabled="!form.follow_enabled"/><span>%</span></div></el-form-item><el-form-item label="排除关键词" class="model-field-wide"><el-input v-model="form.excluded_text_patterns" placeholder="多个关键词用逗号分隔"/></el-form-item></template></el-form><template #footer><el-button @click="dialog = false">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存配置</el-button></template></el-dialog>
  </div>
</template>
