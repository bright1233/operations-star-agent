<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Candidate = { role_id: string; name: string }
type ManagedRole = { id: string; role_id: string; name: string; profile_id: string; account_id: string | null; x_account: string; sync_status: string; synced_at: string | null }
type Account = { id: string; username: string; status: string }

const roles = ref<ManagedRole[]>([])
const accounts = ref<Account[]>([])
const query = ref('')
const candidates = ref<Candidate[]>([])
const loading = ref(false)
const addOpen = ref(false)
const rolePage = ref(1)
const rolePageSize = 10
const pagedRoles = computed(() => roles.value.slice((rolePage.value - 1) * rolePageSize, rolePage.value * rolePageSize))

function syncStatusLabel(status: string) {
  return status === 'ready' ? '已同步' : status === 'catalog_ready' ? '已读取清单' : status
}

async function load() {
  loading.value = true
  try {
    const [roleResponse, accountResponse] = await Promise.all([api.get('/roles'), api.get('/accounts')])
    roles.value = roleResponse.data
    accounts.value = accountResponse.data
    rolePage.value = Math.min(rolePage.value, Math.max(1, Math.ceil(roles.value.length / rolePageSize)))
  } finally {
    loading.value = false
  }
}

function accountFor(role: ManagedRole) { return accounts.value.find(account => account.id === role.account_id) }
function accountStatusLabel(status: string) { return status === 'active' ? 'Web 已启用' : status === 'paused' ? 'Web 已暂停' : 'Web 已停用' }
async function updateAccountStatus(account: Account, enabled: boolean) {
  const previous = account.status
  account.status = enabled ? 'active' : 'paused'
  try {
    await api.patch(`/accounts/${account.id}/status`, { status: account.status })
    ElMessage.success(enabled ? 'Web 账号已启用' : 'Web 账号已暂停')
  } catch (error: any) {
    account.status = previous
    ElMessage.error(error.response?.data?.detail || 'Web 账号状态更新失败')
  }
}

function openAdd() {
  query.value = ''
  candidates.value = []
  addOpen.value = true
}

async function addFromInput() {
  if (!query.value.trim()) {
    ElMessage.warning('请输入角色名或 roleId')
    return
  }
  try {
    const result = (await api.post('/roles/lookup', { query: query.value.trim() })).data
    candidates.value = result.candidates
    if (candidates.value.length === 1) await add(candidates.value[0].role_id)
    else if (!candidates.value.length) ElMessage.warning('未找到精确匹配的角色')
    else ElMessage.info('存在同名角色，请选择要新增的角色')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '新增角色失败')
  }
}

async function add(roleId: string) {
  try {
    await api.post('/roles', { role_id: roleId })
    ElMessage.success('角色已新增，素材清单可在内容与素材页面读取')
    candidates.value = []
    query.value = ''
    addOpen.value = false
    await load()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '新增角色失败')
  }
}

const autoRefresh = useAutoRefresh(() => load(), 10000)
onMounted(async () => { await load(); autoRefresh.start() })
</script>

<template>
  <div class="page-grid accounts-page">
    <AppPageHeader title="账号管理" description="新增角色并查看角色、X 账号和浏览器环境绑定状态。">
      <template #actions><el-button type="primary" @click="openAdd">新增角色</el-button></template>
    </AppPageHeader>
    <section class="panel accounts-table-panel">
      <div class="panel-title"><span>已添加角色</span><small class="muted">共 {{ roles.length }} 个角色</small></div>
      <el-table :data="pagedRoles" v-loading="loading" class="data-table" table-layout="fixed">
        <el-table-column prop="name" label="角色名称" min-width="180" align="left" header-align="left" />
        <el-table-column prop="role_id" label="roleId" min-width="180" align="left" header-align="left" />
        <el-table-column prop="x_account" label="X 账号" min-width="160" align="left" header-align="left" />
        <el-table-column label="Web 执行状态" width="150" align="center" header-align="center" class-name="table-status-cell">
          <template #default="scope"><div v-if="accountFor(scope.row)" class="account-execution-state"><el-switch :model-value="accountFor(scope.row)!.status === 'active'" @update:model-value="updateAccountStatus(accountFor(scope.row)!, $event)" /><small>{{ accountStatusLabel(accountFor(scope.row)!.status) }}</small></div><div v-else class="table-status-group"><el-tag type="warning">未绑定 Web 账号</el-tag></div></template>
        </el-table-column>
        <el-table-column prop="profile_id" label="Profile ID" min-width="220" align="left" header-align="left" />
        <el-table-column prop="sync_status" label="素材状态" width="130" align="center" header-align="center">
          <template #default="scope"><el-tag :type="scope.row.sync_status === 'ready' ? 'success' : 'warning'">{{ syncStatusLabel(scope.row.sync_status) }}</el-tag></template>
        </el-table-column>
      </el-table>
      <div v-if="roles.length" class="table-pagination"><el-pagination v-model:current-page="rolePage" :page-size="rolePageSize" :total="roles.length" layout="total, prev, pager, next" background /></div>
      <div v-if="!roles.length && !loading" class="table-empty">暂无角色，请点击右上角“新增角色”。</div>
    </section>
    <el-drawer v-model="addOpen" title="新增角色" size="480px" class="role-create-drawer">
      <div class="drawer-form-copy">输入角色名称或 roleId，系统会从角色平台获取精确匹配并自动绑定 Profile ID。</div>
      <div class="analysis-inline-fields role-create-fields">
        <el-input v-model="query" placeholder="角色名称或 roleId" clearable @keyup.enter="addFromInput" />
        <el-button type="primary" :loading="loading" @click="addFromInput">查询</el-button>
      </div>
      <el-table v-if="candidates.length > 1" :data="candidates" class="data-table role-candidate-table" table-layout="fixed">
        <el-table-column prop="name" label="角色名称" align="left" header-align="left" />
        <el-table-column prop="role_id" label="roleId" align="left" header-align="left" />
        <el-table-column label="操作" width="92" align="center" header-align="center"><template #default="scope"><div class="table-action-group"><el-button type="primary" size="small" @click="add(scope.row.role_id)">新增</el-button></div></template></el-table-column>
      </el-table>
      <el-empty v-else-if="query && !loading && !candidates.length" description="暂无匹配角色" />
    </el-drawer>
  </div>
</template>

<style scoped>
.account-execution-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
}

.account-execution-state small {
  color: var(--muted, #6b7280);
  white-space: nowrap;
}
</style>
