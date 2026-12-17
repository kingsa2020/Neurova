import { reactive, ref } from 'vue'
import i18n from '@/i18n'
import {
  approveRequest as apiApproveRequest,
  rejectRequest as apiRejectRequest,
  addWhitelistEntry,
} from '@/api/modules/governance'
import { uiMessage } from '@/utils/message'

/**
 * 治理审批（P0 ASK 人工确认）状态机（2026-09-08 ChatPage 拆分产物）。
 *
 * 模块级共享 reactive：SSE 处理器（页面编排层 openApprovalModal）与
 * GovernanceApprovalModal 组件零 props 连线。
 * confirm/reject 的 API 逻辑原样迁自 ChatPage（不改写）。
 *
 * 契约（2026-09-09）：confirm/reject 挂在弹窗 @ok/@cancel 事件处理器上，
 * 组件上下文之外调用，文案一律取 i18n.global.t——禁止 useI18n()（拆分前
 * 闭包捕获 setup 的 t，拆分迁入函数体后变成事件路径必然抛错）。
 */

export interface ApprovalSegment {
  text: string
  head: string
  connector: string
  quoted: boolean
}

const approvalModal = reactive({
  open: false,
  loading: false,
  approvalId: '',
  toolName: '',
  command: '',
  reason: '',
  // P1-2a：执行入参指纹尾（核验批准对象=执行对象）
  fingerprintTail: '',
  // P0-6 分段审批：多段命令的候选段（后端 governance.segments）
  segments: [] as ApprovalSegment[],
  // Dreaming 判定面（项 7）：历史反馈的建议性提示（后端审批单 metadata.dreamingHint）
  dreamingHint: '',
})
const approvalAddWhitelist = ref(false)
/** 审批记忆档位：'' = 仅本次 / exact / similar（补课 3.2，后端 approval_manager 记忆规则） */
const approvalRemember = ref<'' | 'exact' | 'similar'>('')

/** SSE approval_required 事件 → 打开弹窗（payload 字段原样迁自 ChatPage） */
function openApprovalModal(event: Record<string, any>): void {
  approvalModal.approvalId = event.approval_id || ''
  approvalModal.toolName = event.tool_name || ''
  const params = typeof event.params === 'string' ? event.params : JSON.stringify(event.params ?? {}, null, 2)
  approvalModal.command = params !== '{}' ? params : event.command || ''
  approvalModal.reason = event.reason || ''
  approvalModal.fingerprintTail = String(event.fingerprint_tail || '')
  approvalModal.dreamingHint = String(event.dreaming_hint || '')
  const govSegments = event.governance?.segments
  approvalModal.segments = Array.isArray(govSegments)
    ? govSegments.map((s: any) => ({
        text: String(s?.text ?? ''),
        head: String(s?.head ?? ''),
        connector: String(s?.connector ?? ''),
        quoted: Boolean(s?.quoted),
      }))
    : []
  approvalAddWhitelist.value = false
  approvalModal.open = true
}

/**
 * 提取可加入白名单的模式：从 params.command 取值（JSON 参数先取 command 字段），
 * 仅允许完整命令或具体脚本路径——拒绝多段/替换/裸 shell 与 sudo（只写首词过宽）。
 */
function extractWhitelistPattern(command: string): string {
  let trimmed = (command || '').trim()
  if (!trimmed) return ''
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed)
      trimmed = typeof parsed?.command === 'string' ? parsed.command.trim() : ''
    } catch {
      return ''
    }
  }
  if (!trimmed) return ''
  if (/[|;&`$()<>{}\n\r'"]/.test(trimmed)) return ''
  const tokens = trimmed.split(/\s+/)
  const rawProgram = tokens[0] || ''
  const base = rawProgram.split(/[\\/]/).pop()!.replace(/\.exe$/i, '').toLowerCase()
  const shellOrInterpreter = new Set([
    'sudo', 'su', 'env', 'eval', 'exec', 'xargs',
    'bash', 'sh', 'zsh', 'fish', 'cmd', 'powershell', 'pwsh',
    'python', 'python3', 'node', 'perl', 'ruby', 'php',
  ])
  if (shellOrInterpreter.has(base)) {
    if (base === 'sudo' || base === 'su' || base === 'env' || base === 'eval'
      || base === 'exec' || base === 'xargs') return ''
    const script = tokens[1] || ''
    if (!script || script.startsWith('-')) return ''
    const looksLikePath = /^(?:[A-Za-z]:[\\/]|\/|\.\.?[\\/])/.test(script)
      || /\.(?:sh|bash|py|js|mjs|cjs|ts|ps1|bat|cmd|rb|pl|php)$/i.test(script)
    if (!looksLikePath) return ''
    return `${rawProgram} ${script}`
  }
  return trimmed
}

/** 批准执行；审批成功后再按需写白名单（批准失败不得先改白名单） */
async function confirmApproval(): Promise<void> {
  const t = i18n.global.t
  if (!approvalModal.approvalId || approvalModal.loading) return
  approvalModal.loading = true
  try {
    const resp = await apiApproveRequest(
      approvalModal.approvalId,
      t('ui.userConfirmed'),
      approvalRemember.value || undefined,
    )
    approvalModal.open = false
    approvalRemember.value = ''
    const data = (resp as any)?.data?.data ?? (resp as any)?.data
    if (data?.executed && data?.result) {
      uiMessage.success(t('ui.approvedExecuted'))
    } else {
      uiMessage.success(t('ui.approved'))
    }
    if (approvalAddWhitelist.value) {
      const pattern = extractWhitelistPattern(approvalModal.command)
      if (pattern) {
        try {
          await addWhitelistEntry({
            pattern,
            match_type: 'prefix',
            note: t('ui.approvalNote', { id: approvalModal.approvalId }),
          })
        } catch (whitelistErr) {
          console.error('[Approval] add whitelist failed:', whitelistErr)
          uiMessage.error(t('ui.approveFailed'))
        }
      }
    }
  } catch (e) {
    console.error('[Approval] approve failed:', e)
    uiMessage.error(t('ui.approveFailed'))
  } finally {
    approvalModal.loading = false
  }
}

/** 拒绝执行 */
async function rejectApproval(): Promise<void> {
  const t = i18n.global.t
  if (!approvalModal.approvalId || approvalModal.loading) return
  approvalModal.loading = true
  try {
    await apiRejectRequest(approvalModal.approvalId, t('ui.userRejected'))
    approvalModal.open = false
    approvalRemember.value = ''
    uiMessage.info(t('ui.rejectedOperation'))
  } catch (e) {
    console.error('[Approval] reject failed:', e)
    uiMessage.error(t('ui.operationFailed'))
  } finally {
    approvalModal.loading = false
  }
}

export function useGovernanceApproval() {
  return {
    approvalModal,
    approvalAddWhitelist,
    approvalRemember,
    openApprovalModal,
    confirmApproval,
    rejectApproval,
  }
}
