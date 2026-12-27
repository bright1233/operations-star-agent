<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts'
import { api } from '../api'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Account = { id: string; username: string; display_name: string }
type Role = { id: string; name: string; account_id: string | null }
type Day = Record<string, string | number>
type Performance = {
  days: Day[]
  summary?: Record<string, any>
  quality?: Record<string, any>
  scope?: Record<string, any>
}
type CollectionJob = { account_id: string; role_name: string; kind: string; enabled: boolean; window: string; max_scrolls: number; max_records: number; last_status: string; last_count: number; last_finished_at: string | null; last_error: string }
type CollectionConfig = { enabled: boolean; window_start: string; window_end: string; max_scrolls: number; max_records: number; max_attempts: number; retry_delay_seconds: number; version: number; updated_at: string; jobs: CollectionJob[] }

const accounts = ref<Account[]>([])
const accountId = ref('')
const metric = ref('new_views')
const period = ref('7')
const customDates = ref<[string, string] | null>(null)
const data = ref<Performance | null>(null)
const loading = ref(false)
const dailyChart = ref<HTMLElement | null>(null)
const cumulativeChart = ref<HTMLElement | null>(null)
const collectionOpen = ref(false)
const collectionSaving = ref(false)
const collectionLoading = ref(false)
const collection = ref<CollectionConfig | null>(null)
const dailyPage = ref(1)
const dailyPageSize = 10
const collectionJobPage = ref(1)
const collectionJobPageSize = 10
let dailyInstance: echarts.ECharts | null = null
let cumulativeInstance: echarts.ECharts | null = null

const metricOptions = [
  ['new_post_count', '新增主帖'],
  ['published_comment_count', '已发布评论'],
  ['received_comment_count', '收到评论'],
  ['new_views', '新增查看'],
  ['new_likes', '新增点赞'],
  ['new_reposts', '新增转发'],
] as const
const metricLabel = computed(() => metricOptions.find(item => item[0] === metric.value)?.[1] || '新增查看')
const accountName = computed(() => accounts.value.find(item => item.id === accountId.value)?.display_name || '-')
const pagedDays = computed(() => data.value?.days.slice((dailyPage.value - 1) * dailyPageSize, dailyPage.value * dailyPageSize) || [])
const pagedCollectionJobs = computed(() => collection.value?.jobs.slice((collectionJobPage.value - 1) * collectionJobPageSize, collectionJobPage.value * collectionJobPageSize) || [])
const summaryCards = computed(() => {
  const summary = data.value?.summary || {}
  return [
    ['new_post_count', '发布主帖'],
    ['published_comment_count', '已发布评论'],
    ['received_comment_count', '收到评论'],
    ['current_views', '当前查看量'],
    ['comment_task_success_rate', '自动评论成功率'],
  ].map(([key, label]) => ({ key, label, value: key === 'comment_task_success_rate' && summary[key] !== null && summary[key] !== undefined ? `${summary[key]}%` : Number(summary[key] || 0).toLocaleString() }))
})

const kindLabel = (kind: string) => kind === 'main_post' ? '主帖' : '评论采集'
const statusLabel = (status: string) => ({ completed: '已完成', queued: '等待执行', importing: '采集中', failed: '失败', not_collected: '尚未采集' }[status] || status)
function range() {
  if (period.value === 'custom' && customDates.value) return { start: customDates.value[0], end: customDates.value[1] }
  const end = new Date()
  const start = new Date()
  start.setDate(end.getDate() - (period.value === 'all' ? 365 : Number(period.value)) + 1)
  return { start: start.toISOString().slice(0, 10), end: end.toISOString().slice(0, 10) }
}
function value(day: Day, key: string, cumulative = false) {
  return Number(day[`${key}${cumulative ? '_cumulative' : ''}`] || 0)
}
function draw(target: HTMLElement | null, cumulative: boolean) {
  if (!target || !data.value) return null
  const chart = echarts.init(target)
  const key = metric.value
  chart.setOption({
    grid: { left: 48, right: 32, top: 30, bottom: 38 },
    tooltip: { trigger: 'axis' },
    legend: { data: [cumulative ? `累计${metricLabel.value}` : `每日${metricLabel.value}`], left: 14 },
    xAxis: { type: 'category', boundaryGap: false, data: data.value.days.map(item => String(item.date).slice(5)) },
    yAxis: { type: 'value', minInterval: 1 },
    series: [{ name: cumulative ? `累计${metricLabel.value}` : `每日${metricLabel.value}`, type: 'line', smooth: false, data: data.value.days.map(item => value(item, key, cumulative)), itemStyle: { color: cumulative ? '#e33333' : '#2769ef' } }],
  })
  return chart
}
function render() {
  dailyInstance?.dispose()
  cumulativeInstance?.dispose()
  dailyInstance = draw(dailyChart.value, false)
  cumulativeInstance = draw(cumulativeChart.value, true)
}
async function load(showError = false) {
  if (!accountId.value || (period.value === 'custom' && !customDates.value)) return
  loading.value = true
  try {
    const dates = range()
    data.value = (await api.get('/analytics/role-performance', { params: { account_id: accountId.value, start_date: dates.start, end_date: dates.end } })).data
    await nextTick()
    render()
  } catch {
    if (showError) ElMessage.error('数据可视化加载失败')
  } finally {
    loading.value = false
  }
}
async function openCollection() {
  collectionOpen.value = true
  collectionJobPage.value = 1
  collectionLoading.value = true
  try { collection.value = (await api.get('/analytics/collection-config')).data } catch { ElMessage.error('数据采集配置加载失败') } finally { collectionLoading.value = false }
}
async function saveCollection() {
  if (!collection.value) return
  collectionSaving.value = true
  try {
    collection.value = (await api.put('/analytics/collection-config', { enabled: collection.value.enabled, window_start: collection.value.window_start, window_end: collection.value.window_end, max_scrolls: collection.value.max_scrolls, max_records: collection.value.max_records, max_attempts: collection.value.max_attempts, retry_delay_seconds: collection.value.retry_delay_seconds })).data
    ElMessage.success('采集配置已保存，调度器将在执行窗口内每天采集一次')
  } catch { ElMessage.error('采集配置保存失败') } finally { collectionSaving.value = false }
}
const autoRefresh = useAutoRefresh(() => load(), 10000)
onMounted(async () => {
  try {
    const [accountResponse, roleResponse] = await Promise.all([api.get('/accounts'), api.get('/roles')])
    const roles = roleResponse.data as Role[]
    const roleByAccount = new Map(roles.filter(role => role.account_id).map(role => [role.account_id, role.name]))
    accounts.value = (accountResponse.data as Account[]).filter(account => roleByAccount.has(account.id)).map(account => ({ ...account, display_name: roleByAccount.get(account.id) || account.display_name }))
    accountId.value = accounts.value[0]?.id || ''
    await load(true)
    autoRefresh.start()
  } catch { ElMessage.error('数据可视化初始化失败') }
})
watch([accountId, metric, period, customDates], () => { dailyPage.value = 1; void load() })
onBeforeUnmount(() => { dailyInstance?.dispose(); cumulativeInstance?.dispose() })
</script>

<template>
  <div class="analytics-console page-grid">
    <section class="analytics-titlebar">
      <div>
        <div class="analytics-heading"><span class="page-caption">运营表现与数据质量</span><el-button type="primary" plain @click="openCollection">数据采集配置</el-button></div>
        <p>角色：{{ accountName }} ｜ 时间：{{ period === 'custom' ? '自定义' : period === 'all' ? '近一年' : `近 ${period} 天` }} ｜ 指标：{{ metricLabel }}</p>
        <small>主帖按唯一帖子统计；已发布评论代表自动评论任务成功动作；收到评论代表主帖快照的新增反馈。</small>
      </div>
      <div class="analytics-filters"><div class="toolbar-field"><span class="toolbar-label">角色</span><el-select v-model="accountId" style="width:150px"><el-option v-for="item in accounts" :key="item.id" :label="item.display_name || item.username" :value="item.id" /></el-select></div><div class="toolbar-field"><span class="toolbar-label">指标</span><el-select v-model="metric" style="width:150px"><el-option v-for="item in metricOptions" :key="item[0]" :label="item[1]" :value="item[0]" /></el-select></div><div class="toolbar-field"><span class="toolbar-label">时间</span><el-select v-model="period" style="width:120px"><el-option label="近 7 天" value="7" /><el-option label="近 30 天" value="30" /><el-option label="近一年" value="all" /><el-option label="自定义" value="custom" /></el-select></div><el-date-picker v-if="period === 'custom'" v-model="customDates" type="daterange" value-format="YYYY-MM-DD" /><el-button @click="load">刷新数据</el-button></div>
    </section>

    <section class="analytics-summary-cards" v-loading="loading"><div v-for="card in summaryCards" :key="card.key" class="analytics-summary-card"><span>{{ card.label }}</span><strong>{{ card.value.toLocaleString() }}</strong></div></section>
    <section class="panel analytics-chart-panel" v-loading="loading"><div class="analytics-panel-title">每日新增{{ metricLabel }}</div><p>新增数据按唯一内容和相邻采集快照计算。</p><div ref="dailyChart" class="analytics-chart" /></section>
    <section class="panel analytics-chart-panel" v-loading="loading"><div class="analytics-panel-title">累计{{ metricLabel }}</div><p>按当前筛选范围累计，不重复相加同一帖子的快照。</p><div ref="cumulativeChart" class="analytics-chart" /></section>
    <section class="panel analytics-detail-panel" v-loading="loading">
      <div class="analytics-panel-title">每日运营明细</div>
      <el-table :data="pagedDays" class="data-table" table-layout="fixed"><el-table-column prop="date" label="日期" align="center" header-align="center" /><el-table-column prop="new_post_count" label="新增主帖" align="right" header-align="right" /><el-table-column prop="published_comment_count" label="已发布评论" align="right" header-align="right" /><el-table-column prop="received_comment_count" label="收到评论" align="right" header-align="right" /><el-table-column prop="new_views" label="新增查看" align="right" header-align="right" /><el-table-column prop="new_likes" label="新增点赞" align="right" header-align="right" /><el-table-column prop="new_reposts" label="新增转发" align="right" header-align="right" /></el-table>
      <div v-if="data?.days.length" class="table-pagination"><el-pagination v-model:current-page="dailyPage" :page-size="dailyPageSize" :total="data.days.length" layout="total, prev, pager, next" background /></div>
      <el-collapse class="analytics-quality"><el-collapse-item name="quality" title="数据质量详情"><div class="quality-grid"><span>采集覆盖率：{{ data?.quality?.coverage_rate ?? 0 }}%</span><span>实际数据日：{{ data?.quality?.observed_days ?? 0 }} / {{ data?.quality?.expected_days ?? 0 }}</span><span>重复快照：{{ data?.quality?.duplicate_snapshot_records ?? 0 }}</span><span>评论采集样本：{{ data?.summary?.collected_comment_records ?? 0 }}</span><span>缺失日期：{{ data?.quality?.missing_dates?.join('、') || '无' }}</span><span>缺少基线：{{ data?.quality?.baseline_missing ?? 0 }} 条</span></div></el-collapse-item></el-collapse>
    </section>

    <el-dialog v-model="collectionOpen" title="数据采集配置" width="760px" class="collection-dialog" destroy-on-close><div v-loading="collectionLoading" class="collection-dialog-body" v-if="collection"><p class="collection-intro">以下设置同步应用到全部角色；仅采集公开页面数据。每个角色的主帖和评论均在设定执行时段内每日采集一次。</p><el-table :data="pagedCollectionJobs" border class="collection-jobs" table-layout="fixed"><el-table-column prop="role_name" label="角色" min-width="120" align="left" header-align="left" /><el-table-column label="采集类型" width="105" align="center" header-align="center"><template #default="scope">{{ kindLabel(scope.row.kind) }}</template></el-table-column><el-table-column label="状态" width="100" align="center" header-align="center"><template #default="scope"><el-tag :type="scope.row.last_status === 'completed' ? 'success' : scope.row.last_status === 'failed' ? 'danger' : 'info'">{{ statusLabel(scope.row.last_status) }}</el-tag></template></el-table-column><el-table-column prop="window" label="时间窗口" width="130" align="center" header-align="center" /><el-table-column prop="max_scrolls" label="最大滚动" width="100" align="right" header-align="right" /><el-table-column prop="max_records" label="最大记录" width="100" align="right" header-align="right" /><el-table-column label="最近结果" min-width="145" align="right" header-align="right"><template #default="scope">{{ scope.row.last_status === 'not_collected' ? '尚未采集' : `${scope.row.last_count} 条` }}</template></el-table-column></el-table><div v-if="collection.jobs.length" class="table-pagination"><el-pagination v-model:current-page="collectionJobPage" :page-size="collectionJobPageSize" :total="collection.jobs.length" layout="total, prev, pager, next" background /></div><el-form label-position="top" class="collection-form"><div class="collection-form-grid"><el-form-item label="采集状态"><el-switch v-model="collection.enabled" active-text="启用" inactive-text="暂停" /></el-form-item><el-form-item label="开始"><el-time-picker v-model="collection.window_start" value-format="HH:mm" format="HH:mm" /></el-form-item><el-form-item label="结束"><el-time-picker v-model="collection.window_end" value-format="HH:mm" format="HH:mm" /></el-form-item><el-form-item label="最大滚动"><el-input-number v-model="collection.max_scrolls" :min="1" :max="2000" /></el-form-item><el-form-item label="最大记录"><el-input-number v-model="collection.max_records" :min="1" :max="2000" /></el-form-item><el-form-item label="最大尝试次数"><el-input-number v-model="collection.max_attempts" :min="1" :max="10" /></el-form-item><el-form-item label="初始重试间隔（秒）"><el-input-number v-model="collection.retry_delay_seconds" :min="10" :max="1800" :step="10" /></el-form-item></div></el-form></div><template #footer><el-button @click="collectionOpen = false">取消</el-button><el-button type="primary" :loading="collectionSaving" @click="saveCollection">保存配置</el-button></template></el-dialog>
  </div>
</template>
