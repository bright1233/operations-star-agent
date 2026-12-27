<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Monitor, User, List, ChatDotRound, SwitchButton, Document, DataAnalysis, Setting, TrendCharts, MagicStick, Fold, Expand } from '@element-plus/icons-vue'
import { api } from './api'

const route = useRoute()
const router = useRouter()
const isLogin = computed(() => route.path === '/login')
const currentUser = ref<{ email: string; display_name: string; status: string; user_type: 'admin' | 'user' } | null>(null)
const sidebarCollapsed = ref(false)
const compactViewport = ref(false)
const effectiveSidebarCollapsed = computed(() => sidebarCollapsed.value || compactViewport.value)
const userName = computed(() => currentUser.value?.display_name || currentUser.value?.email?.split('@')[0] || '')
const userInitial = computed(() => userName.value.slice(0, 1).toUpperCase())
type RuntimeStatus = { database?: boolean; redis?: boolean; worker?: boolean }
const runtimeStatus = ref<RuntimeStatus | null>(null)
const emergencyStop = ref(false)
const statusLoading = ref(false)
const statusText = computed(() => {
  if (statusLoading.value && !runtimeStatus.value) return '系统状态检查中'
  if (!runtimeStatus.value || !runtimeStatus.value.database || !runtimeStatus.value.redis || !runtimeStatus.value.worker) return '运行服务异常'
  return emergencyStop.value ? '紧急停止已启用' : 'Live 写入已启用'
})
const statusTone = computed(() => {
  if (statusLoading.value && !runtimeStatus.value) return 'checking'
  if (!runtimeStatus.value || !runtimeStatus.value.database || !runtimeStatus.value.redis || !runtimeStatus.value.worker) return 'danger'
  return emergencyStop.value ? 'warning' : 'success'
})

async function loadCurrentUser() {
  if (isLogin.value || !localStorage.getItem('x_agent_ops_token')) return
  try { currentUser.value = (await api.get('/auth/me')).data }
  catch { currentUser.value = null }
}

async function loadSystemStatus() {
  if (isLogin.value || !localStorage.getItem('x_agent_ops_token')) return
  statusLoading.value = true
  try {
    const [readyResponse, stopResponse] = await Promise.all([api.get('/ready'), api.get('/system/emergency-stop')])
    runtimeStatus.value = readyResponse.data
    emergencyStop.value = Boolean(stopResponse.data.enabled)
  } catch {
    runtimeStatus.value = null
  } finally {
    statusLoading.value = false
  }
}

function logout() {
  localStorage.removeItem('x_agent_ops_token')
  localStorage.removeItem('x_agent_ops_refresh_token')
  currentUser.value = null
  router.push('/login')
}

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
}

function syncViewport() {
  compactViewport.value = window.matchMedia('(max-width: 900px)').matches
}

let statusTimer: number | undefined
onMounted(() => {
  void loadCurrentUser()
  void loadSystemStatus()
  syncViewport()
  window.addEventListener('resize', syncViewport)
  statusTimer = window.setInterval(() => { void loadSystemStatus() }, 15000)
})

watch(isLogin, (login) => {
  if (!login) {
    void loadCurrentUser()
    void loadSystemStatus()
  }
})

onUnmounted(() => {
  window.removeEventListener('resize', syncViewport)
  if (statusTimer) window.clearInterval(statusTimer)
})
</script>

<template>
  <div v-if="isLogin" class="login-shell"><router-view /></div>
  <el-container v-else class="app-shell">
    <el-aside :width="effectiveSidebarCollapsed ? '72px' : '216px'" class="sidebar" :class="{ 'sidebar-collapsed': effectiveSidebarCollapsed }">
      <div class="brand"><span class="brand-mark"><el-icon><MagicStick /></el-icon></span><div><strong>运营星</strong><small>智能体运营系统</small></div></div>
      <el-menu :default-active="route.path" :collapse="effectiveSidebarCollapsed" router class="nav-menu">
        <el-menu-item index="/dashboard"><el-icon><Monitor /></el-icon><span class="nav-label">运营总览</span></el-menu-item>
        <el-menu-item index="/accounts"><el-icon><User /></el-icon><span class="nav-label">账号管理</span></el-menu-item>
        <el-menu-item index="/browser-profiles"><el-icon><Setting /></el-icon><span class="nav-label">浏览器环境</span></el-menu-item>
        <el-menu-item index="/settings"><el-icon><Setting /></el-icon><span class="nav-label">系统设置</span></el-menu-item>
        <el-menu-item index="/tasks"><el-icon><List /></el-icon><span class="nav-label">任务中心</span></el-menu-item>
        <el-menu-item index="/contents"><el-icon><Document /></el-icon><span class="nav-label">内容与素材</span></el-menu-item>
        <el-menu-item index="/analysis"><el-icon><DataAnalysis /></el-icon><span class="nav-label">数据可视化</span></el-menu-item>
        <el-menu-item index="/competitors"><el-icon><TrendCharts /></el-icon><span class="nav-label">竞品分析</span></el-menu-item>
        <el-menu-item index="/users"><el-icon><User /></el-icon><span class="nav-label">用户管理</span></el-menu-item>
        <el-menu-item index="/agent"><el-icon><ChatDotRound /></el-icon><span class="nav-label">智能体工作台</span></el-menu-item>
      </el-menu>
      <div class="sidebar-foot" :title="statusText"><span class="status-dot" :class="`status-dot-${statusTone}`"></span><span class="sidebar-foot-copy">{{ statusText }}</span></div>
      <el-tooltip :content="effectiveSidebarCollapsed ? '展开导航' : '收起导航'" placement="right">
        <el-button text class="sidebar-toggle" :aria-label="effectiveSidebarCollapsed ? '展开导航' : '收起导航'" @click="toggleSidebar"><el-icon><Expand v-if="effectiveSidebarCollapsed" /><Fold v-else /></el-icon></el-button>
      </el-tooltip>
    </el-aside>
    <el-container>
      <el-header class="topbar"><div class="topbar-context"><span class="eyebrow">YUNYINGXING · X OPERATIONS</span><strong class="topbar-title">统一运营控制台</strong></div><div class="topbar-actions"><div v-if="currentUser" class="current-user" title="当前登录账号"><span class="current-user-avatar">{{ userInitial }}</span><span class="current-user-copy"><strong>{{ userName }}</strong><small>{{ currentUser.email }}</small></span></div><el-button text @click="logout"><el-icon><SwitchButton /></el-icon>退出</el-button></div></el-header>
      <el-main class="main-content"><router-view /></el-main>
    </el-container>
  </el-container>
</template>
