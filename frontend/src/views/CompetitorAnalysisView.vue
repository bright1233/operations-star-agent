<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as echarts from 'echarts'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Role = { id: string; name: string; account_id: string | null; sync_status: string; profile_id: string }
type CollectionConfig = { account_id: string; enabled: boolean; window_start: string; window_end: string; max_scrolls: number; max_records: number; max_attempts: number; retry_delay_seconds: number; version: number }
type Run = { id: string; status: string; item_count: number; error_message: string | null; created_at: string; finished_at: string | null }
type Target = { id: string; handle: string; display_name: string; notes: string; enabled: boolean; config: CollectionConfig | null; latest_run: Run | null }
type Daily = { date: string; status: string; posts: number; likes: number; replies: number; reposts: number; views: number; engagement: number }
type TopItem = { id: string; text: string; author_handle: string; published_at: string; likes: number; replies: number; reposts: number; views: number; engagement: number; url: string }
type Performance = { summary: Record<string, number>; daily: Daily[]; top_items: TopItem[]; runs: Run[] }

const roles = ref<Role[]>([])
const targets = ref<Target[]>([])
const selectedId = ref('')
const performance = ref<Performance | null>(null)
const loading = ref(false)
const running = ref(false)
const metric = ref('engagement')
const period = ref<7 | 30>(7)
const chartRef = ref<HTMLElement | null>(null)
const addOpen = ref(false)
const configOpen = ref(false)
const saving = ref(false)
const addForm = ref({ handle: '', display_name: '', notes: '' })
const configForm = ref({ account_id: '', enabled: true, window_start: '02:00', window_end: '05:00', max_scrolls: 600, max_records: 500, max_attempts: 3, retry_delay_seconds: 60 })
const topPage = ref(1)
const runPage = ref(1)
const pageSize = 10
let chart: echarts.ECharts | null = null
let runPollTimer: number | undefined
let watchedRunId = ''

const selected = computed(() => targets.value.find((item) => item.id === selectedId.value) || null)
const readyRoles = computed(() => roles.value.filter((item) => item.account_id && item.sync_status === 'ready'))
const selectedRole = computed(() => roles.value.find((item) => item.account_id === selected.value?.config?.account_id))
const isCollecting = computed(() => ['queued', 'importing'].includes(selected.value?.latest_run?.status || ''))
const metrics: Array<[string, string]> = [['engagement', '综合互动'], ['views', '查看'], ['likes', '点赞'], ['replies', '评论'], ['reposts', '转发'], ['posts', '帖子数']]
const metricLabel = computed(() => metrics.find((item) => item[0] === metric.value)?.[1] || '综合互动')
const periodLabel = computed(() => `最近 ${period.value} 天`)
const summaryCards = computed(() => [
  ['采集帖子', performance.value?.summary.posts || 0],
  ['查看', performance.value?.summary.views || 0],
  ['点赞', performance.value?.summary.likes || 0],
  ['评论', performance.value?.summary.replies || 0],
  ['转发', performance.value?.summary.reposts || 0],
  ['综合互动', performance.value?.summary.engagement || 0],
])
const pagedTopItems = computed(() => performance.value?.top_items.slice((topPage.value - 1) * pageSize, topPage.value * pageSize) || [])
const pagedRuns = computed(() => performance.value?.runs.slice((runPage.value - 1) * pageSize, runPage.value * pageSize) || [])
const hasChartData = computed(() => Number(performance.value?.summary.posts || 0) > 0)

function statusLabel(status?: string) {
  return ({ queued: '等待执行', importing: '采集中', completed: '已完成', failed: '失败', created: '已创建' } as Record<string, string>)[status || ''] || '尚未执行'
}
function statusType(status?: string) { return status === 'completed' ? 'success' : status === 'failed' ? 'danger' : status ? 'warning' : 'info' }
const timezonePattern = /(Z|[+-]\d{2}:?\d{2})$/i
function formatTime(value?: string | null) {
  if (!value) return '-'
  const normalized = timezonePattern.test(value) ? value : `${value.replace(' ', 'T')}Z`
  return new Date(normalized).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' })
}
function compact(value: number) { return new Intl.NumberFormat('zh-CN', { notation: value >= 10000 ? 'compact' : 'standard', maximumFractionDigits: 1 }).format(value) }

function renderChart() {
  chart?.dispose()
  chart = null
  if (!chartRef.value || !hasChartData.value) return
  chart = echarts.init(chartRef.value)
  const rows = (performance.value?.daily || []).filter((item) => item.status === 'completed')
  chart.setOption({
    animation: false,
    grid: { left: 52, right: 26, top: 34, bottom: 38 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', boundaryGap: false, data: rows.map((item) => item.date.slice(5)) },
    yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: '#e8edf2' } } },
    series: [{ name: metricLabel.value, type: 'line', smooth: false, symbolSize: 7, data: rows.map((item) => item[metric.value as keyof Daily] || 0), lineStyle: { width: 2, color: '#16866f' }, itemStyle: { color: '#16866f' }, areaStyle: { color: 'rgba(22,134,111,.08)' } }],
  })
}

async function loadWorkspace(silent = false) {
  if (!silent) loading.value = true
  try {
    const [targetResponse, roleResponse] = await Promise.all([api.get('/competitors/workspace'), api.get('/roles')])
    const previousId = selectedId.value
    targets.value = targetResponse.data
    roles.value = roleResponse.data
    if (!selectedId.value || !targets.value.some((item) => item.id === selectedId.value)) selectedId.value = targets.value[0]?.id || ''
    const activeRun = targets.value.find((item) => item.id === selectedId.value)?.latest_run
    if (activeRun && ['queued', 'importing'].includes(activeRun.status)) watchCollectionRun(activeRun.id)
    return previousId === selectedId.value
  } catch { if (!silent) ElMessage.error('竞品分析数据加载失败') }
  finally { if (!silent) loading.value = false }
  return false
}

async function loadPerformance() {
  if (!selectedId.value) { performance.value = null; return }
  try {
    performance.value = (await api.get(`/competitors/${selectedId.value}/performance`, { params: { days: period.value } })).data
    await nextTick()
    renderChart()
  } catch { ElMessage.error('竞品数据加载失败') }
}

async function refreshPage(silent = false) {
  const selectionUnchanged = await loadWorkspace(silent)
  if (selectionUnchanged && selectedId.value) await loadPerformance()
}

function stopRunPolling() {
  if (runPollTimer) window.clearInterval(runPollTimer)
  runPollTimer = undefined
  watchedRunId = ''
}

function watchCollectionRun(runId: string) {
  if (!runId || watchedRunId === runId) return
  stopRunPolling()
  watchedRunId = runId
  const check = async () => {
    try {
      const run = (await api.get(`/analysis-runs/${runId}`)).data as Run
      if (!['queued', 'importing'].includes(run.status)) {
        stopRunPolling()
        await refreshPage(true)
        ElMessage[run.status === 'completed' ? 'success' : 'error'](
          run.status === 'completed' ? '竞品采集完成，数据已更新' : (run.error_message || '竞品采集失败'),
        )
      }
    } catch {
      stopRunPolling()
    }
  }
  void check()
  runPollTimer = window.setInterval(() => { void check() }, 5000)
}

async function createTarget() {
  saving.value = true
  try {
    const created = (await api.post('/competitors', addForm.value)).data
    addOpen.value = false
    addForm.value = { handle: '', display_name: '', notes: '' }
    await loadWorkspace()
    selectedId.value = created.id
    openConfig()
    ElMessage.success('竞品已添加，请配置执行角色')
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '添加竞品失败') }
  finally { saving.value = false }
}

function openConfig() {
  if (!selected.value) return
  const current = selected.value.config
  configForm.value = current ? { account_id: current.account_id, enabled: current.enabled, window_start: current.window_start, window_end: current.window_end, max_scrolls: current.max_scrolls, max_records: current.max_records, max_attempts: current.max_attempts, retry_delay_seconds: current.retry_delay_seconds } : { account_id: readyRoles.value[0]?.account_id || '', enabled: true, window_start: '02:00', window_end: '05:00', max_scrolls: 600, max_records: 500, max_attempts: 3, retry_delay_seconds: 60 }
  configOpen.value = true
}

async function saveConfig() {
  if (!selected.value || !configForm.value.account_id) return ElMessage.warning('请选择执行角色')
  saving.value = true
  try {
    await api.put(`/competitors/${selected.value.id}/config`, configForm.value)
    configOpen.value = false
    await refreshPage()
    ElMessage.success('竞品采集配置已保存')
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '保存配置失败') }
  finally { saving.value = false }
}

async function runNow() {
  if (!selected.value?.config) return openConfig()
  running.value = true
  try {
    const response = (await api.post(`/competitors/${selected.value.id}/run`)).data as { run_id: string }
    await refreshPage(true)
    watchCollectionRun(response.run_id)
    ElMessage.success('竞品采集已进入执行队列')
  } catch (error: any) {
    if (error.response?.status === 409) {
      await refreshPage(true)
      const activeRun = selected.value?.latest_run
      if (activeRun && ['queued', 'importing'].includes(activeRun.status)) watchCollectionRun(activeRun.id)
      ElMessage.info('采集任务仍在后台执行，完成后会自动更新数据')
    } else {
      ElMessage.error(error.response?.data?.detail || '启动采集失败')
    }
  }
  finally { running.value = false }
}

async function toggleTarget(target: Target) {
  try { await api.patch(`/competitors/${target.id}`, { enabled: !target.enabled }); await refreshPage(true) }
  catch { ElMessage.error('竞品状态更新失败') }
}

async function removeTarget(target: Target) {
  try {
    await ElMessageBox.confirm(`确认删除竞品 @${target.handle}？历史采集结果将保留。`, '删除竞品', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
    await api.delete(`/competitors/${target.id}`)
    await loadWorkspace()
    ElMessage.success('竞品已删除')
  } catch (error: any) { if (error !== 'cancel' && error !== 'close') ElMessage.error(error.response?.data?.detail || '删除竞品失败') }
}

watch(selectedId, () => { topPage.value = 1; runPage.value = 1; void loadPerformance() })
watch([period, metric], () => { if (selectedId.value) void loadPerformance() })
const autoRefresh = useAutoRefresh(() => refreshPage(true), 10000)
onMounted(() => { void refreshPage(); autoRefresh.start() })
onBeforeUnmount(() => { chart?.dispose(); stopRunPolling() })
</script>

<template>
  <div class="competitor-page page-grid" v-loading="loading">
    <AppPageHeader title="竞品分析" description="通过已绑定的 BitBrowser 角色环境采集竞品公开主帖，支持每日自动执行与趋势分析。">
      <template #actions><el-button @click="refreshPage">刷新数据</el-button><el-button type="primary" @click="addOpen = true">+ 添加竞品</el-button></template>
    </AppPageHeader>
    <div class="competitor-layout">
      <aside class="panel competitor-sidebar">
        <div class="panel-title"><span>竞品账号</span><el-tag size="small" type="info">{{ targets.length }}</el-tag></div>
        <div v-if="targets.length" class="competitor-target-list">
          <button v-for="target in targets" :key="target.id" class="competitor-target" :class="{ active: target.id === selectedId }" @click="selectedId = target.id">
            <span class="competitor-avatar">{{ (target.display_name || target.handle).slice(0, 1).toUpperCase() }}</span>
            <span class="competitor-target-copy"><strong>{{ target.display_name || `@${target.handle}` }}</strong><small>@{{ target.handle }}</small></span>
            <span class="target-state" :class="target.enabled ? 'enabled' : 'disabled'"></span>
          </button>
        </div>
        <el-empty v-else description="尚未添加竞品" :image-size="72"/>
      </aside>

      <main v-if="selected" class="competitor-main">
        <section class="panel competitor-commandbar">
          <div><div class="competitor-name"><strong>{{ selected.display_name || `@${selected.handle}` }}</strong><el-tag :type="selected.enabled ? 'success' : 'info'" size="small">{{ selected.enabled ? '监控中' : '已停用' }}</el-tag><el-tag :type="statusType(selected.latest_run?.status)" size="small">{{ statusLabel(selected.latest_run?.status) }}</el-tag></div><p>@{{ selected.handle }} · 执行环境：{{ selectedRole?.name || '未配置' }} · 最近采集：{{ formatTime(selected.latest_run?.finished_at || selected.latest_run?.created_at) }}</p></div>
          <div class="competitor-actions"><div class="toolbar-field"><span class="toolbar-label">趋势周期</span><el-select v-model="period" aria-label="趋势周期" style="width:112px"><el-option label="最近 7 天" :value="7"/><el-option label="最近 30 天" :value="30"/></el-select></div><el-button @click="toggleTarget(selected)">{{ selected.enabled ? '停用' : '启用' }}</el-button><el-button @click="openConfig">采集配置</el-button><el-button type="primary" :loading="running || isCollecting" :disabled="!selected.enabled || isCollecting" @click="runNow">{{ isCollecting ? '后台采集中' : '立即采集' }}</el-button><el-button type="danger" plain @click="removeTarget(selected)">删除</el-button></div>
        </section>

        <div class="metric-grid competitor-metrics"><article v-for="card in summaryCards" :key="String(card[0])" class="metric-card"><span>{{ card[0] }}</span><strong>{{ compact(Number(card[1])) }}</strong><small>最近一次成功采集</small></article></div>

        <section class="panel competitor-chart-panel"><div class="panel-title"><span>{{ periodLabel }}{{ metricLabel }}趋势</span><div class="toolbar-field"><span class="toolbar-label">指标</span><el-select v-model="metric" style="width:130px"><el-option v-for="item in metrics" :key="item[0]" :label="item[1]" :value="item[0]"/></el-select></div></div><div v-if="hasChartData" ref="chartRef" class="competitor-chart"></div><div v-else class="competitor-chart-empty">完成一次采集后展示趋势图</div></section>

        <section class="panel competitor-table-panel"><div class="panel-title"><span>高表现帖子</span><small>按参考系统的加权互动分排序</small></div><el-table :data="pagedTopItems" class="data-table" table-layout="fixed"><el-table-column label="帖子内容" min-width="330" align="left" header-align="left"><template #default="scope"><el-tooltip :content="scope.row.text || '无文本内容'" placement="top"><span class="competitor-post-text">{{ scope.row.text || '无文本内容' }}</span></el-tooltip><small class="health-note">{{ formatTime(scope.row.published_at) }}</small></template></el-table-column><el-table-column prop="views" label="查看" width="90" align="right" header-align="right"/><el-table-column prop="likes" label="点赞" width="80" align="right" header-align="right"/><el-table-column prop="replies" label="评论" width="80" align="right" header-align="right"/><el-table-column prop="reposts" label="转发" width="80" align="right" header-align="right"/><el-table-column prop="engagement" label="综合互动" width="100" align="right" header-align="right"/></el-table><div v-if="performance?.top_items.length" class="table-pagination"><el-pagination v-model:current-page="topPage" :page-size="pageSize" :total="performance.top_items.length" layout="total, prev, pager, next" background/></div></section>

        <section class="panel competitor-runs"><div class="panel-title"><span>采集记录</span><small>手动与每日自动采集共用同一记录</small></div><el-table :data="pagedRuns" class="data-table" table-layout="fixed"><el-table-column label="时间" width="190" align="center" header-align="center"><template #default="scope">{{ formatTime(scope.row.created_at) }}</template></el-table-column><el-table-column label="状态" width="100" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><div class="table-status-group"><el-tag :type="statusType(scope.row.status)" size="small">{{ statusLabel(scope.row.status) }}</el-tag></div></template></el-table-column><el-table-column prop="item_count" label="采集数量" width="110" align="right" header-align="right"/><el-table-column label="结果" min-width="260" align="left" header-align="left"><template #default="scope"><span class="run-result" :title="scope.row.error_message || ''">{{ scope.row.error_message || (scope.row.status === 'completed' ? '采集完成' : '等待执行结果') }}</span></template></el-table-column></el-table><div v-if="performance?.runs.length" class="table-pagination"><el-pagination v-model:current-page="runPage" :page-size="pageSize" :total="performance.runs.length" layout="total, prev, pager, next" background/></div></section>
      </main>
      <section v-else class="panel competitor-empty"><el-empty description="添加竞品后即可配置采集与查看分析结果"><el-button type="primary" @click="addOpen = true">添加第一个竞品</el-button></el-empty></section>
    </div>

    <el-dialog v-model="addOpen" title="添加竞品账号" width="520px"><el-form label-position="top"><el-form-item label="X 用户名"><el-input v-model="addForm.handle" placeholder="例如 @example"/></el-form-item><el-form-item label="显示名称"><el-input v-model="addForm.display_name" placeholder="便于运营识别，可留空"/></el-form-item><el-form-item label="备注"><el-input v-model="addForm.notes" type="textarea" :rows="3" placeholder="记录竞品定位或关注原因"/></el-form-item></el-form><template #footer><el-button @click="addOpen = false">取消</el-button><el-button type="primary" :loading="saving" @click="createTarget">添加并配置</el-button></template></el-dialog>

    <el-dialog v-model="configOpen" title="竞品采集配置" width="720px"><p class="collection-intro">选择一个已同步角色作为只读采集环境。系统将在设定窗口内每日采集一次，也可手动立即执行。</p><el-form label-position="top" class="competitor-config-grid"><el-form-item label="执行角色" class="wide"><el-select v-model="configForm.account_id" class="full-width"><el-option v-for="role in readyRoles" :key="role.id" :label="`${role.name} · Profile ${role.profile_id}`" :value="role.account_id!"/></el-select></el-form-item><el-form-item label="每日自动采集"><el-switch v-model="configForm.enabled" active-text="启用" inactive-text="暂停"/></el-form-item><el-form-item label="开始时间"><el-time-picker v-model="configForm.window_start" value-format="HH:mm" format="HH:mm" class="full-width"/></el-form-item><el-form-item label="结束时间"><el-time-picker v-model="configForm.window_end" value-format="HH:mm" format="HH:mm" class="full-width"/></el-form-item><el-form-item label="最大滚动次数"><el-input-number v-model="configForm.max_scrolls" :min="1" :max="2000" class="full-width"/></el-form-item><el-form-item label="最大记录数"><el-input-number v-model="configForm.max_records" :min="1" :max="2000" class="full-width"/></el-form-item><el-form-item label="最大尝试次数"><el-input-number v-model="configForm.max_attempts" :min="1" :max="10" class="full-width"/></el-form-item><el-form-item label="重试间隔（秒）"><el-input-number v-model="configForm.retry_delay_seconds" :min="10" :max="1800" :step="10" class="full-width"/></el-form-item></el-form><template #footer><el-button @click="configOpen = false">取消</el-button><el-button type="primary" :loading="saving" @click="saveConfig">保存配置</el-button></template></el-dialog>
  </div>
</template>
