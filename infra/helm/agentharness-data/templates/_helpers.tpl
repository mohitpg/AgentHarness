{{/* Labels on every object in the chart. Objects of one service add its
     selectorLabels too. */}}
{{- define "agentharness-data.labels" -}}
app.kubernetes.io/part-of: agentharness
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{/* Selector labels for one service. Call with (dict "root" $ "name" "redis"). */}}
{{- define "agentharness-data.selectorLabels" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/name: {{ .name }}
{{- end }}

{{/* One ReadWriteOnce volumeClaimTemplate named "data". Call with a storage
     block ({size, storageClass}). */}}
{{- define "agentharness-data.volumeClaim" -}}
- metadata:
    name: data
  spec:
    accessModes: ["ReadWriteOnce"]
    {{- with .storageClass }}
    storageClassName: {{ . }}
    {{- end }}
    resources:
      requests:
        storage: {{ .size }}
{{- end }}
