{{- define "data-mcp-hub.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "data-mcp-hub.labels" -}}
app.kubernetes.io/part-of: data-mcp-hub
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "data-mcp-hub.gatewayConfig" -}}
{{ toYaml .Values.gateway.config }}
{{- end -}}
