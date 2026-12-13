# Deploying LabsAtYale on Minikube

The web, analytics, and mailer services use PostgreSQL. NGINX Ingress sends
`labsatyale.local` to the stable web service, with an optional weighted canary.
Stable and canary replicas share the same PostgreSQL database.

## Setup

```bash
minikube start --driver=docker
minikube addons enable ingress
minikube image build -t labsatyale-web:v1 web/
minikube image build -t labsatyale-analytics:v1 analytics/
```

Add `POSTGRES_PASSWORD` and `APP_SECRET_KEY` to `.env`. Create the Secret and the
schema ConfigMap before applying the Deployment. The PostgreSQL init script
creates both service databases on a new volume.

```bash
kubectl create secret generic labsatyale-secrets --from-env-file=.env
kubectl create configmap postgres-schema \
  --from-file=k8s-init.sql=postgres/k8s-init.sql \
  --from-file=web.sql=postgres/schemas/web.sql \
  --from-file=analytics.sql=postgres/schemas/analytics.sql
kubectl apply -f k8s/
kubectl rollout status deployment/postgres
kubectl rollout status deployment/analytics
kubectl rollout status deployment/web-stable
```

PostgreSQL data is held in the `postgres-data` PVC. Keep that PVC when changing
web or analytics images. The web application requires PostgreSQL; the old
`web-data` and `analytics-data` SQLite PVCs are not mounted by these manifests.

## Transfer existing SQLite data to Minikube

For an existing deployment, stop the web, analytics, mailer, and canary writers,
then take SQLite backups. Run the migration script against the empty PostgreSQL
databases through a local port forward. Use the same `POSTGRES_PASSWORD` in the
local `.env` that was loaded into the Kubernetes Secret.

```bash
kubectl scale deployment/web-stable deployment/analytics deployment/message-mailer --replicas=0
kubectl scale deployment/web-canary --replicas=0  # if the canary exists
kubectl port-forward svc/postgres 5433:5432
```

In another terminal, run `scripts/migrate_sqlite_to_postgres.py` with the two
SQLite backup paths and `--port 5433`. The script verifies every copied row and
refuses a nonempty destination. After it finishes, scale the Deployments back
up (stable 2, analytics 1, mailer 1). Keep the SQLite backups until you have
checked the site and analytics dashboard.

## Open the site

With the Docker driver on macOS, run `minikube tunnel` in a terminal, and map
`labsatyale.local` to `127.0.0.1` in `/etc/hosts`. Open
`http://labsatyale.local`. To inspect analytics, run
`kubectl port-forward svc/analytics 8000:8000` and open
`http://localhost:8000`.

## Canary release

```bash
minikube image build -t labsatyale-web:v2 web/
kubectl apply -f k8s/canary/
kubectl annotate ingress web-canary --overwrite nginx.ingress.kubernetes.io/canary-weight=10
```

Each web response has an `X-App-Version` header. To promote the canary:

```bash
kubectl set image deployment/web-stable web=labsatyale-web:v2
kubectl set env deployment/web-stable -c web APP_VERSION=v2
kubectl rollout status deployment/web-stable
kubectl delete -f k8s/canary/
```

Update the manifest image tags after promotion. The mailer image should be
updated alongside the web image. To roll back before promotion, delete the
canary manifest; stable and canary use the same database.
