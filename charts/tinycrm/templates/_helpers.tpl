{{- define "tinycrm.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "tinycrm.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "tinycrm.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{ include "tinycrm.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "tinycrm.selectorLabels" -}}
app.kubernetes.io/name: {{ include "tinycrm.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
Name of the CloudNativePG Cluster. The operator derives its Services from this,
so the read-write endpoint is <cluster>-rw — that is what DATABASE_URL points at.
*/}}
{{- define "tinycrm.postgresCluster" -}}
{{- printf "%s-postgres" (include "tinycrm.fullname" .) -}}
{{- end -}}

{{- define "tinycrm.postgresHost" -}}
{{- printf "%s-rw" (include "tinycrm.postgresCluster" .) -}}
{{- end -}}

{{/*
Used by both the backend Secret and the migration hook's own Secret. The two
cannot share one object: pre-upgrade hooks run before the release's regular
manifests are applied, so the backend Secret does not exist yet when the hook
starts.
*/}}
{{- define "tinycrm.databaseUrl" -}}
{{- printf "postgresql+asyncpg://%s:%s@%s:5432/%s" .Values.postgres.username .Values.postgres.password (include "tinycrm.postgresHost" .) .Values.postgres.database -}}
{{- end -}}

{{/*
Redis holds only rate-limit counters, but no other pod in the cluster should
read or reset them. The password is derived from the JWT secret, so there is no
further secret to manage; hex, so it needs no escaping in the URL.
*/}}
{{- define "tinycrm.redisPassword" -}}
{{- $jwt := required "backend.jwtSecret is required — generate one with `openssl rand -hex 32`" .Values.backend.jwtSecret -}}
{{- printf "tinycrm-redis:%s" $jwt | sha256sum -}}
{{- end -}}

{{- define "tinycrm.redisUrl" -}}
{{- printf "redis://:%s@%s-redis:6379/0" (include "tinycrm.redisPassword" .) (include "tinycrm.fullname" .) -}}
{{- end -}}

{{/*
Full image reference for one of the application images. The tag has no default:
an unset tag fails the render instead of silently pulling whatever a floating
tag happens to point at. Call with (list "backend" .Values.backend.image).
*/}}
{{- define "tinycrm.image" -}}
{{- $name := index . 0 -}}
{{- $image := index . 1 -}}
{{- $tag := required (printf "%s.image.tag is required — set it to a promoted tag such as sha-<short>" $name) $image.tag -}}
{{- printf "%s:%s" $image.repository $tag -}}
{{- end -}}

{{/*
Pod spec field topologySpreadConstraints for a Deployment with more than one
replica (empty otherwise or when highAvailability.topologySpread.enabled is
false). Arguments: dict "root" <root context> "component" <component label>
"replicas" <replica count>.
*/}}
{{- define "tinycrm.topologySpread" -}}
{{- $root := .root -}}
{{- $ts := $root.Values.highAvailability.topologySpread -}}
{{- if and $ts.enabled (gt (int .replicas) 1) }}
topologySpreadConstraints:
  - topologyKey: {{ $ts.topologyKey }}
    maxSkew: {{ $ts.maxSkew }}
    whenUnsatisfiable: {{ $ts.whenUnsatisfiable }}
    labelSelector:
      matchLabels:
        {{- include "tinycrm.selectorLabels" $root | nindent 8 }}
        app.kubernetes.io/component: {{ .component }}
    {{- with $ts.matchLabelKeys }}
    matchLabelKeys:
      {{- toYaml . | nindent 6 }}
    {{- end }}
{{- end }}
{{- end -}}

{{/*
PodDisruptionBudget document for a Deployment with more than one replica
(empty otherwise or when highAvailability.podDisruptionBudget.enabled is
false). A single replica gets none: maxUnavailable 1 would protect nothing.
Arguments: as tinycrm.topologySpread.
*/}}
{{- define "tinycrm.pdb" -}}
{{- $root := .root -}}
{{- $pdb := $root.Values.highAvailability.podDisruptionBudget -}}
{{- if and $pdb.enabled (gt (int .replicas) 1) }}
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ include "tinycrm.fullname" $root }}-{{ .component }}
  labels:
    {{- include "tinycrm.labels" $root | nindent 4 }}
    app.kubernetes.io/component: {{ .component }}
spec:
  maxUnavailable: {{ $pdb.maxUnavailable }}
  {{- with $pdb.unhealthyPodEvictionPolicy }}
  unhealthyPodEvictionPolicy: {{ . }}
  {{- end }}
  selector:
    matchLabels:
      {{- include "tinycrm.selectorLabels" $root | nindent 6 }}
      app.kubernetes.io/component: {{ .component }}
{{- end }}
{{- end -}}

{{/*
NetworkPolicy peer: the pods of one component of this release. Arguments: dict
"root" <root context> "component" <component label>.
*/}}
{{- define "tinycrm.networkPeer" -}}
- podSelector:
    matchLabels:
      {{- include "tinycrm.selectorLabels" .root | nindent 6 }}
      app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/*
NetworkPolicy egress rules the backend and the worker share: cluster DNS,
Postgres and the public internet. Private, shared and link-local ranges are left
out, so no other in-cluster service is reachable, unless
backend.research.allowPrivateHosts asks for a private LLM. No port limit on the
public rule: a user's LLM URL may name any https port (app/research_client.py).
*/}}
{{- define "tinycrm.appEgress" -}}
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: kube-system
      podSelector:
        matchLabels:
          k8s-app: kube-dns
  ports:
    - protocol: UDP
      port: 53
    - protocol: TCP
      port: 53
- to:
    - podSelector:
        matchLabels:
          cnpg.io/cluster: {{ include "tinycrm.postgresCluster" . }}
  ports:
    - protocol: TCP
      port: 5432
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        {{- if not .Values.backend.research.allowPrivateHosts }}
        except:
          - 10.0.0.0/8
          - 172.16.0.0/12
          - 192.168.0.0/16
          - 100.64.0.0/10
          - 169.254.0.0/16
        {{- end }}
  ports:
    - protocol: TCP
{{- end -}}

{{/*
The ServiceAccount fields of a pod spec; no application pod needs the Kubernetes
API. automountServiceAccountToken is set on the pod as well as on the account,
because the pod field takes precedence over the account's.
Call with the account name.
*/}}
{{- define "tinycrm.podServiceAccount" -}}
serviceAccountName: {{ . }}
automountServiceAccountToken: false
{{- end -}}
