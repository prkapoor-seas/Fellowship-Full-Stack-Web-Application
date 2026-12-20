# Minikube releases

Minikube uses Docker Desktop as its driver, but its images and PostgreSQL data
are separate from Docker Compose. The release tool builds web and analytics
images tagged with the current Git commit (`git-<sha>`) inside Minikube. Stable,
mailer, and analytics use images from the same commit. A canary starts at 0%
traffic, so you can check it before enabling the Ingress split.

Run commands from the repository root. Commit changes in `web/` and
`analytics/` before building a release. The tool refuses an uncommitted Docker
build context. It also refuses a canary while stable still uses SQLite.

## Start Minikube

Open Docker Desktop, then run:

```bash
minikube start --driver=docker
minikube addons enable ingress
kubectl config current-context   # should print minikube
```

Before releasing the background worker to an existing PostgreSQL cluster,
apply its additive migration and set `APP_BASE_URL` in `labsatyale-secrets` to
the public HTTPS site origin used in password-reset links:

```bash
kubectl exec -i deployment/postgres -- psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/007_background_jobs.sql
```

The release tool deploys `calendar-worker` with the same web image. During a
canary, it runs the candidate worker against the shared database so calendar
jobs can be tested before promotion.

## Move an existing SQLite cluster to PostgreSQL

The Docker Compose migration did **not** move the Minikube volumes. Back up the
old `web-data` and `analytics-data` PVCs before switching stable. The old
SQLite pods must stop writing while those backups are made.

```bash
kubectl delete -f k8s/canary/web-canary.yaml --ignore-not-found
kubectl scale deployment/web-stable deployment/analytics --replicas=0
# If deployment/message-mailer exists, scale it to 0 too.
kubectl get pods -l app=web,track=stable
kubectl get pods -l app=analytics
```

Wait until the old web and analytics pods have disappeared (and the mailer pod,
if present). Then mount their volumes read-only and make backup files:

```bash
kubectl apply -f k8s/migration/sqlite-export.yaml
kubectl wait --for=condition=Ready pod/sqlite-export --timeout=120s
kubectl exec sqlite-export -- python -c "import sqlite3; s=sqlite3.connect('file:/old-web/labsatyale.sqlite?mode=ro',uri=True); t=sqlite3.connect('/tmp/web.sqlite'); s.backup(t); t.close(); s.close()"
kubectl exec sqlite-export -- python -c "import sqlite3; s=sqlite3.connect('file:/old-analytics/ab_events.sqlite?mode=ro',uri=True); t=sqlite3.connect('/tmp/analytics.sqlite'); s.backup(t); t.close(); s.close()"
kubectl exec sqlite-export -- cat /tmp/web.sqlite > /private/tmp/labsatyale-minikube-web.sqlite
kubectl exec sqlite-export -- cat /tmp/analytics.sqlite > /private/tmp/labsatyale-minikube-analytics.sqlite
kubectl delete -f k8s/migration/sqlite-export.yaml
```

Keep both backup files. The migration script supports the older Minikube schema:
missing messaging, AI cache, and Elo tables start empty, and legacy class years
are converted to minimum standings. Existing rows and résumé bytes are
verified as they are copied.

Add `POSTGRES_PASSWORD` and `APP_SECRET_KEY` to your local `.env`. Refresh the
existing Secret and create the schema ConfigMap. The commands work whether the
resources already exist or not, and do not print their values.

```bash
kubectl create secret generic labsatyale-secrets --from-env-file=.env --dry-run=client -o yaml | kubectl apply -f -
kubectl create configmap postgres-schema \
  --from-file=k8s-init.sql=postgres/k8s-init.sql \
  --from-file=web.sql=postgres/schemas/web.sql \
  --from-file=analytics.sql=postgres/schemas/analytics.sql \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f k8s/postgres.yaml
kubectl rollout status deployment/postgres
```

If the PostgreSQL PVC already contains data, keep its existing password; the
Secret alone cannot change the stored database password. The transfer script
requires empty PostgreSQL tables and refuses to overwrite existing rows.

In one terminal, run:

```bash
kubectl port-forward svc/postgres 5433:5432
```

In another terminal, run:

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --web-sqlite /private/tmp/labsatyale-minikube-web.sqlite \
  --analytics-sqlite /private/tmp/labsatyale-minikube-analytics.sqlite \
  --port 5433
```

After every table verifies, deploy the PostgreSQL stable release. This builds
fresh Minikube images from one committed Git revision and updates the web,
analytics, and mailer Deployments together:

```bash
python scripts/minikube_release.py stable
```

For a brand-new installation with an intentionally empty database, use
`python scripts/minikube_release.py stable --allow-empty` instead.

Check the stable service directly before using the canary:

```bash
kubectl port-forward svc/web-stable 8081:80
```

Open `http://localhost:8081` in a browser. Check login, fellowships,
applications, messages, résumé downloads, and the analytics dashboard.
`X-App-Version` should show the Git image tag. Keep the SQLite backups until
you have verified the migrated data.

## Release a canary

Commit the proposed code first, then run:

```bash
python scripts/minikube_release.py canary
kubectl port-forward svc/web-canary 8082:80
```

Open `http://localhost:8082` and check the changed route and authenticated
workflow. The canary Ingress remains at 0% during this direct check. When it is
ready for real traffic, run:

```bash
kubectl annotate ingress web-canary --overwrite nginx.ingress.kubernetes.io/canary-weight=10
```

To observe the split through NGINX Ingress on macOS, run `minikube tunnel` in
another terminal, map `labsatyale.local` to `127.0.0.1` in `/etc/hosts`, and
check the `X-App-Version` response header. `kubectl port-forward` does not need
the tunnel.

To stop the canary before promotion, run
`python scripts/minikube_release.py stop-canary`. This restores the stable
worker image and removes the canary. To promote it, stay on the same
Git commit used to build the canary and run:

```bash
python scripts/minikube_release.py promote
```

Promotion updates stable, mailer, and analytics to the same commit-tagged
images, waits for their rollouts, then removes the canary. A code rollback does
not undo a database schema change, so database changes must remain compatible
with both web versions during a canary release.
