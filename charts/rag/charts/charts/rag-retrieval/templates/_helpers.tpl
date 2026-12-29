{{- define "rag-retrieval.fullname" -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- define "rag-retrieval.labels" -}}
app.kubernetes.io/name: retrieval
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
{{- end -}}
{{- define "rag-retrieval.credentialsSecretName" -}}
{{- .Values.credentials.secretName | default "rag-groq-credentials" -}}
{{- end -}}
