<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { useAutoRefresh } from '../composables/useAutoRefresh'
import AppPageHeader from '../components/AppPageHeader.vue'

type User = { id: string; email: string; display_name: string; status: string; roles: string[]; user_type: 'admin' | 'user'; created_at: string }

const users = ref<User[]>([])
const loading = ref(false)
const currentEmail = ref('')
const createOpen = ref(false)
const creating = ref(false)
const createForm = reactive({ email: '', display_name: '', password: '', user_type: 'user' as 'admin' | 'user' })
const userPage = ref(1)
const userPageSize = 10
const pagedUsers = computed(() => users.value.slice((userPage.value - 1) * userPageSize, userPage.value * userPageSize))
const canManage = computed(() => users.value.find((item) => item.email === currentEmail.value)?.user_type === 'admin')

async function load() {
  loading.value = true
  try {
    const [usersResponse, currentResponse] = await Promise.all([api.get('/users'), api.get('/auth/me')])
    users.value = usersResponse.data
    userPage.value = Math.min(userPage.value, Math.max(1, Math.ceil(users.value.length / userPageSize)))
    currentEmail.value = currentResponse.data.email
  } catch {
    ElMessage.error('用户加载失败')
  } finally {
    loading.value = false
  }
}

function resetCreateForm() {
  Object.assign(createForm, { email: '', display_name: '', password: '', user_type: 'user' })
}

async function createUser() {
  if (!createForm.email.trim()) return ElMessage.warning('请输入邮箱')
  if (createForm.password.length < 8) return ElMessage.warning('初始密码至少 8 位')
  creating.value = true
  try {
    await api.post('/users', createForm)
    createOpen.value = false
    resetCreateForm()
    ElMessage.success('用户已创建')
    await load()
  } catch (error: any) {
    const detail = error.response?.data?.detail
    const message = Array.isArray(detail)
      ? detail.map((item) => item.loc?.includes('password') ? '初始密码至少 8 位' : item.loc?.includes('email') ? '请输入有效邮箱' : item.msg).join('；')
      : detail
    ElMessage.error(message || '创建用户失败')
  } finally {
    creating.value = false
  }
}

async function resetPassword(item: User) {
  const password = await ElMessageBox.prompt(`为 ${item.email} 设置新密码（至少 8 位）`, '重置密码', {
    inputType: 'password',
    inputValidator: (value) => value.length >= 8 || '密码至少 8 位',
  }).then(({ value }) => value).catch(() => null)
  if (!password) return
  try {
    await api.post(`/users/${item.id}/reset-password`, { password })
    ElMessage.success('密码已重置')
  } catch {
    ElMessage.error('密码重置失败')
  }
}

async function toggle(item: User) {
  const status = item.status === 'active' ? 'disabled' : 'active'
  try {
    await api.patch(`/users/${item.id}/status`, { status })
    await load()
  } catch {
    ElMessage.error('状态更新失败')
  }
}

async function removeUser(item: User) {
  try {
    await ElMessageBox.confirm(`删除“${item.email}”后，该账号无法再登录，其业务与审计历史会保留。`, '确认删除用户', { confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger', type: 'warning' })
    await api.delete(`/users/${item.id}`)
    ElMessage.success('用户已删除')
    await load()
  } catch (error: any) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(error.response?.data?.detail || '删除用户失败')
  }
}

const autoRefresh = useAutoRefresh(() => load(), 15000)
onMounted(async () => { await load(); autoRefresh.start() })
</script>

<template>
  <div class="page-grid users-page">
    <AppPageHeader title="用户管理" description="管理共享运营空间中的管理员和普通用户。">
      <template #actions><el-button v-if="canManage" type="primary" @click="createOpen = true">创建用户</el-button></template>
    </AppPageHeader>
    <section class="panel users-table-panel">
      <div class="panel-title"><span>用户列表</span><small class="muted">共 {{ users.length }} 个用户</small></div>
      <el-table :data="pagedUsers" v-loading="loading" class="data-table" table-layout="fixed">
        <el-table-column prop="email" label="邮箱" min-width="300" align="left" header-align="left" />
        <el-table-column prop="display_name" label="名称" min-width="180" align="left" header-align="left" />
        <el-table-column label="用户类型" min-width="150" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><div class="table-status-group"><el-tag :type="scope.row.user_type === 'admin' ? 'warning' : 'info'">{{ scope.row.user_type === 'admin' ? '管理员' : '普通用户' }}</el-tag></div></template></el-table-column>
        <el-table-column prop="status" label="状态" min-width="120" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><div class="table-status-group"><el-tag :type="scope.row.status === 'active' ? 'success' : 'danger'">{{ scope.row.status === 'active' ? '正常' : '已停用' }}</el-tag></div></template></el-table-column>
        <el-table-column v-if="canManage" label="操作" width="290" align="center" header-align="center"><template #default="scope"><div class="table-action-group"><el-button size="small" @click="resetPassword(scope.row)">重置密码</el-button><el-button size="small" @click="toggle(scope.row)">{{ scope.row.status === 'active' ? '停用' : '启用' }}</el-button><el-button size="small" type="danger" plain :disabled="scope.row.email === currentEmail" @click="removeUser(scope.row)">删除</el-button></div></template></el-table-column>
      </el-table>
      <div v-if="users.length" class="table-pagination"><el-pagination v-model:current-page="userPage" :page-size="userPageSize" :total="users.length" layout="total, prev, pager, next" background /></div>
      <div v-if="!users.length && !loading" class="table-empty">暂无用户数据。</div>
    </section>
    <el-dialog v-model="createOpen" title="创建用户" width="500px" @closed="resetCreateForm">
      <el-form label-position="top">
        <el-form-item label="邮箱"><el-input v-model="createForm.email" placeholder="name@example.com" /></el-form-item>
        <el-form-item label="名称"><el-input v-model="createForm.display_name" placeholder="用户显示名称" /></el-form-item>
        <el-form-item label="初始密码"><el-input v-model="createForm.password" type="password" minlength="8" show-password placeholder="至少 8 位" /><small class="form-hint">至少 8 位</small></el-form-item>
        <el-form-item label="用户类型"><el-radio-group v-model="createForm.user_type"><el-radio value="user">普通用户</el-radio><el-radio value="admin">管理员</el-radio></el-radio-group></el-form-item>
      </el-form>
      <template #footer><el-button @click="createOpen = false">取消</el-button><el-button type="primary" :loading="creating" @click="createUser">创建</el-button></template>
    </el-dialog>
  </div>
</template>
