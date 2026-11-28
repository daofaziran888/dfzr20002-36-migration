/** 导视点位 v2 迁移与应急换向 API */
import { request } from './client'

const BASE = '/api/exhibition/signage'

export interface SignagePointReceiptItem {
  id: number
  status: string
  指示内容: string
  安装点位: string
  旧点位文本: string
  指示方向: string
  换向状态: string
  归属状态: string
  登记编号: string
}

export interface SignageInstallReceiptItem {
  id: number
  安装单号: string
  安装版本: string
  原安装单号: string
  安装状态: string
  归属核对: string
  临时换向: string
  status: string
}

export interface SignagePointReceipt {
  ok: boolean
  归属场馆: string
  点位名称: string
  点位版本: string
  点位登记编号: string
  归属状态: string
  旧点位文本: string
  导视牌: SignagePointReceiptItem[]
  安装单: SignageInstallReceiptItem[]
}

export interface MigrationResult {
  ok: boolean
  dry_run: boolean
  target_version: string
  migrated_count: number
  pending_owner_count: number
  pending_owner: { id: number; 登记编号: string; 旧点位文本: string; reason: string }[]
  reason: string
}

export interface RedirectResult {
  ok?: boolean
  reason: string
  redirect?: Record<string, unknown>
  conflict?: Record<string, unknown> | null
  affected_signage?: Record<string, unknown>
  requires?: string[]
  candidates?: Record<string, unknown>[]
  detail?: { reason?: string; requires?: string[]; candidates?: Record<string, unknown>[] }
}

export interface InstallContinueResult {
  ok: boolean
  reason: string
  install?: Record<string, unknown>
  original_install?: Record<string, unknown>
  signage?: Record<string, unknown>
  idempotent?: boolean
  requires?: string[]
}

export interface SignageAudit {
  ok: boolean
  affected_count: number
  affected_signage: Record<string, unknown>[]
  unaffected_same_name_signage: Record<string, unknown>[]
  pending_owner_signage: Record<string, unknown>[]
  pending_owner_installs: Record<string, unknown>[]
  pending_owner_count: number
}

async function readJson<T>(response: Response): Promise<T> {
  const payload = (await response.json()) as T & { detail?: unknown }
  if (!response.ok) {
    const detail = payload?.detail
    if (typeof detail === 'string') throw new Error(detail)
    if (detail && typeof detail === 'object') {
      const reason = (detail as { reason?: string }).reason
      throw new Error(reason ?? JSON.stringify(detail))
    }
    throw new Error('导视点位操作失败')
  }
  return payload as T
}

export async function migrateSignagePoints(dryRun = false): Promise<MigrationResult> {
  const response = await request(`${BASE}/migrate?dry_run=${dryRun}`, { method: 'POST' })
  return readJson<MigrationResult>(response)
}

export async function fetchPointReceipt(
  venueName: string,
  pointName: string,
): Promise<SignagePointReceipt> {
  const query = new URLSearchParams({ venue_name: venueName, point_name: pointName })
  const response = await request(`${BASE}/point-receipt?${query.toString()}`)
  return readJson<SignagePointReceipt>(response)
}

export async function fetchLegacyReceipt(regNo: string): Promise<Record<string, unknown>> {
  const response = await request(`${BASE}/legacy-receipt/${encodeURIComponent(regNo)}`)
  return readJson<Record<string, unknown>>(response)
}

export async function confirmOwnership(
  signageId: number,
  venueName: string,
  pointName: string,
): Promise<Record<string, unknown>> {
  const response = await request(`${BASE}/${signageId}/ownership`, {
    method: 'POST',
    body: JSON.stringify({ venue_name: venueName, point_name: pointName }),
  })
  return readJson<Record<string, unknown>>(response)
}

export async function createRedirect(payload: {
  incident_id: number
  signage_id?: number
  venue_name?: string
  point_name?: string
  original_install_no: string
  direction?: string
  temporary?: boolean
}): Promise<RedirectResult> {
  const response = await request(`${BASE}/redirect`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return readJson<RedirectResult>(response)
}

export async function revokeRedirect(redirectId: number): Promise<Record<string, unknown>> {
  const response = await request(`${BASE}/redirect/${redirectId}/revoke`, { method: 'POST' })
  return readJson<Record<string, unknown>>(response)
}

export async function continueInstall(
  installId: number,
  direction = '',
): Promise<InstallContinueResult> {
  const response = await request(`${BASE}/install/${installId}/continue`, {
    method: 'POST',
    body: JSON.stringify({ direction }),
  })
  return readJson<InstallContinueResult>(response)
}

export async function fetchSignageAudit(): Promise<SignageAudit> {
  const response = await request(`${BASE}/audit`)
  return readJson<SignageAudit>(response)
}

export async function fetchIncidentReceipt(incidentId: number): Promise<Record<string, unknown>> {
  const response = await request(`${BASE}/incident/${incidentId}/receipt`)
  return readJson<Record<string, unknown>>(response)
}
