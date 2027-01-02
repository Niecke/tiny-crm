# Deploying tinyCRM

Merges to `main` reach staging, release tags reach production, both through
Flux. Nothing pushes: the cluster pulls, so no GitHub workflow holds cluster
credentials and the k3s API stays unpublished.

```
merge to main
  ├─ promote.yml           retags the tested image digest, signs it (cosign
  │                        keyless), commits sha-<short> into
  │                        deploy/flux/staging/helmrelease.yaml
  └─ source-controller     fetches the commit
       ├─ kustomize-ctrl   applies deploy/flux/ — so the committed tag
       │                   actually reaches the HelmRelease objects
       └─ helm-controller  re-renders charts/tinycrm, upgrades staging

merge the release-please pull request → tag vX.Y.Z
  └─ release.yml           retags sha-<short> as X.Y.Z, X.Y, X, stable,
                           pushes charts/tinycrm as the OCI chart X.Y.Z,
                           signs both and attests the SBOMs (cosign keyless),
                           commits X.Y.Z into deploy/flux/prod/ — images in
                           helmrelease.yaml, chart in ocirepository.yaml
```

Two environments on the one k3s node, one HelmRelease each:

| | Namespace | Host | Chart from | Image tag written by |
|---|---|---|---|---|
| `deploy/flux/staging/` | `tinycrm-staging` | `crm-staging.niecke-it.de` | `charts/tinycrm` on `main` | `promote.yml`, every merge |
| `deploy/flux/prod/` | `tinycrm` | `crm.niecke-it.de` | `oci://ghcr.io/niecke/tiny-crm/charts/tinycrm`, pinned to the release | `release.yml`, every `vX.Y.Z` tag |

`deploy/flux/base/` holds the shared GitRepository and the Flux Kustomization.
The entry point stays `deploy/flux/kustomization.yaml`, the path that
Kustomization reads.

The kustomize step is not optional. A HelmRelease is a cluster object; editing
its manifest in git changes nothing until something applies it. Without that
controller the images get tagged, the sha lands in git, and the cluster silently
keeps running the previous release.

Staging redeploys on two kinds of commit on `main`:

- a chart change under `charts/tinycrm/` — picked up because the staging
  HelmRelease sets `reconcileStrategy: Revision`, so Flux keys off the git
  commit rather than `Chart.yaml`'s version
- a new image — `promote.yml` writes `sha-<short>` into the staging HelmRelease

Production redeploys only on `release.yml`'s `Deploy X.Y.Z to production`
commit, which moves the chart and the images together. A chart change on
`main` reaches production with the next release, never before.

## Releasing

release-please keeps a `chore(main): release X.Y.Z` pull request open against
`main`, collecting the conventional commits since the last tag. Merging it is
the production decision:

1. CI builds and tests the release pull request like any other — its images
   report the plain `vX.Y.Z`.
2. The merge runs `promote.yml` (images tagged `sha-<short>`, staging moves) and
   release-please, which tags `vX.Y.Z` and publishes the GitHub Release.
3. The tag runs `release.yml`. It waits for `sha-<short>` on all three images
   and fails if they never appear — it never builds. Then it tags that digest
   `X.Y.Z`, `X.Y`, `X` and `stable`, packages `charts/tinycrm` as the tag has
   it and pushes it to `oci://ghcr.io/niecke/tiny-crm/charts` (failing if
   `Chart.yaml` is not at `X.Y.Z`), signs every digest with cosign (keyless,
   GitHub OIDC) and attaches a signed syft SPDX SBOM to each image, commits
   `Deploy X.Y.Z to production`, and appends the image and chart digests and
   the `cosign verify` commands to the GitHub Release notes. The SBOMs are not
   uploaded as Release assets — immutable releases refuse uploads once a Release
   is published — so they are read back from GHCR with
   `cosign verify-attestation`.

Every image also carries SLSA provenance (`mode=max`) from its build on the
pull request; the retags copy it along with the digest. It records the build
args, so a build arg must never carry a secret.

`stable`, `X`, `X.Y` and production only move forward: a tag older than the
newest release gets its `X.Y.Z` and nothing else.

### Rolling back

```bash
# flips production's images and chart back to the previous release
git revert <Deploy X.Y.Z to production commit>   # through a pull request
```

Or edit the image tags in `deploy/flux/prod/helmrelease.yaml` and the chart tag
in `deploy/flux/prod/ocirepository.yaml` directly — keep all four on the same
release — then `flux -n tinycrm reconcile helmrelease tinycrm --with-source`. To freeze the
cluster where it stands: `flux -n tinycrm suspend helmrelease tinycrm`.

> [!WARNING]
> Migrations do not roll back with the image. Every Alembic migration has to
> work with release N−1: add and backfill in one release, stop writing the old
> column in the next, drop it in a third.

**Before rolling back past the release with mail evaluation** (#549): switch it
off and delete its proposals, or the previous release's Approvals page fails on
`source = "mail-ai"`:

```sql
DELETE FROM agent_proposals WHERE source = 'mail-ai';
```

**Rolling back past the release with AI usage** (#701): the mail evaluation cap
of the previous release does not see what was spent since the upgrade, so it can
let up to one cap more through in that month.

**Before rolling back past the release with project proposals** (#703): delete
them, or the previous release's Approvals page fails on
`entity_type = 'project'`:

```sql
DELETE FROM agent_proposals WHERE entity_type = 'project';
```

## One-time cluster setup

Flux, with only the two controllers this needs. The image automation
controllers are deliberately absent: `promote.yml` already decides which digest
is deployable, and a scanner picking up tags it never blessed would undo the
promote-by-digest guarantee.

```bash
flux install --components=source-controller,helm-controller,kustomize-controller
kubectl create namespace tinycrm
```

The credentials Secret `tinycrm-values` is in git only encrypted, in
Niecke/infrastructure. That repository's Flux sync applies it once the namespace
exists; `flux install` above does not set that sync up (its
`docs/talos-runbook.md`, section 13). The Secret carries the same YAML a local
`values-secrets.yaml` would — `postgres.password`, `s3.accessKey`,
`s3.secretKey` and `backend.jwtSecret` at least — and Flux merges it underneath
the HelmRelease's inline values. The S3 key is the `tinycrm-backend` key from
the Hetzner Cloud Console (infrastructure repo, MANUAL-STEPS.md §9).

To change it, see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values).
A file that has to be created from scratch is covered in runbook section 22.2.

Then point Flux at the repo:

```bash
# -k, not -f: kustomization.yaml is a kustomize build file, not a cluster
# resource, and `apply -f` would try to POST it to the API.
kubectl apply -k deploy/flux/
flux -n tinycrm get kustomization tinycrm-flux
flux -n tinycrm get helmrelease tinycrm
```

That `kubectl apply` is a bootstrap, run once. From then on the Kustomization
manages all three objects — including itself and the GitRepository — so later
changes go through git rather than through `kubectl`.

Which also means hand-patching the GitRepository's branch stops sticking: the
next reconcile restores whatever git says. To work off a branch, suspend first:

```bash
flux -n tinycrm suspend kustomization tinycrm-flux
kubectl -n tinycrm patch gitrepository tinycrm --type=merge \
  -p '{"spec":{"ref":{"branch":"some-branch"}}}'
# ... and when done
flux -n tinycrm resume kustomization tinycrm-flux
```

## Staging setup

Flux creates the `tinycrm-staging` namespace and the `tinycrm-staging`
PriorityClass itself. Three things it cannot create have to be there before or
right after the first merge — the HelmRelease reports not-ready until they
exist. The credentials Secret comes from Niecke/infrastructure; the bucket and
basic auth are set up by hand:

1. **Object storage.** A bucket `niecke-tinycrm-documents-staging` with
   versioning on, in a **separate Hetzner project** — a Hetzner key reaches every
   bucket in its project. Create that project's key the same way as production's
   (infrastructure repo, MANUAL-STEPS.md §9).
2. **The credentials Secret**, same shape as production's, all values its own.
   It is the SOPS file for staging in Niecke/infrastructure, applied by that
   repository's Flux; the S3 key is the one from the staging Hetzner project.
   See [Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values).

3. **Basic auth** for the frontend. htpasswd lines under the key `users`:

   ```bash
   # htpasswd is in httpd-tools (Fedora) / apache2-utils (Debian)
   PW="$(openssl rand -base64 18)"; echo "staging password: $PW"
   kubectl -n tinycrm-staging create secret generic tinycrm-staging-basic-auth \
     --from-literal=users="$(htpasswd -nbB staging "$PW" | head -1)" \
     --dry-run=client -o yaml | kubectl apply -f -
   unset PW
   ```

   The Secret holds only the bcrypt hash, so put the printed password in the
   password manager — it cannot be read back. Re-running the block replaces it.
   The user name is `staging`.

   Until this Secret exists, Traefik cannot load the basic-auth middleware and
   drops the frontend route: `/` answers 404 while `/api/health` still works.

   Only the frontend sits behind it. `/api` keeps its own JWT auth — both use
   the `Authorization` header, so basic auth on the API would reject every
   logged-in request.

The staging stack has no backup and sends no briefing (`briefing.enabled:
false`), runs at a negative
priority so the kubelet evicts it before production, and is sized to about
370 Mi of real memory, the worker's 115 Mi included. Its first admin comes from `create-user`
exactly as in production, with `deploy/admin-cli.sh tinycrm-staging …` (see
[Running admin CLI commands](#running-admin-cli-commands)).

### The frontend image

The `frontend` image is the React client, built from `frontend-next/` (#122).
It kept the name of the Flutter client it replaced, whose code is gone from the
repository (#264). Every release tag is a React build; only `sha-` tags
promoted before the cutover are still Flutter builds, and nothing can rebuild
them. The React image redirects the preview's old `/next/…` URLs to the same
page at the root.

## Repository settings this depends on

`promote.yml` pushes a commit to `main`, which the `protect_main` ruleset only
allows for deploy keys. The push therefore goes over SSH with the `DEPLOY_KEY`
secret — a write deploy key on this repository. Without it the promote job fails
at the push step, images are tagged but the deployed sha never moves, and
staging silently keeps running the previous build.

`release.yml` pushes its `Deploy X.Y.Z to production` commit the same way.

The chart package `tiny-crm/charts/tinycrm` on GHCR must be **public**: the
production `OCIRepository` pulls it anonymously, like the kubelet pulls the
images. GHCR creates a package private on its first push, and there is no API
to change that — after the first release, set it under the package's settings,
*Change visibility*. Until then the `OCIRepository` reports an authentication
error and production stays on the release it already runs.

Unlike a `GITHUB_TOKEN` push, a deploy-key push does trigger workflows. promote
skips both kinds of `Deploy …` commit with a job-level `if:`.

The tag that starts `release.yml` must come from `RELEASE_PLEASE_TOKEN`, not
`GITHUB_TOKEN` — GitHub starts no workflows for a tag pushed with the latter.

## Image signature policy

On the Talos cluster, Kyverno checks that tinyCRM's own images
(`ghcr.io/niecke/tiny-crm/*`) are cosign-signed by the workflow that is meant to
deploy them, and that the CloudNativePG images were signed by the cloudnative-pg
project (#502). The k3s VM checks nothing.

| Policy (`deploy/flux/policy/`) | Namespace | Applied by | Signer it accepts |
|---|---|---|---|
| `tinycrm-verify-images` (`prod/`) | `tinycrm` | `tinycrm-prod-talos` | `release.yml` on a `vX.Y.Z` tag |
| `tinycrm-staging-verify-images` (`staging/`) | `tinycrm-staging` | `tinycrm-staging-talos` | `promote.yml` on `main` |
| `tinycrm-verify-cnpg-postgres` (`prod/verify-cnpg-images.yaml`) | `tinycrm` | `tinycrm-prod-talos` | `cloudnative-pg/postgres-containers`, `bake_targets.yml` on `main` |
| `tinycrm-verify-cnpg-operator` (`prod/verify-cnpg-images.yaml`) | `tinycrm` | `tinycrm-prod-talos` | `cloudnative-pg/cloudnative-pg`, `release-publish.yml` on a `vX.Y.Z` tag |
| `tinycrm-staging-verify-cnpg-postgres` (`staging/verify-cnpg-images.yaml`) | `tinycrm-staging` | `tinycrm-staging-talos` | same as production |
| `tinycrm-staging-verify-cnpg-operator` (`staging/verify-cnpg-images.yaml`) | `tinycrm-staging` | `tinycrm-staging-talos` | same as production |

All are `ImageValidatingPolicy` objects (Kyverno 1.20 no longer runs
`ClusterPolicy`) and check Pods only, so helm-controller sees no drift. All
refuse a Pod that fails the check (`validationActions: [Deny]`). A Pod is
checked when it is created, and on an update that changes an image, including a
container added by `kubectl debug`.

What happens when the check cannot run:

- **Kyverno is down, or does not answer within 30 s:** Pods are admitted
  unchecked (`failurePolicy: Ignore`). If it stays down, the
  `KyvernoAdmissionDown` alert fires.
- **Kyverno is up, but GHCR or Sigstore returns an error:** new Pods are
  **refused**, despite `failurePolicy: Ignore`. That covers deploys, the
  migration Job, the CronJobs and a database Pod that has to be recreated.
  While GHCR is unreachable, that is every new Pod with a tinyCRM tag, because
  the tag is resolved each time. Kyverno caches a passed check for an hour, in
  memory only, and only for a reference with a digest. Running Pods are not
  affected. Retry once the service is back; if a release has used up its
  retries, see "Break glass".

> [!IMPORTANT]
> Kyverno is installed by Niecke/infrastructure (#327) and must be on the
> cluster first. Without its CRDs, both Talos Kustomizations fail to apply, and
> releases and staging promotions stop reaching the cluster.

### Third-party images

| Image | Source | Pinning | Signed by publisher |
|---|---|---|---|
| `ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie` | `charts/tinycrm/values.yaml`, container `postgres` of the CNPG Pod | tag and digest; Renovate updates both | yes, cosign keyless |
| `ghcr.io/cloudnative-pg/cloudnative-pg:1.31.0` | not in this chart: the operator adds it as init container `bootstrap-controller`; version set in Niecke/infrastructure (`terraform/talos-addons/cnpg.tf`) | tag only | yes, cosign keyless |
| `docker.io/library/redis:8.12.2-alpine` | `charts/tinycrm/values.yaml`, container `redis` of the `redis` Deployment (rate-limit counters) | tag and digest; Renovate updates both | not checked here |
| `quay.io/jetstack/cert-manager-acmesolver` | k3s VM only: short-lived HTTP-01 solver Pods (Talos uses DNS-01) | set by the cert-manager install | yes, cosign with a fixed key; not checked here |

Every other image in the chart is our own (`backend`, `frontend`, `backup`).
Changing `postgres.image` makes CNPG recreate the database Pod, a short outage
with `instances: 1`: merge Renovate updates of it when a restart is acceptable.
`flux-render` in CI fails if this image or `redis.image` has no digest.

**Accepted risks.**

- The operator image is pinned by tag in Niecke/infrastructure, not by digest.
  Only its signature is checked here.
- The acmesolver image on the VM is neither pinned nor checked, and nothing is
  checked on the VM at all.
- The Postgres policy names the exact workflow. If CNPG renames it, new
  database Pods are refused until the policy follows. Check the reports, or run
  `cosign verify` (below), before merging a Postgres or operator update.
- While Kyverno is down or slower than 30 s, unsigned images are admitted.

**Results.** A refused Pod shows up as an event on the object that tried to
create it (ReplicaSet, Job or CNPG Cluster), and a release that fails because of
it in the HelmRelease's events:

```bash
kubectl -n tinycrm get events                                 # names the policy
flux -n tinycrm events --for HelmRelease/tinycrm
```

Policy reports come from the background scan only (hourly by default), because
Kyverno writes no admission report for a `Deny` policy:

```bash
kubectl -n tinycrm get policyreport          # column FAIL
kubectl -n tinycrm get policyreport -o yaml  # names the policy and the image
```

**Checking the CloudNativePG images by hand:**

```bash
cosign verify ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie@sha256:<digest> \
  --certificate-identity https://github.com/cloudnative-pg/postgres-containers/.github/workflows/bake_targets.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

cosign verify ghcr.io/cloudnative-pg/cloudnative-pg:1.31.0 \
  --certificate-identity-regexp '^https://github\.com/cloudnative-pg/cloudnative-pg/\.github/workflows/release-publish\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

**Checking our own image by hand.** For production:

```bash
cosign verify ghcr.io/niecke/tiny-crm/backend:X.Y.Z \
  --certificate-identity-regexp '^https://github\.com/Niecke/tiny-crm/\.github/workflows/release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

For staging, with the `sha-<short>` tag:

```bash
cosign verify ghcr.io/niecke/tiny-crm/backend:sha-<short> \
  --certificate-identity https://github.com/Niecke/tiny-crm/.github/workflows/promote.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

The policies themselves can be tried against any Pod manifest without a cluster,
with the [Kyverno CLI](https://kyverno.io/docs/kyverno-cli/): `kyverno apply
deploy/flux/policy/prod/verify-images.yaml --resource pod.yaml --registry -f
values.yaml`, where `values.yaml` is a `cli.kyverno.io/v1alpha1` `Values` file
that gives the namespace its `kubernetes.io/metadata.name` label.

**Enforcement** (since #632). `failurePolicy` stays `Ignore`: `Fail` would have
no effect, because Niecke/infrastructure sets `forceFailurePolicyIgnore` for
Kyverno's webhooks and runs one replica. Our own images are pinned to the digest
that was checked (`mutateDigest: true`), so the kubelet cannot pull something
else under the same tag later. The CloudNativePG images are not rewritten: the
Postgres image already has a digest, and the operator builds and compares its
own Pods. `flux-render` in CI fails if a policy is not `[Deny]`, if its match
conditions are anything but the one `images-set-or-changed` expression, or if
`mutateDigest` changes on any policy.

**Rolling back under `Deny`.** Images from before signing carry no signature and
are refused; the first signed release is the oldest rollback target. They are
not re-signed. In staging the same holds for `sha-<short>` tags promoted before
`promote.yml` signed.

**Break glass.** If the policy refuses Pods that have to run:

- The lasting way: a pull request that sets `validationActions` back to
  `[Audit]`. It has to change the `Deny` check of `flux-render` in
  `.github/workflows/ci.yml` too. It reaches the cluster without any tinyCRM Pod
  starting.
- The immediate way: stop Flux from restoring the policy, then delete it.

  ```bash
  flux -n tinycrm suspend kustomization tinycrm-prod-talos   # staging: tinycrm-staging-talos
  kubectl delete imagevalidatingpolicy tinycrm-verify-images # staging: tinycrm-staging-verify-images
  # CloudNativePG: tinycrm-verify-cnpg-postgres, tinycrm-verify-cnpg-operator
  # (staging: tinycrm-staging-verify-cnpg-postgres, ...-operator)
  # ... fix the cause, then let Flux recreate the policy
  flux -n tinycrm resume kustomization tinycrm-prod-talos
  ```

  While suspended, releases do not reach the cluster either.
- After the policy is relaxed or deleted, a HelmRelease that has used up its
  retries does not try again by itself:

  ```bash
  flux -n tinycrm reconcile helmrelease tinycrm --reset --force  # staging: -n tinycrm-staging
  ```
- If Kyverno itself is the problem, it is operated from Niecke/infrastructure:
  see its runbook.

## Service accounts

No application pod needs the Kubernetes API, so none gets a token:
`automountServiceAccountToken: false` is set on the accounts and on every pod
spec, and the chart has no Role or RoleBinding.

- `tinycrm`: backend, frontend, worker, backup and Google sync.
- `tinycrm-migrate`: the migration Job. It is a hook of its own, because a
  pre-upgrade hook runs before the release's regular manifests are applied.

The database pods are the exception: CloudNativePG creates their account and
they talk to the API.

`tinycrm` carries `helm.sh/resource-policy: keep`, so that a rollback to a
release without it cannot delete an account a Deployment still names.
`helm uninstall` therefore leaves this one account, without any rights, behind.

A new workload has to use one of these accounts and raise the counts in the
"Helm chart" check (`.github/workflows/ci.yml`).

## Network policies

The chart ships four NetworkPolicies (`templates/networkpolicy.yaml`,
`networkPolicy` in `values.yaml`).

| Pods | Accept connections from | May connect to |
|---|---|---|
| backend | 8000: Traefik (`networkPolicy.ingressNamespace`); nobody with `ingress.enabled: false` | cluster DNS, Postgres, Redis, public IPv4 addresses |
| worker | nobody | cluster DNS, Postgres, public IPv4 addresses, Paperless when `backend.paperless.apiUrl` is set |
| Redis | 6379: backend, admin CLI | nothing |
| Postgres | 5432: backend, worker, migrate, Google sync, backup, admin CLI; 5432 and 8000: its own cluster and the CNPG operator; 9187: the monitoring namespace | not restricted |

The frontend, backup, Google sync, migrate and admin CLI pods have no policy of
their own. `backend.research.allowPrivateHosts: true` also lets the backend and
the worker open any private IPv4 address over TCP.

**The policies do nothing until the cluster enforces them.** Flannel on its own
does not.

A new workload that uses the database or Redis needs a peer entry in the
template, and in the lists of the "Helm chart" check
(`.github/workflows/ci.yml`).

On k3s the bundled Traefik runs in `kube-system`, so `deploy/flux/staging/` and
`deploy/flux/prod/` set `networkPolicy.ingressNamespace` to it; the Talos patches
override it. Another k3s install has to do the same, or its API is unreachable.

A new pod may have no connectivity for a moment. The migrate Job and the backup
retry, Google sync runs again after 15 minutes, and an admin CLI command may need
a second try.

### Turning enforcement on

A change in Niecke/infrastructure: `kubeNetworkPoliciesEnabled: true` in the
`KubeFlannelCNIConfig` document
([Talos Flannel guide](https://docs.siderolabs.com/kubernetes-guides/cni/flannel)).

1. Deploy a chart with these policies to staging **and** production first.
2. It applies to the whole cluster. See what else would become active:
   `kubectl get networkpolicy -A`.
3. If `backend.paperless.apiUrl` does not point at a pod in the namespace
   `paperless` listening on port 8000, set `networkPolicy.paperless` to match.
4. Turn it on, then check: login, a document download, a worker job
   (`deploy/admin-cli.sh <namespace> ping-worker`), a backup run,
   `kubectl get cluster -A`, and the `cnpg-tinycrm` target in Prometheus.

`networkPolicy.enabled: false` removes this release's policies again.

## Cutover

Phase 7's DNS flip pairs with editing one line in
`deploy/flux/prod/helmrelease.yaml`:

```yaml
    ingress:
      host: crm.niecke-it.de
```

Merge it and Flux rolls the ingress and the frontend's `apiUrl` together.

## Talos cluster

tinyCRM moves from the k3s VM to the Talos cluster (Niecke/infrastructure
`docs/talos-runbook.md`, section 22). Two more entry points exist for it. They
reuse `deploy/flux/staging/` and `deploy/flux/prod/`, patch only what differs
on Talos and add the [image signature policy](#image-signature-policy), so `promote.yml` and `release.yml` move both clusters with the same
commit.

| Entry point | Flux Kustomization | Adds | Patches on the HelmRelease |
|---|---|---|---|
| `deploy/flux/staging-talos/` | `tinycrm-staging-talos` | namespace `tinycrm`, GitRepository `tinycrm`, then `../staging`, `../policy/staging` | `className: traefik` and `networkPolicy.ingressNamespace: traefik` (private LB), no Basic Auth |
| `deploy/flux/prod-talos/` | `tinycrm-prod-talos` | `../prod`, `../policy/prod` | `className: traefik-public` and `networkPolicy.ingressNamespace: traefik-public`, two backend and two frontend replicas |

Both also set `clusterIssuer: letsencrypt-dns01` (certificates are issued
before DNS points here), `storageClass: hcloud-volumes` with `size: 10Gi`,
and `backend.forwardedAllowIps: 10.244.0.0/16`, the Talos pod CIDR. The
patches are JSON merge patches with maps only, and never carry an image tag.

**High availability.** A Deployment with more than one replica gets a topology
spread constraint over the nodes and a PodDisruptionBudget, so a node drain
evicts its pods one at a time (`highAvailability` in the chart's `values.yaml`).
Only `prod-talos` runs two backend and two frontend pods; the worker, staging
and the VM stay at one. The spread is a preference (`ScheduleAnyway`): if both
pods end up on one node, `kubectl rollout restart` of that Deployment places
them again. Postgres is a single instance, so losing its node is still downtime.

Neither is listed in `deploy/flux/kustomization.yaml`, and neither uses
`../base`: that brings `tinycrm-flux`, which applies all of `deploy/flux/`,
the VM's entries included. Merging changes to them bootstraps nothing on Talos;
the bootstrap is a manual step in the cutover window.

**Ownership.** `tinycrm-staging-talos` owns the namespace `tinycrm` and the
GitRepository `tinycrm`. Production on Talos lives in that namespace and reads
from that GitRepository, but `prod-talos` lists neither: two Kustomizations
that own one object fight over it, and the one that drops it prunes it. So:

> [!WARNING]
> Never delete `tinycrm-staging-talos`, or drop `namespace.yaml` or
> `gitrepository.yaml` from `deploy/flux/staging-talos/`, while production
> runs on Talos. Flux would prune the namespace, and production with it.
> Both carry `kustomize.toolkit.fluxcd.io/prune: disabled`, so Flux leaves
> them in place if that happens anyway; they then belong to no Kustomization
> until one lists them again.

**Bootstrap order.** Staging first, then production, each once:

Both HelmReleases read a `tinycrm-values` Secret (`valuesFrom`), which no
entry point creates. Both come from the SOPS files in Niecke/infrastructure,
applied by its Flux (see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values)).
Its Kustomizations `talos-secrets-tinycrm` and `talos-secrets-tinycrm-staging`
retry every minute until the namespaces exist, so nothing has to be copied.
`talos` below is the kube context.

```bash
# runbook 22.4a step 2: creates the namespace tinycrm, the GitRepository and
# the namespace tinycrm-staging
kubectl --context talos apply -k deploy/flux/staging-talos/
flux --context talos -n tinycrm get kustomization tinycrm-staging-talos
# the namespace exists only after the apply: don't wait for the retry
flux --context talos -n flux-system reconcile kustomization talos-secrets-tinycrm-staging
flux --context talos -n tinycrm-staging reconcile helmrelease tinycrm

# runbook 22.4 step 4, in the cutover window
kubectl --context talos apply -k deploy/flux/prod-talos/
flux --context talos -n tinycrm get kustomization tinycrm-prod-talos
```

`tinycrm-prod-talos` has no `dependsOn` on staging, so a release never waits
for staging to be Ready; the order above is what makes sure its source exists.
Staging on Talos starts with an empty database: its Secret's
`postgres.password` simply initialises the new one.

**CronJobs in the cutover window.** Production on Talos starts with an empty
database until the restore (runbook 22.4), and shares the backup bucket, the
Slack webhook and the Google accounts with the VM. Its backup would put an
empty dump next to the real archives, and `google-sync` (every 15 minutes) would
sync the same Google accounts from sync tokens the VM has since moved past. So
no CronJob may run on both clusters at once.

**The briefing is no longer a CronJob** (#550): the worker sends it, so
suspending CronJobs does not stop it. Its schedule runs in the worker of every
cluster with `briefing.enabled: true`, and the empty database on Talos would
mail and post a second, empty briefing and digest to the same people. Set
`briefing.enabled: false` on the cluster that must stay quiet (Talos until the
DNS switch, the VM after it) and turn it on where it should run. Check with
`kubectl --context <ctx> -n tinycrm get deploy tinycrm-worker -o yaml | grep
-A1 SCHEDULED_BRIEFINGS_ENABLED`.

The CronJobs that remain:

1. Suspend Talos's CronJobs once its first install is done. `kubectl apply`
   returns before Flux has installed the release, and the CronJobs only exist
   after that, so wait for the HelmRelease first.
2. Suspend the VM's before the dump for the restore, so `google-sync` writes
   nothing that the restore would miss.
3. Resume Talos's once the restore is done and DNS points at Talos.

```bash
suspend_cronjobs() {  # context, true|false
  cjs=$(kubectl --context "$1" -n tinycrm get cronjob -o name)
  [ -n "$cjs" ] || { echo "no CronJobs in tinycrm on $1" >&2; return 1; }
  for cj in $cjs; do
    kubectl --context "$1" -n tinycrm patch "$cj" -p "{\"spec\":{\"suspend\":$2}}"
  done
}
kubectl --context talos -n tinycrm wait --for=condition=Ready helmrelease/tinycrm --timeout=15m
suspend_cronjobs talos true    # 1. right after the first install
suspend_cronjobs vm true       # 2. before the dump
# ... dump, restore, switch DNS ...
suspend_cronjobs talos false   # 3. after the DNS switch
```

The chart does not set `suspend`, but the HelmRelease runs with
`driftDetection: enabled`, and a release upgrades it. Keep releases out of the
window, and check `kubectl --context talos -n tinycrm get cronjob` (column
SUSPEND) after each reconcile; suspend again if it flipped back.

**Volume size.** 10Gi is the Hetzner volume minimum and at least twice the
measured data (runbook 22.1.7). Raise it in the patch if the data grows past
half of that.

## CrowdSec AppSec allowlist

Every release's Helm chart contains `files/crowdsec-appsec-rules.yaml`: a
CrowdSec AppSec rule that flags a request when the Host is the production
host (`ingress.host`) and the method or path is not one tinyCRM serves. It is
generated from the app, so it cannot drift from it: the FastAPI routes
(including hidden ones), the React routes in `routeTree.gen.ts` and the files in
`frontend-next/public/`. It is not a template, so installing the chart applies
nothing to the cluster. Staging has another host and is not covered.

**Regenerate** after adding or changing a route or page. A backend test fails
and prints the command when the file is stale:

```bash
cd backend && uv run python scripts/export_appsec_rules.py > ../charts/tinycrm/files/crowdsec-appsec-rules.yaml
```

**Fetch it for a release**, the same version as the app you deploy:

```bash
helm pull oci://ghcr.io/niecke/tiny-crm/charts/tinycrm --version X.Y.Z --untar
# tinycrm/files/crowdsec-appsec-rules.yaml
```

**Rolling it out** (the loading itself lives in the infrastructure repo):

- Load it under `outofband_rules` first. [Out-of-band rules do not block](https://docs.crowdsec.net/docs/appsec/intro);
  they only raise alerts. Move it to `inband_rules` only after a quiet period
  without false positives. Expect hits for `/favicon.ico`,
  `/apple-touch-icon.png` and `/.well-known/…`, which the app has no file for.
  Once blocking, a mistyped frontend URL gets the WAF's 403 instead of the app's page.
- The bouncer middleware must come **before** `strip-api` on both API Ingresses
  (`-api` and `-api-calendar`; on `-api` alone it would skip the feed), because the
  rules match the public path (`/api/…`). Traefik applies middlewares
  [in declaration order](https://doc.traefik.io/traefik/v3.1/routing/routers/).
- Deploy the rule file together with, or before, the app version it belongs to;
  while they differ, new routes are flagged.
- `OPTIONS` is not allowed: the client is same-origin and sends no preflight.

## Operating it

```bash
flux -n tinycrm get helmrelease tinycrm      # what is deployed, and whether it reconciled
flux -n tinycrm reconcile helmrelease tinycrm --with-source   # don't wait for the interval
flux -n tinycrm events --for HelmRelease/tinycrm              # why an upgrade failed
helm -n tinycrm history tinycrm                               # rollback targets
```

A failed upgrade is retried three times and then rolled back
(`remediateLastFailure`), so a bad merge leaves the previous release running
rather than a half-applied one.

If an upgrade times out mid-flight, Helm can be left claiming an operation is
still running and will refuse the next one. `helm -n tinycrm list -a` shows
`pending-upgrade` when that has happened; `helm -n tinycrm rollback tinycrm`
clears it, then reconcile.

`flux resume` and `flux reconcile` block while watching. Ctrl-C only stops the
watching — pass `--wait=false` to skip it.

### Request body limits

The app enforces them itself (`backend/app/body_limit.py`; the figures are in
`FEATURES.md`, "Auth and hardening"). The chart sets none at Traefik: its
`buffering` middleware reads the whole request before forwarding it, and one
limit there would have to be the largest one. A limit added in front of the app
must allow at least 27 MiB on `/api`, or document uploads stop working.

As a backstop for memory, the backend image starts uvicorn with
`--limit-concurrency 100`. It counts open connections, idle keep-alive ones
included, and answers **503** at once above the limit, the health probes too.
Failing liveness probes make Kubernetes restart the pod. The figure is sized for
the backend's 512Mi limit, the same in production and staging.

So that one client cannot reach it, the app allows 20 unfinished requests without
a valid access token per address (`RATE_LIMIT_IP_IN_FLIGHT`, an IPv6 /64 counting
as one) and 40 per signed-in user (`RATE_LIMIT_USER_IN_FLIGHT`), and answers 429
above that. It goes by the client address Traefik reports
(`backend.forwardedAllowIps`). Several addresses or users together can still fill
the limit.

The log line to look for is `Exceeded concurrency limit.`:

```bash
kubectl -n tinycrm logs deploy/tinycrm-backend | grep "Exceeded concurrency limit"
```

### The calendar feed and Traefik's access log

The calendar feed's URL, `/api/calendar/{token}.ics`, contains its secret. The
app masks it in its own log (`backend/app/access_log.py`), but Traefik's access
log would hold the full path. The chart therefore gives `/api/calendar` its own
Ingress, `tinycrm-api-calendar`, with the access log off. Metrics are not
affected. This needs Traefik v3.3 or later.

- Traefik cannot filter its access log by path, so do not merge this Ingress
  back into the `/api` one. Anything else in front of the app that logs URLs
  (another proxy, a CDN, a WAF) needs its own exception.
- The exception covers the HTTPS router only. A feed URL requested as plain
  `http://` can be logged by Traefik, whether port 80 redirects or not, and it
  crosses the network unencrypted. Use the `https://` link as the account page
  shows it; if a calendar app was given the `http://` form, use **Reset link**
  and subscribe again with the new one.
- Traefik's tracing is a separate switch, and its spans carry the URL path. If
  you turn tracing on, turn it off for this Ingress too:
  `traefik.ingress.kubernetes.io/router.observability.tracing: "false"`.

Check it with a made-up token, so no real one is used:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<host>/api/calendar/log-check.ics   # 404, from the app
curl -s -o /dev/null https://<host>/api/health
kubectl -n <traefik namespace> logs deploy/<traefik> --since=5m | grep -c log-check     # 0
kubectl -n <traefik namespace> logs deploy/<traefik> --since=5m | grep -c /api/health   # 1 or more if the access log is on
```

If the last count is 0, the access log is off or goes elsewhere, and the `0`
above it proves nothing. `logs deploy/…` reads one pod only: if Traefik has more
than one, check all of them.

Links used before the chart did this may be in old Traefik logs and wherever
those are collected. After the upgrade, and once the check passes, each user with
a feed should use **Reset link** on the account page; the old link stops working
at once. A password *change* does not reset the link.

### Redis and the rate limits

`tinycrm-redis` holds the rate-limit counters and nothing else: failed logins,
account backoff, mail cooldowns and the request ceilings. It has no volume, so a
restart or an upgrade starts them at zero. Its password is derived from
`backend.jwtSecret`.

While it is unreachable the CRM keeps working and each backend pod counts in its
own memory: limits apply per pod and start at zero, and an account lock held
only in Redis does not apply. `/health` stays 200. The backend logs one warning
(`Redis unavailable`) when this starts and `Redis is back` when it ends.
`admin-cli.sh … unlock` fails in that state rather than report success.

```bash
kubectl -n tinycrm get deploy tinycrm-redis
kubectl -n tinycrm logs deploy/tinycrm-backend | grep Redis
```

### Changing a value in `tinycrm-values`

Both Secrets, `tinycrm/tinycrm-values` and `tinycrm-staging/tinycrm-values`, are
SOPS-encrypted files in Niecke/infrastructure, applied by that repository's
Flux:

| Environment | File | Flux Kustomization (namespace `flux-system`) |
|---|---|---|
| staging | `cluster/talos/secrets/tinycrm-staging/tinycrm-values.sops.yaml` | `talos-secrets-tinycrm-staging` |
| production | `cluster/talos/secrets/tinycrm/tinycrm-values.sops.yaml` | `talos-secrets-tinycrm` |

> [!WARNING]
> Do not change these Secrets with `kubectl`. Flux rolls the change back at its
> next reconcile (every 10 minutes).

Staging first. In a checkout of Niecke/infrastructure, on a new branch from
`main`:

```bash
export SOPS_AGE_KEY_FILE=<path to the age key from the password manager>
sops cluster/talos/secrets/tinycrm-staging/tinycrm-values.sops.yaml
unset SOPS_AGE_KEY_FILE
```

Edit the YAML under `stringData` → `values.yaml`. Merge a new key into the block
that is already there: a second `backend:` or `briefing:` is a duplicate key.
Keep every new or changed value in the password manager too. Commit, open a pull
request, merge it, then:

```bash
flux -n flux-system reconcile kustomization talos-secrets-tinycrm-staging --with-source
flux -n tinycrm-staging reconcile helmrelease tinycrm
```

For production, the same with the other file, `talos-secrets-tinycrm` and
`-n tinycrm`.

The backend and worker pods restart by themselves: the chart puts a checksum of
the credentials on them (`checksum/credentials`). `s3.accessKey` is not part of
it, so if that is the only credential you changed, restart both once the
HelmRelease has reconciled (`-n tinycrm` for production):

```bash
kubectl -n tinycrm-staging rollout restart deploy/tinycrm-backend deploy/tinycrm-worker
```

Never change `postgres.password` on its own. CloudNativePG sets it only at
`initdb`, and changing it afterwards leaves the chart handing the backend a URL
the database rejects. The order to do it in is in the infrastructure repo,
`docs/talos-runbook.md` section 22.2, which also covers recreating a file from
the password manager.

### The background worker

`tinycrm-worker` is the backend image started as `python -m app.worker`. It runs
what the API defers instead of doing inside a request — for now the
password-reset mail. The queue is [procrastinate](https://procrastinate.readthedocs.io/)
in the application's own Postgres: no broker, and the jobs are in the nightly
backup with everything else. Its tables come from the migration Job.

```bash
kubectl -n tinycrm get deploy tinycrm-worker
kubectl -n tinycrm logs deploy/tinycrm-worker            # one JSON line per job start and end
# Is it taking jobs? Queues a no-op on every queue and waits for the answers.
deploy/admin-cli.sh tinycrm ping-worker
```

The log names a job by `task`, `job_id`, `queue` and `attempts`, never by its
arguments. To look into the queue itself, run procrastinate's own shell in the
worker pod:

```bash
kubectl -n tinycrm exec -it deploy/tinycrm-worker -- \
  python -m procrastinate --app=app.jobs.jobs_app shell
# procrastinate> list_queues
# procrastinate> list_jobs status=failed
# procrastinate> retry 42
```

What to expect from it:

- **Pools.** `worker.pools` gives each pool its queues and its number of
  parallel jobs. `mail` has two slots nothing else can take; `default` has one
  and also runs the queue's housekeeping, the nightly deletion of expired
  lead data and the sweep of old card scans (`worker.enabled: false` stops those
  too); `cards` has two and reads business cards. A `worker.pools` set in
  `tinycrm-values` replaces the whole list, so it has to name `cards`, or every
  scan fails after an hour. All pools share one process and its
  memory limit — if a heavy task ever gets the pod OOM-killed, mail waits until
  it is back. The fix then is a Deployment per pool, which is the same command
  with a one-entry `WORKER_POOLS`.
- **Scaling** is `worker.replicas`, by hand. Any number is safe. Above one
  replica the worker also gets the topology spread and a PodDisruptionBudget.
- **Stopping.** A pod being replaced finishes its running jobs first, for up to
  `worker.terminationGracePeriodSeconds`. A worker that dies without that — OOM,
  node loss — leaves its jobs marked as running; another worker hands them out
  again within five minutes. So a job can run twice, and tasks are written for it.
- **Retention.** Succeeded jobs are deleted after 7 days, failed ones after 30.
- **Failures are silent for now.** A failed job is a log line at `ERROR` and a
  row with `status=failed`; nothing alerts on it yet (T32), and the status page
  is #207.
- **`worker.enabled: false`** leaves reset mails queued and unsent; the API
  still answers 202.

Upgrading procrastinate can need a migration of its own. The backend tests
say when, and `backend/alembic/versions/v2w3x4y5z6a7_procrastinate_schema.py`
says how.

### Which integrations are active

The **System** page in the app shows a superuser every integration: set up, not
set up (with the name of the missing setting), or set up with the last call
failed (FEATURES.md, "Integrations"). No shell is needed.

| Integration | Settings | How to turn it on |
| --- | --- | --- |
| Mail sending | `BREVO_API_KEY`, `MAIL_FROM_ADDRESS`, `APP_URL` | [Turning on mail](#turning-on-mail) |
| Gmail reading | as Google Contacts sync, and each user turns it on | [Turning on Gmail reading](#turning-on-gmail-reading) |
| Sending through Gmail | as Google Contacts sync, and each user turns it on | [Turning on sending mail](#turning-on-sending-mail) |
| Mail evaluation | `MAIL_AI_ENABLED`, `MAIL_AI_API_KEY` (worker) | [Turning on mail evaluation](#turning-on-mail-evaluation) |
| Paperless | `PAPERLESS_API_URL`, `PAPERLESS_API_TOKEN`, `PAPERLESS_PUBLIC_URL` | [Turning on Paperless](#turning-on-paperless) |
| AI research | `RESEARCH_ENCRYPTION_KEY`, then each user's own provider | [Turning on AI research](#turning-on-ai-research) |
| Business card scanning | `ANTHROPIC_API_KEY` | [Turning on business card scanning](#turning-on-business-card-scanning) |
| Letter PDFs | the company data under Account → Company | [Turning on letter PDFs](#turning-on-letter-pdfs) |
| Google Contacts sync | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GOOGLE_TOKEN_ENCRYPTION_KEY`, `APP_URL` | [Turning on Google Contacts sync](#turning-on-google-contacts-sync) |
| Morning briefing and weekly digest | `SCHEDULED_BRIEFINGS_ENABLED`, and mail | [Turning on the morning briefing and the weekly digest](#turning-on-the-morning-briefing-and-the-weekly-digest) |
| Slack webhook | `SLACK_WEBHOOK_URL` | [Turning on the morning briefing and the weekly digest](#turning-on-the-morning-briefing-and-the-weekly-digest) |
| Object store | `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | [Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values) |
| Background worker | `worker.enabled`, `WORKER_POOLS` | [The background worker](#the-background-worker) |

### Turning on the morning briefing and the weekly digest

The briefing and the Monday outreach digest are sent by the **worker** (#550),
not by a CronJob: each user picks mail, Slack or both under Notifications on
the account page, and a failed delivery is a failed job on the System page. So
`worker.enabled` must be on; with `briefing.enabled` and no worker, the chart
fails to render and Flux leaves the previous release running, which is the
intended failure. `briefing.enabled` is on by default; staging sets it to
`false`, and then neither mail nor Slack message is sent (the "Send now"
buttons still work).

**Mail** needs `backend.mail.brevoApiKey` and `backend.mail.fromAddress`
(the mail settings under `backend.mail` in `charts/tinycrm/values.yaml`):
without them each send is a failed job naming `BREVO_API_KEY`. Check that they
are set in the production Secret before relying on it. Existing accounts
default to **mail**, so their Slack briefing stops until they choose Slack or
Both.

**Slack** needs a webhook, for the users who chose it. There is a single webhook,
so every account's Slack briefing (deals, contact names, task titles) lands in
the same channel: point it at a channel all users may read. The webhook is a bearer
credential (anyone holding it can post to the channel), so it goes in the same
Secret as the database and JWT secrets, never in git in clear text. Create it in
Slack under Apps → Incoming Webhooks → add to a channel, then add it to
`tinycrm-values` (see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values)):

```yaml
briefing:
  slackWebhookUrl: https://hooks.slack.com/services/T000/B000/XXXX
```

Without the webhook the mail still goes out, and a Slack delivery is a failed
job that says `SLACK_WEBHOOK_URL` is not set. To send one now, use the "Send
now" buttons on the account page, then look at the System page, or at the
worker's log:

```bash
kubectl -n tinycrm logs deploy/tinycrm-worker | grep -i briefing
```

The schedules (`0 7 * * 1-5` and, for the digest, `0 7 * * 1`) and the timezone
are in `charts/tinycrm/values.yaml`. The timezone is also the operator's day
boundary, which decides whether a task due at 23:59 counts as today — change
the schedules and the timezone together or not at all.

**Deploying around 07:00** can send twice (the old CronJob and the new worker)
or skip a day. The CronJob this release removes was `tinycrm-briefing`.

### Turning on business card scanning

Scanned business cards are read by Claude through the Anthropic API
(`app/business_cards.py`). Until a key is set, the scan screen says scanning
is not set up; nothing else changes.

Create a key at console.anthropic.com → API keys. It is a bearer credential,
so it goes into the `tinycrm-values` Secret like the others (see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values)):

```yaml
backend:
  businessCards:
    anthropicApiKey: sk-ant-...
```

To check the key and the model, press **Test** on the System page, under
Integrations: it looks the model up and reads no card.

The worker reads the cards, so scanning needs `worker.enabled: true` (rendering
fails with a key and no worker). Until they are read the photos wait in the
database — normally seconds, at most about an hour while a worker runs — and are
then deleted from the scan. The nightly backup leaves those rows out. Saving the
checked card keeps the photos the browser still holds as a PDF document on the
contact, which is included in data exports and backups. Deleting the contact does
not delete that document.

The model that reads them is `backend.businessCards.model` (default
`claude-opus-5-5`). It is not secret, so set it under `values:` in
`deploy/flux/prod/helmrelease.yaml` — or in `tinycrm-values`, if you would
rather not commit it. Either change rolls the backend and worker pods with the new
`BUSINESS_CARD_MODEL`; no new image or release is needed. Each scan shows the
model and tokens it used on the review screen, to compare the cost.

Pick a high-resolution model, like the default. A standard-resolution one
downscales a photo past 1568 pixels before reading it, while the screen sends up
to 1600, so the card is then cropped in the wrong place.

### Setting AI prices

Every AI request is recorded with its tokens (FEATURES.md, "AI usage"). For a
cost, set the price of each model in use, **in EUR** per million tokens, under
`values:` in `deploy/flux/prod/helmrelease.yaml` or in `tinycrm-values`:

```yaml
backend:
  aiPricesEur:
    claude-opus-5-5:
      input: 3.5       # example figures: convert the current list price
      cached_input: 0.18
      output: 17.5
```

The name is the model as configured (`BUSINESS_CARD_MODEL`, or what a user
entered for AI research). Set it with the deployment: requests recorded without
a price stay without a cost. Mail evaluation keeps its own
`backend.mailAi.*PriceEur`.

Anthropic bills in USD, so convert at your rate. List prices on 2026-12-29, USD
per million tokens ([Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)):

| Model | Input | Cache read | Output |
|---|---|---|---|
| `claude-opus-5-5` (the default) | $4 | $0.20 | $20 |
| `claude-haiku-5-5`, prompts up to 100,000 tokens | $0.10 | $0.01 | $0.50 |

A card read can fall back to another model; without that model's price the whole
request has no cost.

### Turning on letter PDFs

The letter page's "Download PDF" button (`app/letter_pdf.py`, FEATURES.md
"Letters") prints the company data — letterhead, return line, footer — and the
personal data of the letter's owner. Both are kept in the database and edited in
the app, with no Secret edit and no redeploy:

- **Account → Company** (superusers): name, address, register data and,
  optionally, your own Art. 14 privacy notice (link, German text, English
  text).
- **Account → Letter sender** (every user): name, role, e-mail, booking link.

Until both are filled in, the endpoint answers 503 and says which page is
missing.

Every letter written in tinyCRM also carries an Art. 14 GDPR privacy notice
that by default links to `https://<web>/datenschutz`: publish that page before
the first letter.

**Deprecated: `backend.letters.sender`.** An installation that set the sender
there (`LETTER_SENDER`) is filled from it once, when the API starts and the
tables are empty:

```yaml
backend:
  letters:
    sender: # in the private tinycrm-values Secret, not in clear text in git
      firma: ...
      inhaber: ...
      adresse_zeile1: ...
      adresse_zeile2: ...
      ort_kurz: ...
      email: ...
      web: ...
      gisa: ...
      fn: ...
      gericht: ...
      tagline: ...
      rolle: ...
      termin_url: ...
```

All thirteen keys are required. `inhaber` also fills the company's owner, which
the footer names. The personal keys go to one active account: the
one whose login e-mail is `email`, else the only superuser, else the only user.
If none of these applies, the API logs a warning and each user fills in the
Letter sender page. Check the startup log after the upgrade. From then on the
value is ignored, and it can be removed from the Secret once you no longer need
to roll back to a release that reads it (that release does not see what was
edited in the app). A later release removes the setting. On a fresh install, use
the two pages.

The backend's memory limit is 512 Mi: a render runs in a child process that needs
about 50 MiB, so watch the pod's memory after the rollout.
PDF previews also run in a child process: about 70 MiB for a normal page, up to
about 200 MiB at its limit.

### Turning on Google Contacts sync

Two-way sync between the CRM and a Google account's contacts
(`app/google_sync.py`, FEATURES.md "Google Contacts sync"). Until the settings
exist, the account page says sync is not set up and the `/google` routes
answer 503; nothing else changes. Turning it on is three steps, by hand.

**1. The Google Cloud project** (console.cloud.google.com), once:

- Create a project (or reuse one) and enable the **People API** under APIs &
  Services → Library.
- OAuth consent screen: user type *Internal*, app name tinyCRM, the scopes
  `.../auth/contacts`, `openid` and `email`, for Gmail reading
  `.../auth/gmail.readonly` and for sending `.../auth/gmail.send`. *Internal* needs a project that belongs to a Google
  Workspace organization, and only its members can connect, the staging test
  account included. It needs no verification, and there is no *Testing* status
  in which refresh tokens lapse. An *External* app would need a security
  assessment for the restricted Gmail scope.
- Credentials → Create OAuth client ID → *Web application*, with one
  authorised redirect URI per environment:
  - `https://crm.niecke-it.de/api/google/callback` (prod)
  - the staging host's `https://<staging host>/api/google/callback`
  - `http://localhost:8000/google/callback` (local, `backend/.env`)

A refresh token also lapses after six months unused; the 15-minute CronJob
keeps it in use.

**2. The Secret.** The client secret and the token key are credentials, so
they go into `tinycrm-values` per environment, like the others (see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values)).
Generate the key once per environment and keep it: changing it disconnects
every account (each reconnects from the account page).

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```yaml
googleSync:
  clientId: 1234-abc.apps.googleusercontent.com
  clientSecret: GOCSPX-...
  tokenEncryptionKey: <the Fernet key>
```

The redirect URI is built from `ingress.host`; nothing to set.

**3. The CronJob.** Set `googleSync.enabled: true` under `values:` in the
HelmRelease and merge. Without the credentials the render fails —
`googleSync.clientId is required` — and Flux keeps the previous release.

Then connect Google on the account page, run the **dry run**, check its
matches and ambiguous cases, and **Confirm and sync**. Staging first, against a
test Google account; prod with the dry run before anything else.

```bash
kubectl -n tinycrm get cronjob tinycrm-google-sync
kubectl -n tinycrm create job google-sync-now --from=cronjob/tinycrm-google-sync
kubectl -n tinycrm logs job/google-sync-now
```

A failed Job means at least one account's sync or mail reading failed; the
reason is in the log and on that account's page.

### Turning on AI research

"Research with AI" on contacts and organizations (`app/research.py`,
FEATURES.md "AI research"). Each user brings their own LLM endpoint and, if
they want web search, a Tavily key; the server only needs a key to seal those
with. Until it is set, saving the settings answers 503 and names the variable.

Generate it once per environment and put it into `tinycrm-values`; changing it
means every user enters their keys again. See
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values).

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```yaml
backend:
  research:
    encryptionKey: <the Fernet key>
    # Only for an LLM on a private address (Ollama, vLLM). It lets any
    # signed-in user make the server call addresses inside the cluster.
    # allowPrivateHosts: true
```

Runs are jobs on the `research` queue. The chart's `worker.pools` serves it; a
`worker.pools` override in `tinycrm-values` must list that pool too, or runs
stay queued. A deploy interrupts a run that needs more than the worker's
shutdown grace period (50 s); it shows as failed and the user starts it again.

Read GDPR.md, "AI research", before turning it on: record data leaves the CRM
for the providers the user chose.

### Turning on Paperless

"Send to Paperless" on a document's page (`app/jobs/paperless.py`, FEATURES.md
"Documents"): the worker uploads a copy to Paperless-ngx with the title, date,
correspondent and the tag `tinycrm`. Until the settings exist the button is not
shown and the POST answers 503.

**Before you turn it on: privacy.** paperless-ai sends the text of every new
Paperless document to the Hetzner Inference API, handed-over documents
included. If that is not wanted, switch its tag allowlist on first; nothing is
sent from tinyCRM until the token is set. Erasing a document in tinyCRM does
**not** erase the copy in Paperless: the page warns, and it is deleted there by
hand.

**1. A dedicated Paperless user**, not an admin: the token is the only guard on
Paperless' side, because this chart has no policy for the Paperless namespace.
Give it exactly these permissions, and no delete permission:

- Document: view, add (view is for the duplicate check; add alone is not enough,
  and the first send then fails with a 403)
- Tag: view, add
- Correspondent: view, add
- PaperlessTask: view

The duplicate check only finds documents this user may see: its own, those
without an owner and those shared with it. A copy uploaded by another user is not
found, so a second one is made.

Create its API token (the user's profile in Paperless).

**2. The values.** The token is a credential, so it goes into `tinycrm-values`;
the rest may sit beside it or in the HelmRelease's `values:`. See
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values).

```yaml
backend:
  paperless:
    apiUrl: http://paperless.paperless.svc:8000
    publicUrl: https://<the Paperless host>
    token: <the user's API token>
```

`publicUrl` must be Paperless' own `PAPERLESS_URL`: its host is sent with every
request, because Paperless refuses the Service's name. With a token set the
worker also gets the object-store keys, to read the file it uploads. If `apiUrl`
is not a pod in the namespace `paperless` listening on port 8000, set
`networkPolicy.paperless` to match ([Network policies](#network-policies)).

**3. Check the token and the permissions** with **Test** on the System page,
under Integrations. It makes the requests below from the API pod. Without the
app, run them from the worker pod, which already has the URL, the token and the
public host (its image has no `curl`):

```bash
kubectl -n tinycrm exec -i deploy/tinycrm-worker -- python - <<'EOF'
import os, urllib.error, urllib.request
from urllib.parse import urlsplit

headers = {
    "Authorization": "Token " + os.environ["PAPERLESS_API_TOKEN"].strip(),
    "Accept": "application/json; version=10",
    "Content-Type": "application/json",
    "Host": urlsplit(os.environ["PAPERLESS_PUBLIC_URL"]).netloc,
}
for method, path in [
    ("GET", "/api/documents/"),
    ("GET", "/api/tags/"),
    ("GET", "/api/correspondents/"),
    ("GET", "/api/tasks/"),
    ("POST", "/api/documents/post_document/"),
    ("POST", "/api/tags/"),
    ("POST", "/api/correspondents/"),
]:
    url = os.environ["PAPERLESS_API_URL"].rstrip("/") + path
    body = b"{}" if method == "POST" else None
    request = urllib.request.Request(url, body, headers, method=method)
    try:
        status = urllib.request.urlopen(request, timeout=10).status
    except urllib.error.HTTPError as error:
        status = error.code
    print(status, method, path)
EOF
```

Each GET must print 200. Each POST must print 400 or 415: the empty body is
refused after the permission check, so nothing is created. Otherwise:

- 401: Paperless refused the token.
- 403: the user lacks view (GET) or add (POST) on that type.
- 400 on a GET: `publicUrl` is not Paperless' own `PAPERLESS_URL`.

**4. Send one test document** and open the "In Paperless" link. A failure is
shown on the document's page and as a failed job on the System page.

### Turning on mail

Invites and password-reset links go out through Brevo's API (`app/mail.py`).
Until it is configured, `POST /auth/forgot-password` logs the request and sends
nothing, and `create-user` refuses to invite.

An invite is sent by the CLI itself, which reports a failure on the spot. A
reset link is queued by the API and sent by the [background worker](#the-background-worker):
both read `backend.mail.*`, and a reset mail that did not go out is a failed
job there, not a line in the backend's log.

In Brevo, once:

1. Senders, Domains & Dedicated IPs → Domains: add the sending domain and put
   the SPF, DKIM and DMARC records it shows into DNS. Wait for "Authenticated".
2. Add the from-address as a sender on that domain.
3. SMTP & API → API keys: create a key for this instance.
4. Turn off click tracking for transactional mail. It rewrites every link
   through Brevo's redirect domain — for a reset link, that routes a live
   password token through a third party's logs.

The API key is a bearer credential, so it goes into the `tinycrm-values`
Secret (see
[Changing a value in `tinycrm-values`](#changing-a-value-in-tinycrm-values)):

```yaml
backend:
  mail:
    brevoApiKey: xkeysib-...
```

The from-address is not secret; set `backend.mail.fromAddress` under `values:`
in `deploy/flux/prod/helmrelease.yaml`.

To check the key, press **Test** on the System page, under Integrations: it
asks Brevo for the senders and sends nothing.

Links point at `https://<ingress.host>/reset-password`: the page exists only
in the React client, so rolling `frontend` back to a `sha-` tag from before
the cutover lands invites on an app that has no such page.

### Turning on Gmail reading

Files the mail a user exchanges with their contacts (`app/gmail_sync.py`,
FEATURES.md "Gmail reading"). It uses the OAuth client and the CronJob of
[Google Contacts sync](#turning-on-google-contacts-sync), so set that up first:
`googleSync.enabled` must be on in each environment. Then, once per Google Cloud
project:

1. Enable the **Gmail API** under APIs & Services → Library.
2. On the OAuth consent screen add the scope `.../auth/gmail.readonly`, with
   user type *Internal*.

Each user then turns it on under Account → Google → **Turn on mail reading**.
With Gmail granted, changing the Google password ends the whole connection,
contacts included, until the user connects again.

Check on staging with real mail, since Google does not document all of it:

- a sent mail with a contact only in BCC is linked to them;
- a mail written as a draft and then sent is filed;
- a mail from a contact is filed as inbound, an out-of-office reply is not;
- a mail Brevo filed before is not filed again.

**After the release that brought Gmail reading**, clean up what filing by BCC
used, by hand:

- delete the inbound webhook in Brevo (sending mail stays as it is);
- remove the MX records of the inbox subdomains;
- remove `backend.inboundMail` from `tinycrm-values` and the HelmReleases;
- remove the Gmail forwarding filter and forwarding address.

### Turning on sending mail

Lets a user send mail to a contact through their own Gmail (`app/mail_sending.py`,
FEATURES.md "Sending mail"). It runs in the API, with the OAuth client of
[Google Contacts sync](#turning-on-google-contacts-sync). Once per Google Cloud
project:

1. Enable the **Gmail API** under APIs & Services → Library, if reading has not
   already.
2. On the OAuth consent screen add the scope `.../auth/gmail.send`, with user
   type *Internal*.

Each user then turns it on under Account → Google → **Turn on sending**.

Check on staging with real mail, since Google does not document all of it:

- a sent mail shows in Gmail's Sent folder and arrives;
- it carries the user's name as the sender's;
- with mail reading on before, it is still on after turning sending on;
- with reading on, one CronJob run later there is one entry for the mail, not two.

### Turning on mail evaluation

An AI model reads newly filed mails and suggests changes under Approvals
(FEATURES.md, "Mail evaluation"). It needs [Gmail reading](#turning-on-gmail-reading)
and the worker. Before switching it on:

1. Sign Hetzner's processing agreement (DPA) for the account and check that it
   names e-mail content and the senders (GDPR.md, section 10). Add the privacy
   notice text there.
2. Create an **Inference Token** in the Hetzner account and set its own monthly
   cap: it is the backstop behind the app's cap.
3. Compare the models on 30–50 real mails. Keep the file out of the repository,
   named `mail-ai-golden*.jsonl`; the format is in the script and in
   `backend/tests/fixtures/mail_ai_sample.jsonl`:

   ```bash
   cd backend
   MAIL_AI_API_KEY=... uv run python scripts/eval_mail_ai.py mail-ai-golden.jsonl \
     --model Aleph-Alpha/Bienenelfe-1:0.07:0.28 --model zai-org/GLM-5.3-Flash:0.10:0.40
   ```

**On:** set `backend.mailAi.apiKey` in `tinycrm-values` and
`backend.mailAi.enabled: true`. Changing the model means changing
`backend.mailAi.inputPriceEur` and `outputPriceEur` with it, or the cap counts
wrongly.

**Off:** `backend.mailAi.enabled: false`. Nothing more is sent; proposals
already made stay under Approvals.

### Running admin CLI commands

`deploy/admin-cli.sh <namespace> <cli args>` runs `python -m app.cli` against
`tinycrm` or `tinycrm-staging`, from the root of this repository:

```bash
deploy/admin-cli.sh tinycrm --help
deploy/admin-cli.sh tinycrm-staging unlock you@niecke-it.de
```

Do not `kubectl exec` into the backend for this: the container has no memory to
spare for a second Python process that loads the whole app, so the command is
OOM-killed (exit 137). The script starts a separate pod instead, with the image,
env, secrets and volumes it reads from the backend Deployment and its own 512Mi
limit (`ADMIN_CLI_MEMORY` overrides it). The pod is deleted when the command
ends, and the script exits with the command's exit code.

It needs `kubectl` and `jq` locally and acts on `kubectl`'s current context.
`ADMIN_CLI_DRY_RUN=1` prints the pod spec and creates nothing. On staging the
pod runs at the same negative priority as the rest, so on a full node it can
stay Pending or be evicted.

#### Importing the lead-gen database

`import-leads EMAIL PATH` loads the lead-gen SQLite database into that
account's lead candidates (#532). The pod cannot see your files, so pass the
file on stdin (`-`). Snapshot a live file first, because it is in WAL mode:

```bash
sqlite3 companies.db "VACUUM INTO 'snapshot.db'"
deploy/admin-cli.sh tinycrm import-leads you@example.com - < snapshot.db           # dry run
deploy/admin-cli.sh tinycrm import-leads you@example.com - --apply < snapshot.db   # write
```

Read the dry-run report, then repeat with `--apply`. It is safe to repeat: run
it again right before the old database is retired to carry over newer contacts.

#### Linking leads to their organizations

`link-leads EMAIL` links the lead candidates that already are organizations
(#568), so a lead shows its deal and last activity and becomes `contacted` when a
letter goes out. Only a lead with exactly one matching organization (Firmenbuch
number, name or domain) is linked; the others are listed with the reason. Read the
dry run, in particular the "by domain" lines, before applying. There is no unlink:

```bash
deploy/admin-cli.sh tinycrm link-leads you@example.com           # dry run
deploy/admin-cli.sh tinycrm link-leads you@example.com --apply   # write
```

Safe to repeat: a linked lead is not looked at again.

#### Looking at what retention will do

`retention-report` lists, per user and as ids and counts only, what the next
nightly run would mark for deletion, what approving would remove and what the run
deletes itself (GDPR.md section 3). It writes nothing; deletions are approved in
the app. `--as-of` looks ahead:

```bash
deploy/admin-cli.sh tinycrm retention-report
deploy/admin-cli.sh tinycrm retention-report --as-of 2029-01-01
```

#### Importing letters already sent

`import-letters EMAIL PATH...` loads letter files from `briefe/` as sent letters
on their deals (#535). Pass a single `-` and a tar archive on stdin, because the
pod cannot see your files. Only regular `*.md` files are read, in memory. Pass
only letters that went out, and read the dry run's "No letter interaction that
day" list before applying:

```bash
tar -C niecke-it-consulting/briefe/briefe -c . | deploy/admin-cli.sh tinycrm import-letters you@example.com -           # dry run
tar -C niecke-it-consulting/briefe/briefe -c . | deploy/admin-cli.sh tinycrm import-letters you@example.com - --apply   # write
```

Safe to repeat: a letter is found again by file name and date and skipped.

### Creating a user

No signup flow; accounts come from the CLI, which mails an invite with a
single-use link to choose a password (valid 12 hours):

```bash
deploy/admin-cli.sh tinycrm create-user you@niecke-it.de --name "You" --superuser
deploy/admin-cli.sh tinycrm invite you@niecke-it.de      # expired or lost invite
```

Before mail is set up, set the password directly. It is never passed as an
argument; the command prompts for it:

```bash
deploy/admin-cli.sh tinycrm create-user you@niecke-it.de --superuser --set-password
```

Without a terminal it reads one line from stdin instead:

```bash
read -rsp 'password: ' PW && echo
printf '%s\n' "$PW" | deploy/admin-cli.sh tinycrm create-user you@niecke-it.de --superuser --set-password
unset PW
```

## Local install, without Flux

For a k3d cluster, or to test the chart before merging:

```bash
helm upgrade --install tinycrm ./charts/tinycrm \
  -n tinycrm --create-namespace \
  -f charts/tinycrm/values-crm-new.yaml \
  -f values-secrets.yaml \
  --set backend.image.tag=sha-<short> \
  --set frontend.image.tag=sha-<short> \
  --set backup.image.tag=sha-<short>
```

The chart has no default image tag, so leaving these out fails the render.

`values-secrets.yaml` is gitignored. `values-crm-new.yaml` exists so a manual
install does not default to the live hostname — cert-manager would fail http-01
against it while DNS still points at GCP, and Let's Encrypt rate-limits failed
validations per account.
