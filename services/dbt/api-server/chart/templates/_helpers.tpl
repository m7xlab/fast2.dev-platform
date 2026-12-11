{{/*
Helpers shared across templates.
*/}}

{{- /* Image reference: prefer worker-specific image, fall back to chart-wide. */ -}}
{{- define "dbtapi.image" -}}
{{- if .Values.worker.image.repository -}}
  {{ .Values.worker.image.repository }}:{{ .Values.worker.image.tag | default .Chart.AppVersion }}
{{- else -}}
  {{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}
{{- end -}}

{{- /* Map the legacy numeric warehouse code to the adapter name. */ -}}
{{- define "dbtapi.warehouseName" -}}
{{- if .Values.warehouse -}}
  {{ .Values.warehouse }}
{{- else -}}
  {{- $map := dict "1" "bigquery" "2" "snowflake" "3" "redshift" "4" "fabric" "5" "postgres" "6" "motherduck" -}}
  {{- index $map .Values.warehouseCode | default "" -}}
{{- end -}}
{{- end -}}

{{- /* Common env: everything the dbt api-server needs. */ -}}
{{- define "dbtapi.env" -}}
- name: DBT_API_PROJECT_NAME
  value: {{ .Values.project.name | quote }}
- name: DBT_API_PROJECT_DIR
  value: {{ .Values.project.dir | quote }}
- name: DBT_API_REPO_NAME
  value: {{ .Values.project.repoName | quote }}
- name: GIT_BRANCH
  value: {{ .Values.project.gitBranch | quote }}
- name: DATA_WAREHOUSE_PLATFORM
  value: {{ include "dbtapi.warehouseName" . | quote }}
- name: DBT_API_VALKEY_URL
  value: {{ .Values.valkey.url | quote }}
- name: DBT_API_MANIFEST_PATH
  value: {{ .Values.manifest.path | quote }}
- name: DBT_API_GLOBAL_MAX_CONCURRENCY
  value: {{ .Values.concurrency.globalMax | quote }}
- name: DBT_API_MAX_QUEUE_DEPTH
  value: {{ .Values.concurrency.maxQueueDepth | quote }}
- name: DBT_API_ALLOW_INLINE_PARSE
  value: {{ .Values.manifest.allowInlineParse | quote }}
- name: BASIC_AUTH_USER
  value: {{ .Values.auth.user | quote }}
- name: BASIC_AUTH_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "dbtapi.fullname" . }}-secret
      key: basic-auth-password
      optional: true
- name: GITLINK_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ include "dbtapi.fullname" . }}-secret
      key: gitlink-secret
      optional: true
{{- if .Values.auth.user }}
- name: DBT_API_LOG_LEVEL
  value: INFO
{{- end }}
{{- end -}}

{{- /* Standard image pull secrets */ -}}
{{- define "dbtapi.imagePullSecrets" -}}
{{- if .Values.imagePullSecrets }}
imagePullSecrets:
{{ toYaml .Values.imagePullSecrets | indent 4 }}
{{- end }}
{{- end -}}

{{- /* Common pod securityContext: non-root, no privilege escalation. */ -}}
{{- define "dbtapi.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 8585
runAsGroup: 8585
fsGroup: 8585
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- /* Common container securityContext. */ -}}
{{- define "dbtapi.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{- /* Compute the fullname once, for use across templates. */ -}}
{{- define "dbtapi.fullname" -}}
{{- if .Values.fullnameOverride -}}
  {{ .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else -}}
  {{ .Values.nameOverride | default .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end -}}
{{- end -}}

{{- /* Chart labels, including the standard k8s recommended ones. */ -}}
{{- define "dbtapi.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ include "dbtapi.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: fast2dev
{{- end -}}

{{- /* Just the selector bits, for use in podSelector / matchLabels. */ -}}
{{- define "dbtapi.selectorLabels" -}}
app.kubernetes.io/name: {{ include "dbtapi.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
