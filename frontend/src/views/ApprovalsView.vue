<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'

type Approval = { id: string; task_id: string; status: string; review_note: string; created_at: string }
type Draft = {
  account_id: string
  target_post_id: string
  url?: string
  author_name?: string
  author_handle?: string
  english: string
  chinese?: string
}
type Detail = Approval & {
  task: { id: string; type: string; status: string; dry_run: boolean; target_accounts: string[]; params: Record<string, any> }
  invocations: any[]
}

const approvals = ref<Approval[]>([])
const loading = ref(false)
const approvalPage = ref(1)
const approvalPageSize = 10
const pagedApprovals = computed(() => approvals.value.slice((approvalPage.value - 1) * approvalPageSize, approvalPage.value * approvalPageSize))
const detailLoading = ref(false)
const drawerOpen = ref(false)
const detail = ref<Detail | null>(null)
const drafts = ref<Draft[]>([])
const savingDrafts = ref(false)

async function load() {
  loading.value = true
  try {
    approvals.value = (await api.get('/approvals')).data
    approvalPage.value = Math.min(approvalPage.value, Math.max(1, Math.ceil(approvals.value.length / approvalPageSize)))
  } catch {
    ElMessage.error('审核列表加载失败')
  } finally {
    loading.value = false
  }
}

async function openDetail(item: Approval) {
  detailLoading.value = true
  try {
    const response = await api.get(`/approvals/${item.id}/detail`)
    detail.value = response.data
    drafts.value = JSON.parse(JSON.stringify(response.data.task?.params?.drafts || []))
    drawerOpen.value = true
  } catch {
    ElMessage.error('审核详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

async function saveDrafts() {
  if (!detail.value || !drafts.value.length) return
  savingDrafts.value = true
  try {
    const response = await api.patch(`/approvals/${detail.value.id}/drafts`, {
      drafts: drafts.value.map((draft) => ({
        account_id: draft.account_id,
        target_post_id: draft.target_post_id,
        english: draft.english,
        chinese: draft.chinese || '',
      })),
    })
    detail.value = response.data
    drafts.value = JSON.parse(JSON.stringify(response.data.task?.params?.drafts || []))
    ElMessage.success('回复草稿已保存')
  } catch (error: any) {
    const message = error.response?.data?.detail
    ElMessage.error(typeof message === 'string' ? message : '回复草稿保存失败')
  } finally {
    savingDrafts.value = false
  }
}

async function decide(item: Approval, decision: 'approve' | 'reject' | 'request-change') {
  const isChangeRequest = decision === 'request-change'
  const note = await ElMessageBox.prompt(
    decision === 'approve' ? '可填写批准备注' : isChangeRequest ? '请输入需要修改的内容' : '请输入驳回原因',
    decision === 'approve' ? '批准任务' : isChangeRequest ? '要求修改' : '驳回任务',
    { inputValue: item.review_note || '', inputType: 'textarea' },
  ).then(({ value }) => value).catch(() => null)
  if (note === null) return
  try {
    await api.post(`/approvals/${item.id}/${decision}`, { note })
    ElMessage.success(decision === 'approve' ? '已批准' : isChangeRequest ? '已退回修改' : '已驳回')
    drawerOpen.value = false
    detail.value = null
    await load()
  } catch {
    ElMessage.error('审核操作失败')
  }
}

function closeDetail() {
  drawerOpen.value = false
  detail.value = null
  drafts.value = []
}

onMounted(load)
</script>

<template>
  <div class="page-grid">
    <div class="page-toolbar">
      <span>所有 Live 发帖、回复和批量写入任务必须在这里确认</span>
      <el-button @click="load" :loading="loading">刷新</el-button>
    </div>
    <el-table :data="pagedApprovals" v-loading="loading" class="data-table" table-layout="fixed">
      <el-table-column prop="task_id" label="任务 ID" min-width="250" align="left" header-align="left" />
      <el-table-column prop="status" label="状态" align="center" header-align="center" class-name="table-status-cell"><template #default="scope"><div class="table-status-group"><el-tag type="warning">{{ scope.row.status }}</el-tag></div></template></el-table-column>
      <el-table-column prop="created_at" label="提交时间" min-width="180" align="center" header-align="center" />
      <el-table-column label="操作" width="250" align="center" header-align="center">
        <template #default="scope">
          <div class="table-action-group">
            <el-button size="small" @click="openDetail(scope.row)" :loading="detailLoading">详情</el-button>
            <el-button size="small" type="success" @click="decide(scope.row, 'approve')">批准</el-button>
            <el-button size="small" type="warning" plain @click="decide(scope.row, 'request-change')">要求修改</el-button>
            <el-button size="small" type="danger" plain @click="decide(scope.row, 'reject')">驳回</el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>
    <div v-if="approvals.length" class="table-pagination"><el-pagination v-model:current-page="approvalPage" :page-size="approvalPageSize" :total="approvals.length" layout="total, prev, pager, next" background/></div>
    <div v-if="!approvals.length && !loading" class="table-empty">当前没有待审核任务。</div>

    <el-drawer v-model="drawerOpen" title="审核详情" size="620px" @close="closeDetail">
      <template v-if="detail">
        <dl class="task-detail">
          <dt>任务类型</dt><dd>{{ detail.task.type }}</dd>
          <dt>任务状态</dt><dd>{{ detail.task.status }}</dd>
          <dt>执行模式</dt><dd><el-tag :type="detail.task.dry_run ? 'info' : 'danger'">{{ detail.task.dry_run ? 'Dry-run' : 'Live' }}</el-tag></dd>
          <dt>目标账号</dt><dd>{{ detail.task.target_accounts.join(', ') || '未指定' }}</dd>
        </dl>
        <section v-if="drafts.length" class="approval-drafts">
          <div class="subsection-heading"><div><h3>回复草稿</h3><p>可在批准前修改文本。</p></div><el-button type="primary" :loading="savingDrafts" @click="saveDrafts">保存修改</el-button></div>
          <article v-for="draft in drafts" :key="`${draft.account_id}:${draft.target_post_id}`" class="approval-draft-item">
            <div class="approval-draft-meta"><strong>@{{ draft.author_handle || 'unknown' }}</strong><span>{{ draft.account_id }}</span><a v-if="draft.url" :href="draft.url" target="_blank" rel="noreferrer">打开原帖</a></div>
            <small>{{ draft.target_post_id }}</small>
            <el-input v-model="draft.english" type="textarea" :rows="4" maxlength="1000" show-word-limit />
            <el-input v-model="draft.chinese" class="translation-input" placeholder="中文备注（可选）" maxlength="1000" />
          </article>
        </section>
        <section v-else class="plan-empty">该审核任务没有可编辑的回复草稿。</section>
        <div class="approval-actions"><el-button type="success" @click="decide(detail, 'approve')">批准任务</el-button><el-button type="warning" plain @click="decide(detail, 'request-change')">要求修改</el-button><el-button type="danger" plain @click="decide(detail, 'reject')">驳回任务</el-button></div>
      </template>
    </el-drawer>
  </div>
</template>
