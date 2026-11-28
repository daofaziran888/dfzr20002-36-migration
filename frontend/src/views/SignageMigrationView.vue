<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>导视迁移交接</h2>
        <p class="page-desc">
          v1.0 点位迁移到 v2 后，按场馆核对点位归属、安装单和应急换向回执；同名入口在不同场馆互不影响。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="migrate-dry" type="button" @click="runMigrate(true)">
          试算迁移
        </button>
        <button class="btn primary" data-testid="migrate" type="button" @click="runMigrate(false)">
          执行迁移
        </button>
        <button class="btn" data-testid="refresh-audit" type="button" @click="refreshAudit">
          刷新核对
        </button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    <p v-if="message" class="migration-note">{{ message }}</p>

    <section class="info-card">
      <h4>迁移结果</h4>
      <p v-if="migration">
        目标版本 {{ migration.target_version }}，已迁移 {{ migration.migrated_count }} 条，
        待补归属 {{ migration.pending_owner_count }} 条
      </p>
      <ul v-if="migration?.pending_owner?.length">
        <li v-for="item in migration.pending_owner" :key="item.登记编号">
          {{ item.登记编号 }}：{{ item.旧点位文本 }}（{{ item.reason }}）
        </li>
      </ul>
      <p v-else-if="migration" class="empty-state">没有待补归属的旧牌</p>
    </section>

    <section class="info-card">
      <h4>场馆点位回执</h4>
      <form class="filter-bar" @submit.prevent="loadReceipt">
        <label class="filter-item">
          <span>场馆名称</span>
          <input v-model="venueName" data-testid="venue-input" placeholder="如 A馆主展厅" />
        </label>
        <label class="filter-item">
          <span>点位名称</span>
          <input v-model="pointName" data-testid="point-input" placeholder="如 东入口" />
        </label>
        <button class="btn primary" data-testid="load-receipt" type="submit">查询回执</button>
      </form>
      <div v-if="receipt" class="receipt" data-testid="point-receipt">
        <p>
          归属场馆：<strong>{{ receipt.归属场馆 }}</strong>
          | 点位：{{ receipt.点位名称 }}
          | 版本：{{ receipt.点位版本 }}
          | 点位登记编号：{{ receipt.点位登记编号 }}
          | 归属状态：{{ receipt.归属状态 }}
        </p>
        <p>旧点位文本：{{ receipt.旧点位文本 }}</p>
        <table class="data-table">
          <thead><tr><th>登记编号</th><th>安装点位</th><th>旧点位文本</th><th>指示方向</th><th>换向状态</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="row in receipt.导视牌" :key="row.id">
              <td>{{ row.登记编号 }}</td>
              <td>{{ row.安装点位 }}</td>
              <td>{{ row.旧点位文本 }}</td>
              <td>{{ row.指示方向 }}</td>
              <td>{{ row.换向状态 }}</td>
              <td>{{ row.status }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="receipt.安装单.length">
          安装单：
          <span v-for="item in receipt.安装单" :key="item.id" class="chip">
            {{ item.安装单号 }}（{{ item.安装版本 }} / {{ item.安装状态 }} / 原单 {{ item.原安装单号 || '—' }}）
          </span>
        </p>
      </div>
    </section>

    <section class="info-card">
      <h4>事故单续办</h4>
      <form class="filter-bar" @submit.prevent="runRedirect">
        <label class="filter-item">
          <span>事故单 ID</span>
          <input v-model.number="redirectForm.incidentId" data-testid="incident-id" />
        </label>
        <label class="filter-item">
          <span>场馆名称</span>
          <input v-model="redirectForm.venueName" data-testid="redirect-venue" />
        </label>
        <label class="filter-item">
          <span>点位名称</span>
          <input v-model="redirectForm.pointName" data-testid="redirect-point" />
        </label>
        <label class="filter-item">
          <span>原安装单号</span>
          <input v-model="redirectForm.originalInstallNo" data-testid="redirect-install" />
        </label>
        <button class="btn primary" data-testid="create-redirect" type="submit">发起应急换向</button>
      </form>
      <p v-if="redirectResult" class="migration-note">{{ redirectResult }}</p>
    </section>

    <section class="info-card">
      <h4>旧安装单续办</h4>
      <form class="filter-bar" @submit.prevent="runContinue">
        <label class="filter-item">
          <span>安装单 ID</span>
          <input v-model.number="installId" data-testid="install-id" />
        </label>
        <button class="btn primary" data-testid="continue-install" type="submit">续办 v2 安装</button>
      </form>
      <p v-if="continueResult" class="migration-note">{{ continueResult }}</p>
    </section>

    <section class="info-card">
      <h4>部署后核对：实际改了哪块牌</h4>
      <div v-if="audit">
        <p>
          已改动 {{ audit.affected_count }} 块牌，待补归属 {{ audit.pending_owner_count }} 项
        </p>
        <table class="data-table">
          <thead><tr><th>登记编号</th><th>场馆</th><th>点位</th><th>换向状态</th><th>方向</th><th>原安装单号</th></tr></thead>
          <tbody>
            <tr v-for="row in audit.affected_signage" :key="String(row.登记编号)">
              <td>{{ row.登记编号 }}</td>
              <td>{{ row.场馆名称 }}</td>
              <td>{{ row.点位名称 }}</td>
              <td>{{ row.换向状态 }}</td>
              <td>{{ row.指示方向 }}</td>
              <td>{{ row.原安装单号 }}</td>
            </tr>
          </tbody>
        </table>
        <p class="migration-note">
          未受影响的同名点位：
          <span v-for="row in audit.unaffected_same_name_signage" :key="String(row.登记编号)" class="chip">
            {{ row.场馆名称 }} / {{ row.点位名称 }} / {{ row.登记编号 }}（{{ row.换向状态 }}）
          </span>
        </p>
        <div v-if="audit.pending_owner_signage.length || audit.pending_owner_installs.length">
          <h5>待补归属</h5>
          <ul>
            <li v-for="row in audit.pending_owner_signage" :key="`s-${row.登记编号}`">
              导视牌 {{ row.登记编号 }}：{{ row.旧点位文本 }}
            </li>
            <li v-for="row in audit.pending_owner_installs" :key="`i-${row.安装单号}`">
              安装单 {{ row.安装单号 }}：{{ row.旧点位文本 }}
            </li>
          </ul>
        </div>
      </div>
      <p v-else class="empty-state">点击「刷新核对」查看部署后的实际改动</p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  continueInstall,
  createRedirect,
  fetchPointReceipt,
  fetchSignageAudit,
  migrateSignagePoints,
} from '@/api/signage-client'
import type { MigrationResult, SignageAudit, SignagePointReceipt } from '@/api/signage-client'

const errorMessage = ref('')
const message = ref('')
const migration = ref<MigrationResult | null>(null)
const venueName = ref('A馆主展厅')
const pointName = ref('东入口')
const receipt = ref<SignagePointReceipt | null>(null)
const audit = ref<SignageAudit | null>(null)
const redirectForm = reactive({
  incidentId: 2,
  venueName: 'A馆主展厅',
  pointName: '东入口',
  originalInstallNo: 'SIGNI-0001',
})
const redirectResult = ref('')
const installId = ref(1)
const continueResult = ref('')

function describe(error: unknown): string {
  return error instanceof Error ? error.message : '操作失败'
}

async function runMigrate(dryRun: boolean) {
  errorMessage.value = ''
  message.value = ''
  try {
    migration.value = await migrateSignagePoints(dryRun)
    message.value = dryRun ? '迁移试算完成，未写入数据' : '迁移已执行'
  } catch (error) {
    errorMessage.value = describe(error)
  }
}

async function loadReceipt() {
  errorMessage.value = ''
  try {
    receipt.value = await fetchPointReceipt(venueName.value, pointName.value)
  } catch (error) {
    receipt.value = null
    errorMessage.value = describe(error)
  }
}

async function runRedirect() {
  errorMessage.value = ''
  redirectResult.value = ''
  try {
    const result = await createRedirect({
      incident_id: redirectForm.incidentId,
      venue_name: redirectForm.venueName,
      point_name: redirectForm.pointName,
      original_install_no: redirectForm.originalInstallNo,
      direction: '反向',
      temporary: true,
    })
    const conflict = result.conflict as { type?: string } | null | undefined
    redirectResult.value = `${result.reason ?? '换向已登记'}${conflict?.type ? `（${conflict.type}）` : ''}`
    await refreshAudit()
  } catch (error) {
    redirectResult.value = describe(error)
  }
}

async function runContinue() {
  errorMessage.value = ''
  continueResult.value = ''
  try {
    const result = await continueInstall(installId.value)
    continueResult.value = result.reason
    await refreshAudit()
  } catch (error) {
    continueResult.value = describe(error)
  }
}

async function refreshAudit() {
  errorMessage.value = ''
  try {
    audit.value = await fetchSignageAudit()
  } catch (error) {
    errorMessage.value = describe(error)
  }
}

onMounted(async () => {
  await loadReceipt()
  await refreshAudit()
})
</script>

<style scoped>
.info-card {
  background: #f8f9fa;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
}
.info-card h4 { margin: 0 0 8px; color: #333; }
.info-card h5 { margin: 12px 0 6px; color: #333; font-size: 13px; }
.migration-note { font-size: 13px; color: #334155; }
.chip {
  display: inline-block;
  margin: 2px 6px 2px 0;
  padding: 2px 8px;
  background: #e8f4ff;
  border-radius: 4px;
  font-size: 12px;
  color: #1890ff;
}
</style>
