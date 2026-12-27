<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Profile = { id: string; profileId: string; name: string; status: string; accountId: string | null; lastHealthAt: string | null; message: string }
const profiles = ref<Profile[]>([])
const loading = ref(false)
const profilePage = ref(1)
const profilePageSize = 10
const pagedProfiles = computed(() => profiles.value.slice((profilePage.value - 1) * profilePageSize, profilePage.value * profilePageSize))
function clampPage() { profilePage.value = Math.min(profilePage.value, Math.max(1, Math.ceil(profiles.value.length / profilePageSize))) }
async function load(showError = true) { loading.value = true; try { profiles.value = (await api.get('/browser-environment')).data; clampPage() } catch { if (showError) ElMessage.error('浏览器环境读取失败') } finally { loading.value = false } }
async function refresh(showMessage = true) { loading.value = true; profilePage.value = 1; try { profiles.value = (await api.post('/browser-environment/refresh')).data; if (showMessage) ElMessage.success('BitBrowser 环境已刷新') } catch (error: any) { if (showMessage) ElMessage.error(error.response?.data?.detail || 'BitBrowser 不可用') } finally { loading.value = false } }
async function openProfile(profile: Profile) { loading.value = true; try { await api.post(`/browser-environment/${profile.id}/open`); profiles.value = (await api.get('/browser-environment')).data; clampPage(); ElMessage.success(`${profile.name} 已启动`) } catch (error: any) { ElMessage.error(error.response?.data?.detail || 'BitBrowser Profile 启动失败') } finally { loading.value = false } }
const autoRefresh = useAutoRefresh(() => refresh(false), 15000)
onMounted(async () => { await load(); autoRefresh.start() })
</script>

<template>
  <div class="page-grid browser-page">
    <AppPageHeader title="浏览器环境" description="管理 BitBrowser Profile，并查看角色绑定与环境健康状态。">
      <template #actions><el-button type="primary" :loading="loading" @click="refresh">刷新 BitBrowser</el-button></template>
    </AppPageHeader>
    <el-table :data="pagedProfiles" v-loading="loading" class="data-table" table-layout="fixed">
      <el-table-column prop="name" label="Profile 名称" align="left" header-align="left"/>
      <el-table-column prop="profileId" label="Profile ID" min-width="220" align="left" header-align="left"/>
      <el-table-column prop="accountId" label="关联账号" align="left" header-align="left"/>
      <el-table-column prop="status" label="状态" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><div class="table-status-group"><el-tag :type="scope.row.status === 'active' ? 'success' : 'warning'">{{ scope.row.status === 'active' ? '已启动' : '已关闭' }}</el-tag></div></template></el-table-column>
      <el-table-column prop="message" label="检查结果" min-width="220" align="left" header-align="left" show-overflow-tooltip/>
      <el-table-column label="操作" width="110" align="center" header-align="center"><template #default="scope"><div class="table-action-group"><el-button size="small" type="primary" plain :disabled="scope.row.status === 'active'" @click="openProfile(scope.row)">启动</el-button></div></template></el-table-column>
    </el-table>
    <div v-if="profiles.length" class="table-pagination"><el-pagination v-model:current-page="profilePage" :page-size="profilePageSize" :total="profiles.length" layout="total, prev, pager, next" background/></div>
    <div v-if="!profiles.length && !loading" class="table-empty">点击“刷新 BitBrowser”读取本机 Profile。</div>
  </div>
</template>
