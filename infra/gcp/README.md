# GCP bootstrap

One-time setup for running the AgentHarness backend on GKE. [`bootstrap.sh`](bootstrap.sh)
creates the cloud resources and installs the cluster add-ons and data services.
After that, app deploys use only the [`agentharness`](../helm/agentharness) chart.

## What it creates

| Step | Resources |
|---|---|
| `apis` | Enables Container, Artifact Registry, Compute, Storage, IAM, IAM Credentials, STS and Resource Manager APIs |
| `cluster` | GKE Autopilot cluster `agentharness` (Regular channel) and namespaces `agentharness-dev`, `agentharness-prod` and `observability` |
| `registry` | Docker repository `agentharness` in Artifact Registry. A cleanup policy keeps `v*` releases and the 10 newest versions of each image, then deletes `sha-*` builds after 30 days |
| `network` | Global static IPs `agentharness-dev-ip` and `agentharness-prod-ip` |
| `buckets` | `<project>-agentharness-uploads-{dev,prod}` and `<project>-agentharness-pg-backups-{dev,prod}` |
| `identity` | Workload Identity grants: KSAs `agentharness` (api) and `agentharness-runner` get `storage.objectUser` on its env's uploads bucket. KSA `agentharness-pg` gets `storage.objectAdmin` and `storage.legacyBucketReader` on its env's backup bucket |
| `github` | WIF pool `github` and provider `agentharness`, which accept only `mohitpg/AgentHarness`. Service account `gh-deployer` gets `artifactregistry.writer` on the repository and `container.developer` on the project |
| `addons` | cert-manager, the CloudNativePG operator and the Barman Cloud plugin (in `cnpg-system`) |
| `sandbox` | The [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox) controller, and per env a namespace `agentharness-sandboxes-<env>` with the [`agentharness-sandbox`](../helm/agentharness-sandbox) chart: the runner's permissions there, network policies and a quota |
| `observability` | OpenObserve (`openobserve-standalone` chart) in `observability`, with its root user taken from the secret `openobserve-root` |
| `data` | The [`agentharness-data`](../helm/agentharness-data) chart in each env namespace: Postgres + pgvector and Redis |
| `summary` | Prints the GitHub variables and secrets to set |

Each step is safe to re-run. It creates only what's missing and never regenerates
an existing password.

## Run it

Use [Cloud Shell](https://shell.cloud.google.com), which already has gcloud,
kubectl, helm and openssl. On your own machine you need the same tools plus
`gke-gcloud-auth-plugin` (`gcloud components install gke-gcloud-auth-plugin`).
Your account needs Owner on the project, or equivalent IAM admin rights.

```bash
git clone https://github.com/mohitpg/AgentHarness && cd AgentHarness
PROJECT_ID=<your-project> bash infra/gcp/bootstrap.sh
```

To re-run a single step, name it, for example
`PROJECT_ID=<your-project> bash infra/gcp/bootstrap.sh data summary`. Optional
settings (region, chart version pins, OpenObserve root email and password) are
listed at the top of the script.

## Then, in GitHub

1. Create the environments `dev` and `production`. Add required reviewers to
   `production` if you want an approval gate.
2. Set the variables `GCP_PROJECT`, `GCP_REGION`, `WIF_PROVIDER` and `DEPLOYER_SA`
   at repository level. Set `API_HOST` per environment. The `summary` step prints
   every value. Per environment, set `AUTH_ALLOWED_EMAILS` (comma-separated):
   signed-in users run models on your key, so leave it empty only for a
   private deployment. Optionally set `AUTH_ADMIN_EMAILS` (do it for
   `production`, or the first person to sign in becomes admin),
   `USER_SPEND_LIMIT_USD` (per user, per 30 days), and `GKE_CLUSTER` if the
   cluster isn't named `agentharness`.
3. In each environment, add the secrets `SECRET_KEY` and `CREDENTIALS_KEY`
   (required, different for dev and prod: `openssl rand -hex 32`),
   `OPENROUTER_API_KEY`, `SERPER_API_KEY`, `GOOGLE_CLIENT_ID`,
   `GOOGLE_CLIENT_SECRET`, `OPENOBSERVE_AUTH_TOKEN`, and the GitHub App's
   `GH_APP_ID`, `GH_APP_SLUG`, `GH_APP_CLIENT_ID`, `GH_APP_CLIENT_SECRET` and
   `GH_APP_PRIVATE_KEY` (the PEM as is). GitHub reserves the `GITHUB_` prefix, so
   the deploy workflow maps these to the app's `GITHUB_*` settings.

### Sandboxes

Each repository session runs in its own gVisor pod in `agentharness-sandboxes-<env>`.
The pod starts on the session's first run (a few minutes if the cluster has to
add a node), goes away after 30 idle minutes, and comes back with its files on
the next message. Autopilot bills the pod only while it runs; its 10 GiB disk is
billed until the session has been idle for 7 days and the sandbox is deleted.

A cluster set up before this existed needs two steps **before** the next deploy:

```bash
PROJECT_ID=<your-project> bash infra/gcp/bootstrap.sh identity sandbox
```

To look at sandboxes, or to turn them off (`runner.sandboxProvider: none` in the
chart values refuses repository sessions with a clear message):

```bash
kubectl -n agentharness-sandboxes-dev get sandboxes,pods,pvc
kubectl -n agentharness-dev exec deploy/egress -- tail /var/log/squid/access.log   # allowlist hits and refusals
```

## Deploying by hand (before the workflows exist)

Build and push the images. The api and runner ones are named after their package
without the `agentharness-` prefix:

```bash
gcloud auth configure-docker us-central1-docker.pkg.dev
REG=us-central1-docker.pkg.dev/$PROJECT_ID/agentharness
TAG=sha-$(git rev-parse --short HEAD)
for img in api runner; do
  docker build -f infra/docker/python.Dockerfile --build-arg PACKAGE=agentharness-$img -t $REG/$img:$TAG . &&
  docker push $REG/$img:$TAG
done
docker build -f infra/docker/sandbox.Dockerfile -t $REG/sandbox:$TAG . &&
docker push $REG/sandbox:$TAG
```

Create the app secret from an env file that is never committed (one `KEY=value`
per line, with the keys listed above under their app names, e.g. `GITHUB_APP_ID`,
and the PEM on one line with literal `\n`):

```bash
kubectl -n agentharness-dev create secret generic agentharness-secrets --from-env-file=secrets.dev.env
```

Then install the chart:

```bash
helm upgrade --install agentharness infra/helm/agentharness -n agentharness-dev \
  -f infra/helm/agentharness/values-dev.yaml \
  --set gcp.project=$PROJECT_ID --set gcp.region=us-central1 \
  --set ingress.host=dev-api.<ip-dashed>.sslip.io --set image.tag=$TAG \
  --rollback-on-failure --wait --timeout 15m
```

The first deploy's certificate takes 15–60 minutes. Check it with
`kubectl -n agentharness-dev describe managedcertificate api`. Until it's `Active`,
HTTPS fails and HTTP redirects to it.

## Day to day

Port-forwards for the tools without a public endpoint:

```bash
kubectl -n observability port-forward svc/openobserve 5080       # traces, logs, metrics: orgs dev and prod
kubectl -n agentharness-dev exec -it agentharness-pg-1 -- psql agentharness   # psql as the postgres superuser
```

Backups:

```bash
kubectl -n agentharness-prod get scheduledbackups,backups
```

The [cnpg kubectl plugin](https://cloudnative-pg.io/documentation/current/kubectl-plugin/)
command `kubectl cnpg status agentharness-pg -n agentharness-prod` shows the state of WAL
archiving and the last backup.

To restore, create a new Cluster that bootstraps from the `ObjectStore`. See the
Barman Cloud plugin's recovery docs. Restoring in place isn't supported.

The data chart is upgraded only by hand, with the `data` step or the
`helm upgrade` command at the top of its `values.yaml`. Its StatefulSets' volume
sizes are fixed when they're created. To grow one, edit its PVC.

## Pausing

To stop paying for compute between sessions, [`stop.sh`](stop.sh) scales every
Deployment and StatefulSet to zero, suspends the sandboxes and hibernates the
Postgres clusters. Volumes,
secrets, IPs and the Ingress stay, so `resume` is back in a few minutes:

```bash
PROJECT_ID=<your-project> bash infra/gcp/stop.sh            # pause dev and prod
PROJECT_ID=<your-project> bash infra/gcp/stop.sh resume
PROJECT_ID=<your-project> ENVS=dev bash infra/gcp/stop.sh   # just dev
```

While paused you still pay for the disks, static IPs, the load balancers'
forwarding rules and storage. The cluster fee is covered by the GKE free tier
for one cluster. Resume before deploying: a deploy brings the app pods back but
not Postgres.

## Tearing down

Delete the namespaces first. That releases the load balancers and the volumes'
disks, which deleting the cluster alone can leave behind:

```bash
kubectl delete namespace agentharness-sandboxes-dev agentharness-sandboxes-prod   # while the controller still runs
kubectl delete namespace agentharness-dev agentharness-prod observability
gcloud container clusters delete agentharness --region us-central1
gcloud compute addresses delete agentharness-dev-ip agentharness-prod-ip --global
gcloud storage rm -r gs://$PROJECT_ID-agentharness-uploads-dev gs://$PROJECT_ID-agentharness-uploads-prod \
  gs://$PROJECT_ID-agentharness-pg-backups-dev gs://$PROJECT_ID-agentharness-pg-backups-prod
gcloud artifacts repositories delete agentharness --location us-central1
gcloud compute disks list   # check nothing is left
```
