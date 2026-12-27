<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Account = { id: string; username: string; display_name?: string }
type ManagedRole = { id: string; name: string; account_id: string | null }
type Health = { provider: string; model: string | null; configured: boolean; reachable: boolean | null; status: string; detail: string }
type ModelConfiguration = { provider: string; base_url: string; model: string; temperature: number; max_tokens: number; timeout_seconds: number; api_key_configured: boolean; available_models: string[]; api_key?: string; clear_api_key?: boolean }
type Check = { name: string; ok: boolean; detail: string }
type Preflight = { live_ready: boolean; global_dry_run: boolean; global_write_enabled: boolean; emergency_stop: boolean; checks: Check[] }
type RuntimeReady = { database: boolean; redis: boolean; worker: boolean; worker_details?: { managed?: boolean; restart_count?: number; last_heartbeat_at?: string | null; last_error?: string } }

const accounts = ref<Array<Account & { label: string }>>([])
const selectedAccount = ref('')
const llm = ref<Health | null>(null)
const modelConfig = ref<ModelConfiguration>({ provider: 'qwen', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen3.6-flash', temperature: 0.2, max_tokens: 2048, timeout_seconds: 60, api_key_configured: false, available_models: ['qwen3.6-flash', 'qwen-plus', 'qwen-max', 'qwen-turbo'], api_key: '', clear_api_key: false })
const preflight = ref<Preflight | null>(null)
const emergencyStop = ref(false)
const loading = ref(false)
const modelTesting = ref(false)
const modelSaving = ref(false)
const preflightLoading = ref(false)
const currentUser = ref<{ user_type: 'admin' | 'user' } | null>(null)
const runtime = ref<RuntimeReady | null>(null)

const checkLabels: Record<string, string> = {
  x_auto_post_root: '自动发帖程序目录',
  x_auto_post_cli: '自动发帖命令入口',
  x_auto_post_settings: '自动发帖配置',
  engagement_root: '互动程序目录',
  engagement_runner: '互动执行器',
  engagement_settings: '互动配置文件',
  web_account_status: 'Web 账号状态',
  role_profile_mapping: '旧角色映射（参考）',
  external_execution: '外部执行权限',
  emergency_stop: '紧急停止状态',
  controlled_browser_profile: '受控浏览器环境',
}

const detailLabels: Record<string, string> = {
  'Configured x-auto-post root': '自动发帖程序目录已配置',
  'Existing x-auto-post CLI': '自动发帖命令入口可用',
  'Existing x-auto-post settings': '自动发帖配置文件可用',
  'Legacy roles source available (informational)': '旧角色来源可读取（仅供参考）',
  'Legacy roles source unavailable (informational)': '旧角色来源不可读取（仅供参考）',
  'Legacy accounts source available (informational)': '旧账号来源可读取（仅供参考）',
  'Legacy accounts source unavailable (informational)': '旧账号来源不可读取（仅供参考）',
  'Legacy role profile mapping found (informational)': '旧角色 Profile 映射存在（仅供参考）',
  'Legacy role profile mapping unavailable (informational)': '旧角色 Profile 映射不存在（仅供参考）',
  'Existing x-auto-engagement root': '互动程序目录可用',
  'Existing engagement Runner': '互动执行器可用',
  'Engagement settings JSON': '互动配置文件可用',
  'Engagement settings unavailable': '互动配置文件无法读取',
  'No account selected': '尚未选择账号',
  'Account is not present in existing accounts.json': '账号未登记在原系统配置中',
  'Web account is enabled': 'Web 账号已启用',
  'Web account is paused or disabled': 'Web 账号已暂停或停用',
  'Role profile mapping found': '已找到角色与浏览器环境映射',
  'No role mapped to account profile': '未找到角色与浏览器环境映射',
  'External tool execution is enabled': '外部 Live 执行已启用',
  'ALLOW_EXISTING_TOOL_EXECUTION is false': '外部 Live 执行尚未启用',
  'Emergency stop is disabled': '紧急停止未启用',
  'Bound browser profile is active': '已绑定且浏览器环境处于可用状态',
  'No active browser profile is bound to the account': '当前账号没有绑定可用的浏览器环境',
}

const sortedChecks = computed(() => [...(preflight.value?.checks || [])].sort((left, right) => Number(left.ok) - Number(right.ok)))
const passedCount = computed(() => preflight.value?.checks.filter(check => check.ok).length || 0)
const failedCount = computed(() => preflight.value?.checks.filter(check => !check.ok).length || 0)
const modelState = computed(() => {
  if (!llm.value?.configured) return { label: '未配置', type: 'danger' as const }
  if (llm.value.reachable === false) return { label: '连接异常', type: 'danger' as const }
  if (llm.value.reachable === true) return { label: '连接正常', type: 'success' as const }
  return { label: '已配置', type: 'success' as const }
})
const executionMode = computed(() => preflight.value?.global_dry_run ? 'Dry Run' : 'Live')
const canConfigureModel = computed(() => currentUser.value?.user_type === 'admin')

function checkLabel(name: string) { return checkLabels[name] || name }
function detailLabel(detail: string) {
  if (detail.startsWith('Emergency stop is enabled')) return '紧急停止当前已启用'
  return detailLabels[detail] || detail
}
function runtimeLabel(value: boolean | undefined) { return value === undefined ? '检查中' : value ? '正常' : '异常' }

async function runPreflight(showError = true) {
  preflightLoading.value = true
  try {
    preflight.value = (await api.get('/system/tool-preflight', { params: selectedAccount.value ? { account_id: selectedAccount.value } : undefined })).data
  } catch (error: any) {
    if (showError) ElMessage.error(error.response?.data?.detail || 'Live 执行预检失败')
  } finally { preflightLoading.value = false }
}

async function loadModel(probe: boolean) {
  const shouldProbe = probe && canConfigureModel.value
  if (shouldProbe) modelTesting.value = true
  try {
    const healthRequest = api.get('/system/model-health', { params: { probe: shouldProbe } })
    const configRequest = canConfigureModel.value ? api.get('/system/model-config') : Promise.resolve(null)
    const [healthResponse, configResponse] = await Promise.all([healthRequest, configRequest])
    llm.value = healthResponse.data.llm
    if (configResponse) modelConfig.value = { ...configResponse.data, api_key: '', clear_api_key: false }
  }
  catch { ElMessage.error('Qwen 模型状态加载失败') }
  finally { modelTesting.value = false }
}

async function saveModel() {
  modelSaving.value = true
  try {
    const payload = { ...modelConfig.value, api_key: modelConfig.value.api_key?.trim() || undefined }
    const response = await api.put('/system/model-config', payload)
    modelConfig.value = { ...response.data, api_key: '', clear_api_key: false }
    ElMessage.success('模型配置已保存并立即生效')
    await loadModel(true)
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '模型配置保存失败')
  } finally { modelSaving.value = false }
}

async function load(probe = false) {
  loading.value = true
  try {
    try { runtime.value = (await api.get('/ready')).data } catch { runtime.value = null }
    const [accountResponse, roleResponse, stopResponse, currentUserResponse] = await Promise.all([api.get('/accounts'), api.get('/roles'), api.get('/system/emergency-stop'), api.get('/auth/me')])
    currentUser.value = currentUserResponse.data
    const rawAccounts = accountResponse.data as Account[]
    const roles = roleResponse.data as ManagedRole[]
    const roleByAccount = new Map(roles.filter(role => role.account_id).map(role => [role.account_id as string, role.name]))
    const boundAccounts = rawAccounts.filter(account => roleByAccount.has(account.id))
    const source = boundAccounts.length ? boundAccounts : rawAccounts
    accounts.value = source.map(account => ({ ...account, label: roleByAccount.get(account.id) || account.display_name || `@${account.username}` }))
    emergencyStop.value = stopResponse.data.enabled
    if (!accounts.value.some(account => account.id === selectedAccount.value)) selectedAccount.value = accounts.value[0]?.id || ''
    await Promise.all([loadModel(probe), runPreflight()])
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '系统状态加载失败')
  } finally { loading.value = false }
}

async function toggleEmergencyStop(value: boolean) {
  const confirmed = await ElMessageBox.confirm(
    value ? '启用后，新的发帖、回复和互动写入将被拒绝。' : '关闭后，新的 Live 任务可由调度器继续执行。',
    value ? '确认启用紧急停止' : '确认恢复 Live 执行',
    { type: 'warning', confirmButtonText: value ? '启用停止' : '恢复执行', cancelButtonText: '取消' },
  ).then(() => true).catch(() => false)
  if (!confirmed) { emergencyStop.value = !value; return }
  try {
    emergencyStop.value = (await api.put('/system/emergency-stop', { enabled: value })).data.enabled
    ElMessage.success(value ? '紧急停止已启用' : 'Live 执行已恢复')
    await runPreflight()
  } catch (error: any) {
    emergencyStop.value = !value
    ElMessage.error(error.response?.data?.detail || '紧急停止更新失败')
  }
}

async function refreshRuntimeState() {
  try { runtime.value = (await api.get('/ready')).data } catch { runtime.value = null }
  await runPreflight(false)
}
const autoRefresh = useAutoRefresh(refreshRuntimeState, 10000)
onMounted(() => { void load(false); autoRefresh.start() })
</script>

<template>
  <div class="page-grid settings-page">
    <AppPageHeader title="系统设置与风控" description="检查 Qwen、Live 执行环境和风险控制状态。">
      <template #actions><el-button :loading="loading" @click="load(true)">刷新并检测</el-button></template>
    </AppPageHeader>

    <section class="metric-grid settings-metrics settings-summary">
      <article class="metric-card"><span>执行模式</span><strong>{{ executionMode }}</strong><small>{{ preflight?.global_write_enabled ? '允许 Live 写入' : '写入功能未启用' }}</small></article>
      <article class="metric-card"><span>Qwen 模型</span><strong>{{ modelState.label }}</strong><small>{{ llm?.model || '未选择模型' }}</small></article>
      <article class="metric-card"><span>当前账号预检</span><strong>{{ preflight?.live_ready ? '通过' : '待处理' }}</strong><small>{{ passedCount }} 项通过，{{ failedCount }} 项异常</small></article>
      <article class="metric-card"><span>写入控制</span><strong>{{ emergencyStop ? '已停止' : '正常' }}</strong><small>{{ emergencyStop ? '新的写入任务将被拒绝' : '调度器可执行到期任务' }}</small></article>
    </section>

    <section class="panel runtime-health-panel">
      <div class="settings-block-head"><div><strong>后台运行状态</strong><small>API 启动后自动维护调度器和 Celery Worker</small></div><el-button size="small" @click="load(false)">重新检查</el-button></div>
      <div class="runtime-health-grid">
        <div class="overview-status-row"><span>API 数据库</span><el-tag size="small" :type="runtime?.database ? 'success' : 'danger'">{{ runtimeLabel(runtime?.database) }}</el-tag></div>
        <div class="overview-status-row"><span>Redis 队列</span><el-tag size="small" :type="runtime?.redis ? 'success' : 'danger'">{{ runtimeLabel(runtime?.redis) }}</el-tag></div>
        <div class="overview-status-row"><span>Celery Worker</span><el-tag size="small" :type="runtime?.worker ? 'success' : 'danger'">{{ runtimeLabel(runtime?.worker) }}</el-tag></div>
        <div class="overview-status-row"><span>Worker 自动重启</span><strong>{{ runtime?.worker_details?.restart_count ?? 0 }} 次</strong></div>
      </div>
      <p v-if="runtime?.worker_details?.last_error" class="runtime-health-error">{{ runtime.worker_details.last_error }}</p>
    </section>

    <div class="settings-layout">
      <section class="panel settings-control-panel">
        <div class="settings-block-head"><div><strong>Qwen 模型服务</strong><small>智能体与文案生成使用的模型连接</small></div><el-tag :type="modelState.type">{{ modelState.label }}</el-tag></div>
        <el-form v-if="canConfigureModel" label-position="top" class="model-config-form">
          <div class="model-config-grid">
            <el-form-item label="服务商"><el-select v-model="modelConfig.provider" class="full-width"><el-option label="Qwen" value="qwen"/><el-option label="OpenAI 兼容服务" value="openai_compatible"/><el-option label="本地 OpenAI 兼容服务" value="local_openai"/></el-select></el-form-item>
            <el-form-item label="模型"><el-select v-model="modelConfig.model" filterable allow-create default-first-option class="full-width"><el-option v-for="item in modelConfig.available_models" :key="item" :label="item" :value="item"/></el-select></el-form-item>
            <el-form-item label="Base URL" class="model-field-wide"><el-input v-model="modelConfig.base_url" placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1"/></el-form-item>
            <el-form-item label="API Key" class="model-field-wide"><el-input v-model="modelConfig.api_key" type="password" show-password :placeholder="modelConfig.api_key_configured ? '已配置，留空表示保持不变' : '请输入模型 API Key'"/></el-form-item>
            <el-form-item label="温度"><el-input-number v-model="modelConfig.temperature" :min="0" :max="2" :step="0.1" :precision="1"/></el-form-item>
            <el-form-item label="最大输出 Token"><el-input-number v-model="modelConfig.max_tokens" :min="64" :max="32768" :step="128"/></el-form-item>
            <el-form-item label="请求超时（秒）"><el-input-number v-model="modelConfig.timeout_seconds" :min="5" :max="300"/></el-form-item>
            <el-form-item v-if="modelConfig.api_key_configured" label="密钥操作"><el-checkbox v-model="modelConfig.clear_api_key">清除已保存密钥</el-checkbox></el-form-item>
          </div>
        </el-form>
        <div class="model-config-status"><span>{{ canConfigureModel ? (llm?.detail || '保存后可测试模型连接，API Key 不会在页面回显。') : '模型由管理员统一配置，当前账号仅可查看连接状态。' }}</span><div v-if="canConfigureModel"><el-button size="small" :loading="modelTesting" @click="loadModel(true)">测试连接</el-button><el-button size="small" type="primary" :loading="modelSaving" @click="saveModel">保存配置</el-button></div></div>

        <div class="settings-divider"></div>
        <div class="settings-block-head"><div><strong>紧急停止</strong><small>统一阻止新的 Live 写入任务</small></div><el-tag :type="emergencyStop ? 'danger' : 'success'">{{ emergencyStop ? '已启用' : '未启用' }}</el-tag></div>
        <div class="emergency-control" :class="{ active: emergencyStop }">
          <div><strong>{{ emergencyStop ? '写入已停止' : 'Live 写入正常' }}</strong><p>{{ emergencyStop ? 'Worker 会拒绝新的发帖、回复和互动操作。' : '到期任务可继续由后台调度器执行。' }}</p></div>
          <el-switch v-model="emergencyStop" active-text="停止写入" inactive-text="允许写入" @change="toggleEmergencyStop"/>
        </div>
      </section>

      <section class="panel settings-preflight-panel">
        <div class="settings-block-head"><div><strong>Live 执行预检</strong><small>检查当前角色的配置、Profile 和执行环境</small></div><el-tag :type="preflight?.live_ready ? 'success' : 'warning'">{{ preflight?.live_ready ? '可执行' : '需处理' }}</el-tag></div>
        <div class="preflight-toolbar">
          <el-select v-model="selectedAccount" clearable filterable placeholder="选择角色或账号" @change="runPreflight"><el-option v-for="account in accounts" :key="account.id" :label="account.label" :value="account.id"><span>{{ account.label }}</span><small>@{{ account.username }}</small></el-option></el-select>
          <el-button :loading="preflightLoading" @click="runPreflight">重新检查</el-button>
        </div>
        <div class="preflight-summary" :class="{ ready: preflight?.live_ready }"><strong>{{ preflight?.live_ready ? '当前角色可以执行 Live 任务' : `${failedCount} 项检查需要处理` }}</strong><span>{{ passedCount }}/{{ preflight?.checks.length || 0 }} 项通过</span></div>
        <div v-loading="preflightLoading" class="preflight-check-grid">
          <div v-for="check in sortedChecks" :key="check.name" class="preflight-check" :class="{ failed: !check.ok }">
            <div><strong>{{ checkLabel(check.name) }}</strong><small>{{ detailLabel(check.detail) }}</small></div>
            <el-tag size="small" :type="check.ok ? 'success' : 'danger'">{{ check.ok ? '正常' : '异常' }}</el-tag>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
