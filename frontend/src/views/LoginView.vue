<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api } from '../api'

const router = useRouter()
const email = ref('admin@example.com')
const password = ref('')
const loading = ref(false)

async function login() {
  if (loading.value) return
  loading.value = true
  try {
    const { data } = await api.post('/auth/login', { email: email.value, password: password.value })
    localStorage.setItem('x_agent_ops_token', data.access_token)
    localStorage.setItem('x_agent_ops_refresh_token', data.refresh_token)
    router.push('/dashboard')
  } catch (error: any) {
    const status = error.response?.status
    const message = status === 401
      ? '账号或密码错误'
      : status === 403
        ? '用户已停用，请联系管理员'
        : status
          ? '登录服务异常，请稍后重试'
          : '无法连接登录服务，请检查 API 是否启动'
    ElMessage.error(message)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="login-page">
    <section class="login-panel"><div class="brand large"><span class="brand-mark">星</span><div><strong>运营星</strong><small>智能体运营系统</small></div></div><p class="login-copy">统一管理账号、内容和执行任务，所有高风险操作经过审核。</p><el-form @submit.prevent="login"><el-form-item label="邮箱"><el-input v-model="email" type="email" /></el-form-item><el-form-item label="密码"><el-input v-model="password" type="password" show-password @keyup.enter="login" /></el-form-item><el-button type="primary" size="large" native-type="submit" :loading="loading" class="full-button">登录系统</el-button></el-form></section>
  </main>
</template>
