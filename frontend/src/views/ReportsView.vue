<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from 'vue'
import * as echarts from 'echarts'
import { ElMessage } from 'element-plus'
import { api } from '../api'

const accountId = ref('')
const endDate = ref(new Date().toISOString().slice(0, 10))
const startDate = ref(new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10))
const chartRef = ref<HTMLDivElement>()
const report = ref<any | null>(null)
let chart: echarts.ECharts | null = null

async function load() {
  if (!accountId.value.trim()) { ElMessage.warning('请输入账号 ID'); return }
  try {
    report.value = (await api.get('/analytics/reports/overview', { params: { account_id: accountId.value.trim(), start_date: startDate.value, end_date: endDate.value } })).data
    await nextTick()
    if (!chartRef.value) return
    chart?.dispose()
    chart = echarts.init(chartRef.value)
    chart.setOption({ tooltip: { trigger: 'axis' }, legend: { data: ['曝光', '点赞', '评论', '转发'] }, grid: { left: 40, right: 24, top: 42, bottom: 30 }, xAxis: { type: 'category', data: report.value.labels }, yAxis: { type: 'value' }, series: [{ name: '曝光', type: 'line', data: report.value.series.impressions, smooth: true }, { name: '点赞', type: 'line', data: report.value.series.likes, smooth: true }, { name: '评论', type: 'line', data: report.value.series.replies, smooth: true }, { name: '转发', type: 'line', data: report.value.series.reposts, smooth: true }] })
  } catch { ElMessage.error('报表加载失败，请确认账号和日期范围') }
}
function resize() { chart?.resize() }
window.addEventListener('resize', resize)
onBeforeUnmount(() => { window.removeEventListener('resize', resize); chart?.dispose() })
</script>

<template>
  <div class="page-grid"><div class="page-toolbar"><span>展示采集 Worker 写入的每日账号指标</span></div><section class="panel report-filters"><div class="toolbar-field"><span class="toolbar-label">账号</span><el-input v-model="accountId" placeholder="账号 ID" /></div><div class="toolbar-field"><span class="toolbar-label">开始日期</span><el-date-picker v-model="startDate" type="date" value-format="YYYY-MM-DD" /></div><div class="toolbar-field"><span class="toolbar-label">结束日期</span><el-date-picker v-model="endDate" type="date" value-format="YYYY-MM-DD" /></div><el-button type="primary" @click="load">查询</el-button></section><section class="panel report-panel"><div v-if="!report" class="plan-empty">输入账号 ID 后查询每日指标。</div><template v-else><div ref="chartRef" class="chart-box"></div><div class="metric-grid report-metrics"><article v-for="(value, key) in report.totals" :key="key" class="metric-card"><span>{{ key }}</span><strong>{{ value }}</strong></article></div></template></section></div>
</template>
