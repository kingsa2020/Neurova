<template>
  <div class="interop-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">{{ t('ontology.interopTitle') }}</h2>
        <p class="page-subtitle">{{ t('ontology.interopSubtitle') }}</p>
      </div>
    </div>

    <!-- 导出格式卡：五格式 REST 已接线；RDF 1.1 基线，RDF 1.2 只观察 -->
    <GlassPanel class="panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="interop-export-title">{{ t('ontology.exportTitle') }}</span>
        <span class="admin-note">{{ t('ontology.exportAdminOnly') }}</span>
      </div>
      <p class="honest-note" data-testid="interop-export-note">RDF 1.1 baseline; RDF 1.2 observe only.</p>
      <div class="format-grid">
        <div v-for="format in FORMATS" :key="format.key" class="format-card format-card--live" :data-testid="`export-${format.key}-card`">
          <div class="format-name">{{ format.name }}</div>
          <p class="format-desc">{{ format.desc }}</p>
          <GlassButton
            size="sm"
            :loading="exportingFormat === format.key"
            :disabled="!isAdmin"
            :data-testid="`export-${format.key}-btn`"
            @click="downloadFormat(format)"
          >
            {{ t('ontology.exportDownload') }}
          </GlassButton>
        </div>
      </div>
    </GlassPanel>

    <!-- UO-8：公开词汇表与契约版本（登录可读；不冒充导出格式卡） -->
    <GlassPanel class="panel" data-testid="vocab-contract-panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="vocab-contract-title">{{ t('ontology.vocabContractTitle') }}</span>
      </div>
      <p class="honest-note">{{ t('ontology.vocabContractNote') }}</p>
      <div class="format-grid">
        <div class="format-card format-card--live" data-testid="vocabulary-card">
          <div class="format-name">{{ t('ontology.vocabularyName') }}</div>
          <p class="format-desc">{{ t('ontology.vocabularyDesc') }}</p>
          <GlassButton size="sm" :loading="vocabLoading" data-testid="download-vocabulary-btn"
                       @click="downloadVocabulary">{{ t('ontology.exportDownload') }}</GlassButton>
        </div>
        <div class="format-card format-card--live" data-testid="contract-card">
          <div class="format-name">{{ t('ontology.contractName') }}</div>
          <p class="format-desc">{{ t('ontology.contractDesc') }}</p>
          <GlassButton size="sm" :loading="contractLoading" data-testid="download-contract-btn"
                       @click="downloadContract">{{ t('ontology.exportDownload') }}</GlassButton>
        </div>
      </div>
      <p v-if="contractSummary" class="honest-note mono" data-testid="contract-summary">{{ contractSummary }}</p>
    </GlassPanel>

    <!-- P2-4：Ossie 风格语义模型导入（admin；缺省 dry-run 预检，apply 才成版） -->
    <GlassPanel class="panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="ossie-import-title">{{ t('ontology.ossieImportTitle') }}</span>
        <span class="admin-note">{{ t('ontology.exportAdminOnly') }}</span>
      </div>
      <p class="honest-note" data-testid="ossie-import-note">{{ t('ontology.ossieImportNote') }}</p>
      <a-textarea
        v-model:value="ossieDocument"
        :rows="6"
        class="ossie-textarea"
        data-testid="ossie-import-input"
        :placeholder="t('ontology.ossieImportPlaceholder')"
      />
      <div class="ossie-actions">
        <a-checkbox v-model:checked="ossieDryRun" data-testid="ossie-dryrun-switch">
          {{ t('ontology.ossieDryRun') }}
        </a-checkbox>
        <GlassButton
          size="sm"
          variant="primary"
          :loading="ossieImporting"
          :disabled="!isAdmin || !ossieDocument.trim()"
          data-testid="ossie-import-btn"
          @click="doOssieImport"
        >{{ t('ontology.ossieImportBtn') }}</GlassButton>
      </div>
      <div v-if="ossieResult" class="ossie-result" data-testid="ossie-import-result">
        <a-alert
          :type="ossieResult.accepted ? 'success' : 'warning'"
          show-icon
          :message="ossieResult.accepted ? t('ontology.ossieImportAccepted') : t('ontology.ossieImportRejected')"
        />
        <p v-if="ossieResult.baselineId" class="ossie-line mono">baseline: {{ ossieResult.baselineId }}</p>
        <p v-if="ossieResult.note" class="ossie-line">{{ ossieResult.note }}</p>
        <ul v-if="ossieResult.preflight?.length" class="ossie-preflight" data-testid="ossie-preflight">
          <li v-for="(finding, index) in ossieResult.preflight" :key="index" class="ossie-finding">
            <span class="mono">{{ finding.term_id }}</span> — {{ finding.finding }}
          </li>
        </ul>
      </div>
    </GlassPanel>

    <!-- UO-8：OKF v0.2 bundle 导入导出（导出登录可读；导入仅 admin，缺省 dry-run） -->
    <GlassPanel class="panel" data-testid="okf-panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="okf-title">{{ t('ontology.okfTitle') }}</span>
        <span class="admin-note">{{ t('ontology.exportAdminOnly') }}</span>
      </div>
      <p class="honest-note">{{ t('ontology.okfExportNote') }}</p>
      <div class="ossie-actions">
        <GlassButton size="sm" :loading="okfExporting" data-testid="okf-export-btn"
                     @click="downloadOkfBundle">{{ t('ontology.okfExportBtn') }}</GlassButton>
      </div>
      <a-textarea
        v-model:value="okfDocument"
        :rows="5"
        class="ossie-textarea"
        data-testid="okf-import-input"
        :placeholder="t('ontology.okfImportPlaceholder')"
      />
      <div class="ossie-actions">
        <a-checkbox v-model:checked="okfDryRun" data-testid="okf-dryrun-switch">
          {{ t('ontology.ossieDryRun') }}
        </a-checkbox>
        <GlassButton
          size="sm"
          variant="primary"
          :loading="okfImporting"
          :disabled="!isAdmin || !okfDocument.trim()"
          data-testid="okf-import-btn"
          @click="doOkfImport"
        >{{ t('ontology.ossieImportBtn') }}</GlassButton>
      </div>
      <div v-if="okfResult" class="ossie-result" data-testid="okf-import-result">
        <a-alert
          :type="okfResult.accepted ? 'success' : (okfDryRunPassed ? 'info' : 'warning')"
          show-icon
          :message="okfResult.accepted ? t('ontology.ossieImportAccepted') : (okfDryRunPassed ? t('ontology.okfDryRunPassed') : t('ontology.ossieImportRejected'))"
        />
        <p v-if="okfResult.baselineId" class="ossie-line mono">baseline: {{ okfResult.baselineId }}</p>
        <p class="ossie-line" data-testid="okf-import-stats">
          {{ t('ontology.okfImportStats', {
            terms: okfResult.terms ?? 0,
            rules: okfResult.rules ?? 0,
            skipped: okfResult.skipped ?? 0,
          }) }}
        </p>
        <p v-if="okfResult.note" class="ossie-line">{{ okfResult.note }}</p>
      </div>
    </GlassPanel>

    <!-- OC-5：RDF/XML 导入只读预览（inert 姿态，不执行公理） -->
    <GlassPanel class="panel" data-testid="rdf-preview-panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="rdf-preview-title">{{ t('ontology.rdfPreviewTitle') }}</span>
        <span class="admin-note">{{ t('ontology.exportAdminOnly') }}</span>
      </div>
      <p class="honest-note">{{ t('ontology.rdfPreviewInertNote') }}</p>
      <div class="rdf-upload-row">
        <input
          type="file"
          accept=".rdf,.xml,application/rdf+xml"
          data-testid="rdf-preview-file"
          @change="onRdfFileChange"
        />
        <GlassButton
          size="sm"
          :loading="rdfUploading"
          :disabled="!isAdmin || !rdfFile"
          data-testid="rdf-preview-upload"
          @click="uploadAndPreview"
        >{{ t('ontology.rdfPreviewUpload') }}</GlassButton>
      </div>
      <div class="iri-bar">
        <a-input
          v-model:value="rdfSha"
          size="sm"
          class="iri-input mono"
          :placeholder="t('ontology.rdfPreviewShaPh')"
          data-testid="rdf-preview-sha"
          @press-enter="lookupPreview()"
        />
        <GlassButton
          size="sm"
          :loading="rdfPreviewing"
          :disabled="!isAdmin || !rdfSha.trim()"
          data-testid="rdf-preview-lookup"
          @click="lookupPreview()"
        >{{ t('ontology.rdfPreviewLookup') }}</GlassButton>
      </div>
      <div v-if="rdfPreviewError" class="rdf-preview-error" data-testid="rdf-preview-error">{{ rdfPreviewError }}</div>
      <div v-if="rdfPreview" class="rdf-preview-result" data-testid="rdf-preview-result">
        <div class="detail-row">
          <span class="k">inert</span>
          <span class="v mono" data-testid="rdf-preview-inert">
            {{ rdfPreview.inert ? t('ontology.rdfPreviewInertTrue') : t('ontology.rdfPreviewInertFalse') }}
          </span>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.rdfPreviewTriples') }}</span>
          <span class="v mono" data-testid="rdf-preview-triples">{{ rdfPreview.triple_count }}</span>
        </div>
        <div class="detail-row">
          <span class="k">OWL</span>
          <span class="v mono" data-testid="rdf-preview-owl">{{ owlSummary }}</span>
        </div>
        <div class="detail-row">
          <span class="k">SHACL</span>
          <span class="v mono" data-testid="rdf-preview-shacl">{{ shaclSummary }}</span>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.rdfPreviewUnsupported') }}</span>
          <span class="v mono" data-testid="rdf-preview-unsupported-total">{{ rdfPreview.unsupported_total }}</span>
        </div>
        <ul v-if="rdfPreview.unsupported.length" class="rdf-preview-list" data-testid="rdf-preview-unsupported-list">
          <li v-for="(line, index) in rdfPreview.unsupported" :key="index" class="mono">{{ line }}</li>
        </ul>
        <div class="detail-row">
          <span class="k">{{ t('ontology.rdfPreviewPredicates') }}</span>
          <span class="v mono" data-testid="rdf-preview-predicates">{{ predicateSummary }}</span>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.rdfPreviewNamespaces') }}</span>
          <span class="v mono" data-testid="rdf-preview-namespaces">{{ namespaceSummary }}</span>
        </div>
        <p v-if="rdfPreviewTruncated" class="honest-note" data-testid="rdf-preview-truncated">
          {{ t('ontology.rdfPreviewTruncated') }}
        </p>
      </div>
    </GlassPanel>

    <!-- 稳定 IRI 解析（B12）：kbg:/外部 IRI → 术语行；失败显式报错 -->
    <GlassPanel class="panel">
      <div class="panel-head">
        <span class="panel-title" data-testid="iri-title">{{ t('ontology.iriTitle') }}</span>
      </div>
      <div class="iri-bar">
        <a-input
          v-model:value="iriInput"
          size="sm"
          class="iri-input"
          data-testid="iri-input"
          :placeholder="t('ontology.iriHint')"
          @press-enter="resolveIri"
        />
        <GlassButton size="sm" :loading="resolving" data-testid="iri-resolve-btn" @click="resolveIri">
          {{ t('ontology.iriResolveBtn') }}
        </GlassButton>
      </div>
      <p v-if="!iriResult && !iriError" class="iri-empty" data-testid="iri-empty">{{ t('ontology.iriEmpty') }}</p>
      <a-alert
        v-else-if="iriError"
        type="error"
        show-icon
        data-testid="iri-error"
        :message="t('ontology.iriNotFound')"
      />
      <div v-else-if="iriResult" class="iri-result" data-testid="iri-result">
        <div class="detail-row">
          <span class="k">term_id</span>
          <span class="v mono">{{ iriResult.term_id }}</span>
          <a-button type="text" size="sm" data-testid="iri-copy" @click="copyIri">
            {{ t('ontology.copyIri') }}
          </a-button>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.termLabel') }}</span>
          <span class="v">{{ iriResult.term?.label || '-' }}</span>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.termKind') }}</span>
          <span class="v">{{ iriResult.term?.kind || '-' }}</span>
        </div>
        <div class="detail-row">
          <span class="k">{{ t('ontology.termExternalIris') }}</span>
          <span class="v mono">{{ jsonOrDash(iriResult.term?.external_iris) }}</span>
        </div>
      </div>
    </GlassPanel>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAuthStore } from '@/stores/auth'
import { message } from 'ant-design-vue'
import GlassPanel from '@/components/GlassPanel.vue'
import GlassButton from '@/components/GlassButton.vue'
import {
  exportOntologyJsonLd,
  exportOntologyOwl,
  exportOntologyProv,
  exportOntologyCsv,
  exportOntologyCypher,
  exportOntologyGexf,
  exportOntologyGraphML,
  exportOntologyShacl,
  exportOntologyTtl,
  exportOssieYaml,
  importOssieYaml,
  uploadOntologyRdfXml,
  previewOntologyRdfImport,
  resolveOntologyIri,
  getOntologyVocabulary,
  getOntologyContract,
  exportOkfBundle,
  importOkfBundle,
} from '@/api/modules/ontology'
import type { IriResolution, OkfImportResult, OssieImportResult, RdfImportPreview } from '@/types/ontology'
import { jsonOrDash } from '@/utils/ontologyFormat'

const authStore = useAuthStore()

const { t } = useI18n()

interface ExportFormat {
  key: string
  name: string
  desc: string
  filename: string
  mime: string
  run: () => Promise<string>
}

const FORMATS: ExportFormat[] = [
  { key: 'ttl', name: 'Turtle', desc: t('ontology.exportTurtleDesc'), filename: 'ontology-export.ttl', mime: 'text/turtle', run: () => exportOntologyTtl() },
  { key: 'jsonld', name: 'JSON-LD', desc: 'JSON-LD @context + @graph', filename: 'ontology-export.jsonld', mime: 'application/ld+json', run: () => exportOntologyJsonLd() },
  { key: 'owl', name: 'OWL 2 RL', desc: 'subClass / inverse / transitive axioms', filename: 'ontology-export.owl.ttl', mime: 'text/turtle', run: () => exportOntologyOwl() },
  { key: 'shacl', name: 'SHACL', desc: 'shape registry → sh: shapes', filename: 'ontology-shapes.ttl', mime: 'text/turtle', run: () => exportOntologyShacl() },
  { key: 'prov', name: 'PROV-O', desc: 'activities / derivations', filename: 'ontology-prov.ttl', mime: 'text/turtle', run: () => exportOntologyProv() },
  { key: 'graphml', name: 'GraphML', desc: 'XML graph exchange', filename: 'ontology-export.graphml', mime: 'application/graphml+xml', run: () => exportOntologyGraphML() },
  { key: 'gexf', name: 'GEXF', desc: 'GEXF 1.3 graph exchange', filename: 'ontology-export.gexf', mime: 'application/gexf+xml', run: () => exportOntologyGexf() },
  { key: 'cypher', name: 'Cypher', desc: 'CREATE statements dump', filename: 'ontology-export.cypher', mime: 'text/plain', run: () => exportOntologyCypher() },
  { key: 'csv', name: 'CSV', desc: 'nodes / edges dual file', filename: 'ontology-export.csv', mime: 'text/csv', run: () => exportOntologyCsv() },
  { key: 'ossie', name: 'Ossie YAML', desc: t('ontology.ossieExportBtn'), filename: 'ontology-export.ossie.yaml', mime: 'application/yaml', run: () => exportOssieYaml() },
  { key: 'ossie-official', name: 'Apache Ossie ontology', desc: t('ontology.ossieOfficialDesc'), filename: 'ontology-export.ossie-official.yaml', mime: 'application/yaml', run: () => exportOssieYaml('ossie') },
]

const exportingFormat = ref('')
const resolving = ref(false)
const iriInput = ref('')
const iriResult = ref<Extract<IriResolution, { kind: 'term' }> | null>(null)
const iriError = ref(false)

// P2-4：Ossie 语义模型导入（缺省 dry-run 只预检；取消勾选才 apply 经流水线成版）
const ossieDocument = ref('')
const ossieDryRun = ref(true)
const ossieImporting = ref(false)
const ossieResult = ref<OssieImportResult | null>(null)

// UO-8：公开词汇表/契约与 OKF bundle（读面登录可用；OKF 导入仅 admin + dry-run）
const vocabLoading = ref(false)
const contractLoading = ref(false)
const contractSummary = ref('')
const okfExporting = ref(false)
const okfImporting = ref(false)
const okfDryRun = ref(true)
const okfDocument = ref('')
const okfResult = ref<OkfImportResult | null>(null)
// dry-run 成功时后端 accepted 恒 false（未落库不等于被拒）；无 preflight finding 才算预检通过
const okfDryRunPassed = computed(() => Boolean(okfResult.value?.dry_run && !(okfResult.value?.preflight?.length)))

function downloadText(filename: string, text: string, mime: string) {
  const url = URL.createObjectURL(new Blob([text], { type: mime }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

async function downloadVocabulary() {
  if (vocabLoading.value) return
  vocabLoading.value = true
  try {
    const text = await getOntologyVocabulary('turtle')
    downloadText('ontology-vocabulary.ttl', text, 'text/turtle')
  } catch {
    message.error(t('common.error'))
  } finally {
    vocabLoading.value = false
  }
}

async function downloadContract() {
  if (contractLoading.value) return
  contractLoading.value = true
  try {
    const res: any = await getOntologyContract()
    const data = res?.data ?? res ?? {}
    contractSummary.value = [
      data.contractVersion ? `contract ${data.contractVersion}` : '',
      data.vocabulary?.version ? `vocabulary ${data.vocabulary.version}` : '',
      data.standards?.ossie?.specVersion ? `ossie ${data.standards.ossie.specVersion}` : '',
      data.standards?.okf?.version ? `okf ${data.standards.okf.version}` : '',
    ].filter(Boolean).join(' · ')
    downloadText('ontology-contract.json', JSON.stringify(data, null, 2), 'application/json')
  } catch {
    message.error(t('common.error'))
  } finally {
    contractLoading.value = false
  }
}

async function downloadOkfBundle() {
  if (okfExporting.value) return
  okfExporting.value = true
  try {
    const res: any = await exportOkfBundle()
    const data = res?.data ?? res ?? {}
    downloadText(
      'ontology-export.okf.json',
      JSON.stringify({ okf_version: data.okf_version || '0.2', files: data.files || {} }, null, 2),
      'application/json',
    )
  } catch {
    message.error(t('common.error'))
  } finally {
    okfExporting.value = false
  }
}

async function doOkfImport() {
  const text = okfDocument.value.trim()
  if (!text) return
  let parsed: any
  try {
    parsed = JSON.parse(text)
  } catch {
    message.error(t('ontology.okfInvalidJson'))
    return
  }
  const bundle = parsed?.files && typeof parsed.files === 'object' ? parsed.files : parsed
  if (!bundle || typeof bundle !== 'object' || Array.isArray(bundle)) {
    message.error(t('ontology.okfInvalidJson'))
    return
  }
  okfImporting.value = true
  try {
    const res: any = await importOkfBundle(bundle, !okfDryRun.value)
    okfResult.value = (res?.data ?? res ?? null) as OkfImportResult | null
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : t('ontology.okfLoadFailed'))
  } finally {
    okfImporting.value = false
  }
}

// OC-5：RDF/XML inert 导入预览（上传留档后读摘要；或直接按 sha 查询）
const rdfFile = ref<File | null>(null)
const rdfSha = ref('')
const rdfUploading = ref(false)
const rdfPreviewing = ref(false)
const rdfPreview = ref<RdfImportPreview | null>(null)
const rdfPreviewError = ref('')

const rdfPreviewTruncated = computed(() => Boolean(
  rdfPreview.value?.unsupported_truncated
  || rdfPreview.value?.predicates_truncated
  || rdfPreview.value?.namespaces_truncated
))

function summarizeCounts(counts: Record<string, number> | undefined) {
  const entries = Object.entries(counts ?? {}).filter(([, value]) => Number(value) > 0)
  return entries.length ? entries.map(([key, value]) => `${key}=${value}`).join(', ') : '-'
}

const owlSummary = computed(() => summarizeCounts(rdfPreview.value?.owl))
const shaclSummary = computed(() => summarizeCounts(rdfPreview.value?.shacl))
const predicateSummary = computed(() => {
  const rows = rdfPreview.value?.predicates ?? []
  return rows.length ? rows.slice(0, 5).map((row) => `${row.iri}×${row.count}`).join('; ') : '-'
})
const namespaceSummary = computed(() => {
  const rows = rdfPreview.value?.namespaces ?? []
  return rows.length ? rows.slice(0, 5).map((row) => `${row.namespace}×${row.count}`).join('; ') : '-'
})

function onRdfFileChange(event: Event) {
  const target = event.target as HTMLInputElement | null
  rdfFile.value = target?.files?.[0] ?? null
}

async function readFileText(file: File): Promise<string> {
  if (typeof file.text === 'function') return file.text()
  return await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result ?? ''))
    reader.onerror = () => reject(reader.error ?? new Error('file read failed'))
    reader.readAsText(file)
  })
}

async function lookupPreview(shaOverride?: string) {
  const sha = String(shaOverride ?? rdfSha.value).trim()
  if (!sha) return
  rdfPreviewing.value = true
  rdfPreviewError.value = ''
  rdfPreview.value = null
  try {
    const res: any = await previewOntologyRdfImport(sha)
    rdfPreview.value = res?.data ?? null
    rdfSha.value = sha
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    rdfPreviewError.value = typeof detail === 'string' && detail
      ? detail : t('ontology.rdfPreviewError')
  } finally {
    rdfPreviewing.value = false
  }
}

async function uploadAndPreview() {
  const file = rdfFile.value
  if (!file) return
  rdfUploading.value = true
  rdfPreviewError.value = ''
  try {
    const xml = await readFileText(file)
    const res: any = await uploadOntologyRdfXml(xml)
    const sha = String(res?.data?.artifact_sha256 || res?.data?.sha256 || '')
    if (!sha) {
      rdfPreviewError.value = t('ontology.rdfPreviewError')
      return
    }
    await lookupPreview(sha)
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    rdfPreviewError.value = typeof detail === 'string' && detail
      ? detail : t('ontology.rdfPreviewError')
  } finally {
    rdfUploading.value = false
  }
}

async function doOssieImport() {
  const document = ossieDocument.value.trim()
  if (!document) return
  ossieImporting.value = true
  try {
    const res: any = await importOssieYaml(document, !ossieDryRun.value)
    ossieResult.value = res?.data ?? null
  } catch (e: any) {
    const detail = e?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : t('ontology.ossieLoadFailed'))
  } finally {
    ossieImporting.value = false
  }
}

async function downloadFormat(format: ExportFormat) {
  exportingFormat.value = format.key
  try {
    const text = await format.run()
    downloadText(format.filename, text, format.mime)
  } catch {
    // 403（非管理员）等失败由拦截器记录；这里显式报错不吞
    message.error(t('common.error'))
  } finally {
    exportingFormat.value = ''
  }
}

async function resolveIri() {
  const iri = iriInput.value.trim()
  if (!iri) return
  resolving.value = true
  iriResult.value = null
  iriError.value = false
  try {
    const res = await resolveOntologyIri(iri)
    const payload = res.data as IriResolution | null
    if (payload && payload.kind === 'term' && payload.term_id) {
      iriResult.value = payload
    } else {
      iriError.value = true
    }
  } catch {
    iriError.value = true
  } finally {
    resolving.value = false
  }
}

async function copyIri() {
  if (!iriResult.value) return
  try {
    await navigator.clipboard.writeText(`kbg:${iriResult.value.term_id}`)
    message.success(t('ontology.copied'))
  } catch {
    message.info(`kbg:${iriResult.value.term_id}`)
  }
}

/** W11（P9 拍板②）：admin 真门——页面与路由此前无角色门控，
     仅 exportAdminOnly 文案提示（假门）。补真门与文案语义对齐：
     导出下载与 Ossie 导入按钮非 admin 一律禁用（3.6-2 接线，此前
     computed 定义后零引用）。后端导出/导入端点仍为登录门，补
     require_admin 与本门对齐——移交总控（API 面不在 R5 文件域）。 */
const isAdmin = computed(() => {
  const user = authStore.user as { role?: string } | null | undefined
  return user?.role === 'admin'
})
</script>

<style scoped>
.interop-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
}
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
}
.page-title {
  margin: 0;
  font-size: 20px;
  color: var(--nr-text-primary, inherit);
}
.page-subtitle {
  margin: 4px 0 0;
  color: var(--nr-text-secondary, inherit);
}
.panel + .panel {
  margin-top: 0;
}
.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.panel-title {
  font-weight: 600;
  font-size: 14px;
}
.admin-note {
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.honest-note {
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.format-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
}
.format-card {
  padding: 12px;
  border-radius: 10px;
  border: 1px solid var(--nr-border, rgba(128, 128, 128, 0.25));
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
.format-name {
  font-weight: 600;
}
.format-desc {
  margin: 0;
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.iri-bar {
  display: flex;
  gap: 8px;
}
.iri-input {
  flex: 1;
}
.iri-empty {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.iri-result {
  margin-top: 10px;
}
.detail-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 6px;
}
.detail-row .k {
  min-width: 90px;
  font-size: 12px;
  color: var(--nr-text-secondary, inherit);
}
.detail-row .v {
  font-size: 13px;
  word-break: break-all;
}
.mono {
  font-family: var(--nr-font-mono, monospace);
  font-size: 12px;
}
.ossie-textarea {
  margin-bottom: 10px;
  font-family: var(--nr-font-mono, monospace);
  font-size: 12px;
}
.ossie-actions {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 8px;
}
.ossie-result {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ossie-line {
  margin: 0;
  font-size: 12px;
}
.ossie-preflight {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
}
.ossie-finding {
  word-break: break-all;
}
.rdf-upload-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
}
.rdf-preview-error,
.inline-error {
  margin: 6px 0;
  color: var(--nr-error, #ef4444);
  font-size: 12px;
}
.rdf-preview-result {
  margin-top: 10px;
}
.rdf-preview-list {
  margin: 4px 0 8px;
  padding-left: 18px;
  font-size: 12px;
}
</style>
