<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ChatDotRound, DataAnalysis, Document, List, Monitor, TrendCharts } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

const overview = ref({ active_accounts: 0, total_accounts: 0, managed_roles_total: 0, operational_roles: 0, users_total: 0, pending_tasks: 0, task_templates_total: 0, paused_task_templates: 0, tasks_success: 0, tasks_failed: 0, browser_profiles_total: 0, browser_profiles_active: 0, analysis_runs: 0, analysis_runs_completed: 0, analysis_runs_failed: 0, analysis_items: 0, services: {} as Record<string, string>, risk_controls: {} as Record<string, boolean> })
const loading = ref(true)
const metrics = computed(() => { const total = overview.value.tasks_success + overview.value.tasks_failed; const collectionRuns = overview.value.analysis_runs; const collectionNote = collectionRuns ? `${overview.value.analysis_runs_completed} 成功 · ${overview.value.analysis_runs_failed} 失败 · 共 ${collectionRuns} 次` : '暂未执行数据采集'; return [{ label: '可执行角色', value: `${overview.value.operational_roles}/${overview.value.managed_roles_total}`, note: '角色、账号和浏览器环境均正常' }, { label: '系统用户', value: String(overview.value.users_total), note: '共享运营空间用户' }, { label: '任务数量', value: String(overview.value.task_templates_total), note: `${overview.value.pending_tasks} 个启用，${overview.value.paused_task_templates} 个暂停` }, { label: '执行成功率', value: total ? `${Math.round(overview.value.tasks_success / total * 100)}%` : '--', note: total ? `${total} 个终态任务` : '尚无正式任务数据' }, { label: 'BitBrowser 环境', value: `${overview.value.browser_profiles_active}/${overview.value.browser_profiles_total}`, note: '已发现 / 总 Profile' }, { label: '采集数据条数', value: String(overview.value.analysis_items), note: collectionNote }, { label: '执行模式', value: 'Live', note: '紧急停止可随时中断写入' }] })
const features = [{ title: 'Live 任务编排', detail: '统一管理发帖、回复和浏览互动任务，支持启动、暂停、删除与运行日志。', path: '/tasks', action: '进入任务中心', icon: List }, { title: 'BitBrowser 环境', detail: '读取本机 Profile 状态并与角色账号关联，为自动化执行提供浏览器环境。', path: '/browser-profiles', action: '查看浏览器环境', icon: Monitor }, { title: '内容与素材', detail: '读取角色素材清单，按需同步媒体文件，并生成可用于发帖的内容。', path: '/contents', action: '管理内容素材', icon: Document }, { title: '数据采集分析', detail: '每日采集角色公开数据，沉淀到数据库并通过折线图查看趋势。', path: '/analysis', action: '查看数据分析', icon: DataAnalysis }, { title: '竞品分析', detail: '配置竞品账号与采集环境，支持手动或每日采集，并查看互动趋势与高表现帖子。', path: '/competitors', action: '进入竞品分析', icon: TrendCharts }, { title: '智能体工作平台', detail: '通过多智能体对话查询任务状态、运营数据、内容素材并获取运营建议。', path: '/agent', action: '进入智能体工作台', icon: ChatDotRound }]
async function loadOverview(showError = true) {
  try {
    const response = (await api.get('/analytics/overview')).data
    overview.value = { ...overview.value, ...response, users_total: Number(response.users_total ?? 0) }
  } catch {
    if (showError) ElMessage.error('运营总览加载失败')
  } finally { loading.value = false }
}
const autoRefresh = useAutoRefresh(() => loadOverview(false), 10000)
onMounted(async () => { await loadOverview(); autoRefresh.start() })
</script>

<template>
  <div class="page-grid dashboard-page">
    <AppPageHeader title="运营总览" description="统一查看账号、任务、浏览器环境和运营数据。">
      <template #actions><el-button type="primary" @click="$router.push('/tasks')">打开任务中心</el-button></template>
    </AppPageHeader>
    <div v-loading="loading" class="metric-grid overview-metrics"><article v-for="metric in metrics" :key="metric.label" class="metric-card"><span>{{ metric.label }}</span><strong>{{ metric.value }}</strong><small>{{ metric.note }}</small></article></div>
    <div class="overview-grid"><section class="panel"><div class="panel-title"><span>服务状态</span><el-button text size="small" @click="$router.push('/settings')">系统设置</el-button></div><div v-for="(value, key) in overview.services" :key="key" class="overview-status-row"><span>{{ key }}</span><el-tag size="small" :type="['正常', '队列正常'].includes(value) ? 'success' : 'warning'">{{ value }}</el-tag></div></section><section class="panel"><div class="panel-title"><span>执行边界</span><el-tag size="small" type="success">Live</el-tag></div><div class="overview-status-row"><span>Live 写入</span><el-tag size="small" type="success">已启用</el-tag></div><div class="overview-status-row"><span>紧急停止</span><el-tag size="small" :type="overview.risk_controls.emergency_stop ? 'danger' : 'success'">{{ overview.risk_controls.emergency_stop ? '已启用' : '未启用' }}</el-tag></div><div class="overview-status-row"><span>任务调度</span><el-tag size="small" type="info">API 启动时运行</el-tag></div></section></div>
    <section class="overview-features"><div class="section-subtitle"><strong>系统功能</strong><span>围绕账号、任务、内容和数据建立统一运营闭环</span></div><div class="feature-grid"><article v-for="feature in features" :key="feature.title" class="feature-card"><div class="feature-card-head"><strong>{{ feature.title }}</strong><el-icon><component :is="feature.icon" /></el-icon></div><p>{{ feature.detail }}</p><el-button text type="primary" @click="$router.push(feature.path)">{{ feature.action }}</el-button></article></div></section>
  </div>
</template>
