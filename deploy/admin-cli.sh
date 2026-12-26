#!/usr/bin/env bash
# Runs `python -m app.cli` in a one-off pod instead of inside the running
# backend, whose memory limit has no room for a second Python process.
#
#   deploy/admin-cli.sh <namespace> <cli args...>
#   deploy/admin-cli.sh tinycrm create-user you@example.com --set-password
#   deploy/admin-cli.sh tinycrm-staging ping-worker
#
# The pod takes image, env, secrets and volumes from the backend Deployment at
# run time, so it cannot drift from the chart. It is deleted afterwards, and the
# script exits with the CLI's exit code. Needs kubectl and jq; the cluster is
# whatever kubectl's current context points at.
#
#   ADMIN_CLI_RELEASE=tinycrm   Helm release; the Deployment is <release>-backend
#   ADMIN_CLI_MEMORY=512Mi      memory limit of the pod
#   ADMIN_CLI_DRY_RUN=1         print the pod spec and create nothing
set -euo pipefail

: "${ADMIN_CLI_RELEASE:=tinycrm}"
: "${ADMIN_CLI_MEMORY:=512Mi}"
: "${ADMIN_CLI_DRY_RUN:=}"

usage() {
  cat <<'EOF'
usage: deploy/admin-cli.sh <namespace> <cli args...>

  deploy/admin-cli.sh tinycrm create-user you@example.com --name "You"
  deploy/admin-cli.sh tinycrm-staging --help

environment: ADMIN_CLI_RELEASE (tinycrm), ADMIN_CLI_MEMORY (512Mi), ADMIN_CLI_DRY_RUN
EOF
}

fail() { printf 'admin-cli: %s\n' "$1" >&2; exit 1; }

case "${1:-}" in
  -h | --help) usage; exit 0 ;;
esac
if [ $# -lt 2 ]; then
  usage >&2
  exit 2
fi
ns=$1
shift

for tool in kubectl jq; do
  command -v "$tool" > /dev/null || fail "$tool is not installed"
done

deployment="$ADMIN_CLI_RELEASE-backend"
deploy_json=$(kubectl -n "$ns" get deploy "$deployment" -o json) \
  || fail "cannot read deployment $deployment in namespace $ns"

# A terminal gets a TTY, so a password prompt hides its input. Piped input must
# not: the CLI then reads one line from stdin.
tty=false
if [ -t 0 ]; then tty=true; fi

# The component label is deliberately admin-cli, not backend, so the backend
# Service never sends traffic here. The NetworkPolicies select on name, instance
# and component: without all three the pod reaches neither Postgres nor Redis.
# Name and instance are the Deployment's own, so they follow nameOverride.
# $ARGS.positional keeps every CLI argument intact, and $ is doubled because Kubernetes would otherwise expand
# $(VAR) in args.
overrides=$(jq --arg mem "$ADMIN_CLI_MEMORY" --argjson tty "$tty" '
  def compact: with_entries(select(.value != null));
  .spec.template.spec as $pod
  | ($pod.containers[] | select(.name == "backend")) as $backend
  | .spec.template.metadata.labels as $labels
  | {
      apiVersion: "v1",
      kind: "Pod",
      metadata: {labels: {
        "app.kubernetes.io/name": $labels["app.kubernetes.io/name"],
        "app.kubernetes.io/instance": $labels["app.kubernetes.io/instance"],
        "app.kubernetes.io/component": "admin-cli"
      }},
      spec: ({
        restartPolicy: "Never",
        securityContext: $pod.securityContext,
        priorityClassName: $pod.priorityClassName,
        serviceAccountName: $pod.serviceAccountName,
        automountServiceAccountToken: $pod.automountServiceAccountToken,
        imagePullSecrets: $pod.imagePullSecrets,
        volumes: $pod.volumes,
        containers: [({
          name: "admin-cli",
          image: $backend.image,
          imagePullPolicy: $backend.imagePullPolicy,
          securityContext: $backend.securityContext,
          env: $backend.env,
          envFrom: $backend.envFrom,
          volumeMounts: $backend.volumeMounts,
          command: ["python", "-m", "app.cli"],
          args: ($ARGS.positional | map(gsub("\\$"; "$$"))),
          stdin: true,
          stdinOnce: true,
          tty: $tty,
          resources: {
            requests: {cpu: "50m", memory: "128Mi"},
            limits: {memory: $mem}
          }
        } | compact)]
      } | compact)
    }
' --args -- "$@" <<< "$deploy_json")

image=$(jq -r '.spec.containers[0].image // empty' <<< "$overrides")
[ -n "$image" ] || fail "deployment $deployment has no container named backend"

if [ -n "$ADMIN_CLI_DRY_RUN" ]; then
  printf '%s\n' "$overrides"
  exit 0
fi

name="tinycrm-admin-cli-$(date +%s)-$RANDOM"

# --rm already deletes the pod; this covers an interrupted or failed attach.
cleanup() {
  kubectl -n "$ns" delete pod "$name" --ignore-not-found --wait=false > /dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

tty_flag=()
if [ "$tty" = true ]; then tty_flag=(--tty); fi

# A JSON merge patch (the default) replaces the generated container list with
# the one above.
kubectl -n "$ns" run "$name" \
  --image="$image" \
  --restart=Never \
  --rm --stdin "${tty_flag[@]}" \
  --quiet \
  --pod-running-timeout=2m \
  --override-type=merge \
  --overrides="$overrides"
