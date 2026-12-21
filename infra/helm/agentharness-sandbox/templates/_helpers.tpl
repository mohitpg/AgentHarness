{{- define "agentharness-sandbox.labels" -}}
app.kubernetes.io/part-of: agentharness
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{- define "agentharness-sandbox.appNamespace" -}}
{{- required "appNamespace is required, e.g. --set appNamespace=agentharness-dev" .Values.appNamespace -}}
{{- end }}

{{/* A NetworkPolicy peer: one app-chart component. Call with
     (dict "root" $ "name" "api"). */}}
{{- define "agentharness-sandbox.appPeer" -}}
- namespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: {{ include "agentharness-sandbox.appNamespace" .root }}
  podSelector:
    matchLabels:
      app.kubernetes.io/name: {{ .name }}
{{- end }}
