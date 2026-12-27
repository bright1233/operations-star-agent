<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Document, Picture, VideoPlay } from '@element-plus/icons-vue'
import { api } from '../api'
import AppPageHeader from '../components/AppPageHeader.vue'
import { useAutoRefresh } from '../composables/useAutoRefresh'

type Role = { id: string; name: string; role_id: string }
type Asset = { id: string; source_type: string; filename: string; description: string; prompt_summary: string; available: boolean; used: boolean }

const roles = ref<Role[]>([])
const selectedRole = ref('')
const assets = ref<Asset[]>([])
const loading = ref(false)
const viewMode = ref<'grid' | 'table'>('grid')
const assetPage = ref(1)
const assetPageSize = 10
const generated = ref<{ contentId: string; copy: string; mediaName: string } | null>(null)
const pagedAssets = computed(() => assets.value.slice((assetPage.value - 1) * assetPageSize, assetPage.value * assetPageSize))

function assetTypeLabel(type: string) {
  return type === 'video' ? '视频' : type === 'image' ? '图片' : type || '素材'
}

async function loadRoles(showError = true) {
  try {
    roles.value = (await api.get('/roles')).data
    if (!selectedRole.value && roles.value.length) {
      selectedRole.value = roles.value[0].id
    }
    if (selectedRole.value && roles.value.some((role) => role.id === selectedRole.value)) await loadAssets(showError)
  } catch (error: any) {
    if (showError) ElMessage.error(error.response?.data?.detail || '角色列表读取失败')
  }
}

async function loadAssets(showError = true) {
  if (!selectedRole.value) return
  loading.value = true
  assetPage.value = 1
  try {
    assets.value = (await api.get(`/roles/${selectedRole.value}/media`)).data
  } catch {
    if (showError) ElMessage.error('素材清单读取失败')
  } finally {
    loading.value = false
  }
}

async function catalog() {
  if (!selectedRole.value) return
  loading.value = true
  assetPage.value = 1
  try {
    assets.value = (await api.post(`/roles/${selectedRole.value}/catalog`)).data
    ElMessage.success('素材清单已更新，尚未下载文件')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '素材清单更新失败')
  } finally {
    loading.value = false
  }
}

async function sync() {
  if (!selectedRole.value) return
  loading.value = true
  try {
    const result = (await api.post(`/roles/${selectedRole.value}/media/sync`)).data
    ElMessage.success(`下载 ${result.downloaded} 个，跳过 ${result.skipped} 个，失败 ${result.failed} 个`)
    await loadAssets()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '素材同步失败')
  } finally {
    loading.value = false
  }
}

async function generateCopy() {
  if (!selectedRole.value) return
  try {
    generated.value = (await api.post(`/roles/${selectedRole.value}/generate-post-copy`)).data
    ElMessage.success('Qwen 文案已生成，可复制内容 ID 到任务中心排期')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '文案生成失败')
  }
}

async function preview(asset: Asset) {
  try {
    const response = await api.get(`/roles/media/${asset.id}/preview`, { responseType: 'blob' })
    window.open(URL.createObjectURL(response.data), '_blank', 'noopener')
  } catch {
    ElMessage.error('素材文件尚未下载')
  }
}

const autoRefresh = useAutoRefresh(() => loadRoles(false), 15000)
onMounted(async () => { await loadRoles(); autoRefresh.start() })
</script>

<template>
  <div class="page-grid contents-page">
    <AppPageHeader title="内容与素材" description="查看角色素材清单、下载状态和可用于发帖的内容。" />
    <section class="panel content-toolbar">
      <div class="content-toolbar-row">
        <el-select v-model="selectedRole" placeholder="选择角色" filterable @change="loadAssets">
          <el-option v-for="role in roles" :key="role.id" :label="`${role.name} · ${role.role_id}`" :value="role.id" />
        </el-select>
        <el-button :disabled="!selectedRole" @click="catalog">读取清单</el-button>
        <el-button type="primary" :disabled="!selectedRole" @click="sync">同步素材</el-button>
        <el-button type="success" :disabled="!selectedRole" @click="generateCopy">生成发帖文案</el-button>
        <el-radio-group v-model="viewMode" class="view-mode-switch" size="small">
          <el-radio-button label="grid">卡片</el-radio-button>
          <el-radio-button label="table">表格</el-radio-button>
        </el-radio-group>
      </div>
      <el-alert v-if="generated" type="success" :closable="false" class="browser-alert">
        <template #title>内容 ID：{{ generated.contentId }} · 素材：{{ generated.mediaName }}</template>
        {{ generated.copy }}
      </el-alert>
    </section>
    <section class="panel contents-panel" v-loading="loading">
      <div class="panel-title"><span>{{ assets.length }} 个素材</span><small class="muted">描述和下载状态来自角色素材清单</small></div>
      <div v-if="viewMode === 'grid' && pagedAssets.length" class="asset-grid">
        <article v-for="asset in pagedAssets" :key="asset.id" class="asset-tile">
          <div class="asset-tile-preview" :class="asset.source_type"><el-icon><VideoPlay v-if="asset.source_type === 'video'" /><Picture v-else-if="asset.source_type === 'image'" /><Document v-else /></el-icon><el-tag size="small" effect="dark">{{ assetTypeLabel(asset.source_type) }}</el-tag></div>
          <div class="asset-tile-body"><strong :title="asset.filename">{{ asset.filename }}</strong><p :title="asset.description || asset.prompt_summary">{{ asset.description || asset.prompt_summary || '暂无素材描述' }}</p><div class="asset-tile-meta"><el-tag size="small" :type="asset.available ? 'success' : 'info'">{{ asset.available ? '已下载' : '仅清单' }}</el-tag><el-tag v-if="asset.used" size="small" type="warning">已使用</el-tag><el-button text size="small" :disabled="!asset.available" @click="preview(asset)">预览</el-button></div></div>
        </article>
      </div>
       <el-table v-if="viewMode === 'table'" :data="pagedAssets" class="data-table" table-layout="fixed">
         <el-table-column prop="source_type" label="类型" width="90" align="center" header-align="center"><template #default="scope">{{ assetTypeLabel(scope.row.source_type) }}</template></el-table-column>
         <el-table-column prop="filename" label="文件名" min-width="240" align="left" header-align="left" show-overflow-tooltip />
         <el-table-column prop="description" label="素材描述" min-width="420" align="left" header-align="left" show-overflow-tooltip><template #default="scope">{{ scope.row.description || scope.row.prompt_summary || '-' }}</template></el-table-column>
         <el-table-column label="状态" width="150" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><el-tag :type="scope.row.available ? 'success' : 'info'">{{ scope.row.available ? '已下载' : '仅清单' }}</el-tag><el-tag v-if="scope.row.used" type="warning" size="small">已使用</el-tag></template></el-table-column>
         <el-table-column label="操作" width="90" align="center" header-align="center"><template #default="scope"><div class="table-action-group"><el-button size="small" :disabled="!scope.row.available" @click="preview(scope.row)">预览</el-button></div></template></el-table-column>
      </el-table>
      <div v-if="assets.length" class="table-pagination"><el-pagination v-model:current-page="assetPage" :page-size="assetPageSize" :total="assets.length" layout="total, prev, pager, next" background /></div>
      <div v-if="selectedRole && !assets.length && !loading" class="table-empty">暂无素材，请先读取角色清单。</div>
    </section>
  </div>
</template>
