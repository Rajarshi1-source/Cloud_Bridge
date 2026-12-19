{{- /* Traefik reads this file through its own templates: the two env lines below are Traefik's, not Helm's. */ -}}
{{- define "platform-addons.promQueryConfig" -}}
{{- $edge := .Values.observability.remoteWrite -}}
http:
  routers:
    query:
      rule: Path(`/api/v1/query`)
      middlewares: [access]
      service: central
  middlewares:
    access:
      headers:
        customRequestHeaders:
          CF-Access-Client-Id: {{ "{{ env \"CLIENT_ID\" | quote }}" }}
          CF-Access-Client-Secret: {{ "{{ env \"CLIENT_SECRET\" | quote }}" }}
  services:
    central:
      loadBalancer:
        passHostHeader: false
        serversTransport: edge
        servers:
          - url: https://prom.{{ .Values.domain }}{{ with $edge.edgePort }}:{{ . }}{{ end }}
  serversTransports:
    edge:
      forwardingTimeouts: { dialTimeout: 5s, responseHeaderTimeout: 20s }
      {{- if $edge.caFile }}
      rootCAs: [/etc/prom-reader/ca.crt]
      {{- end }}
{{- end }}
