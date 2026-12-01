{{- define "seatunnel.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "seatunnel.image" -}}
{{- .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion -}}
{{- end -}}

{{- define "seatunnel.common.labels" -}}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: seatunnel
{{- end -}}

{{- define "seatunnel.master.selector" -}}
app.kubernetes.io/name: {{ include "seatunnel.fullname" . }}-master
app.kubernetes.io/component: master
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "seatunnel.worker.selector" -}}
app.kubernetes.io/name: {{ include "seatunnel.fullname" . }}-worker
app.kubernetes.io/component: worker
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "seatunnel.cluster.selector" -}}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: seatunnel
{{- end -}}

{{- define "seatunnel.s3.properties" -}}
storage.type: s3
s3.bucket: s3a://{{ .Values.storage.s3.bucket }}
fs.defaultFS: s3a://{{ .Values.storage.s3.bucket }}
fs.s3a.endpoint: {{ .Values.storage.s3.endpoint | quote }}
fs.s3a.path.style.access: {{ .Values.storage.s3.pathStyleAccess }}
fs.s3a.connection.ssl.enabled: {{ .Values.storage.s3.sslEnabled }}
fs.s3a.aws.credentials.provider: com.amazonaws.auth.EnvironmentVariableCredentialsProvider
{{- end -}}

{{- define "seatunnel.pod.env" -}}
{{- with .Values.env }}
{{ toYaml . }}
{{- end }}
{{- if and .Values.rest.basicAuth.enabled .Values.rest.basicAuth.existingSecret }}
- name: SEATUNNEL_REST_USER
  valueFrom:
    secretKeyRef:
      name: {{ .Values.rest.basicAuth.existingSecret }}
      key: {{ .Values.rest.basicAuth.usernameKey }}
- name: SEATUNNEL_REST_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.rest.basicAuth.existingSecret }}
      key: {{ .Values.rest.basicAuth.passwordKey }}
{{- end }}
{{- if and .Values.storage.s3.enabled .Values.storage.s3.existingSecret }}
- name: AWS_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef:
      name: {{ .Values.storage.s3.existingSecret }}
      key: {{ .Values.storage.s3.accessKeyKey }}
- name: AWS_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.storage.s3.existingSecret }}
      key: {{ .Values.storage.s3.secretKeyKey }}
{{- end }}
{{- end -}}
