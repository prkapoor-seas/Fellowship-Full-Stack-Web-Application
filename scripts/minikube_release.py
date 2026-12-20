"""Build and deploy commit-tagged Minikube releases from the repository root.

The PostgreSQL cutover is a separate step. This tool refuses to mix the old
SQLite pods with a PostgreSQL release and never gives a new canary traffic
before its rollout has completed.
"""

import argparse
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDER = 'SET_BY_RELEASE_SCRIPT'


class ReleaseError(RuntimeError):
    pass


def command(*args, input_text=None, capture=False):
    result = subprocess.run(
        args, input=input_text, text=True, cwd=ROOT, check=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    return result.stdout if capture else None


def commit_tag():
    changes = command('git', 'status', '--porcelain', '--', 'web', 'analytics', capture=True)
    if changes.strip():
        raise ReleaseError('Commit changes in web/ and analytics/ before building release images.')
    sha = command('git', 'rev-parse', '--verify', 'HEAD', capture=True).strip()
    if len(sha) != 40:
        raise ReleaseError('Could not identify the current Git commit.')
    return 'git-' + sha[:12]


def render(path, tag):
    source = (ROOT / path).read_text()
    if path.name in ('web-stable.yaml', 'web-canary.yaml', 'message-mailer.yaml',
                     'calendar-worker.yaml'):
        image = 'labsatyale-web:' + PLACEHOLDER
        if source.count(image) != 1:
            raise ReleaseError(f'Expected one web image placeholder in {path}')
        source = source.replace(image, 'labsatyale-web:' + tag)
    elif path.name == 'analytics.yaml':
        image = 'labsatyale-analytics:' + PLACEHOLDER
        if source.count(image) != 1:
            raise ReleaseError(f'Expected one analytics image placeholder in {path}')
        source = source.replace(image, 'labsatyale-analytics:' + tag)

    if path.name in ('web-stable.yaml', 'web-canary.yaml'):
        version = 'value: ' + PLACEHOLDER
        if source.count(version) != 1:
            raise ReleaseError(f'Expected one version placeholder in {path}')
        source = source.replace(version, 'value: ' + tag)
    if path.name == 'web-canary.yaml' and 'canary-weight: "0"' not in source:
        raise ReleaseError('Canary must begin at zero traffic.')
    if PLACEHOLDER in source:
        raise ReleaseError(f'Unrendered release placeholder in {path}')
    return source


def kubectl_object(kind, name, *, missing_ok=False):
    try:
        raw = command('kubectl', 'get', kind, name, '-o', 'json', capture=True)
    except subprocess.CalledProcessError:
        if missing_ok:
            return None
        raise ReleaseError(f'Missing Kubernetes {kind}/{name}.') from None
    return json.loads(raw)


def env_value(deployment, key):
    container = deployment['spec']['template']['spec']['containers'][0]
    return next((item.get('value') for item in container.get('env', [])
                 if item['name'] == key), None)


def image(deployment):
    return deployment['spec']['template']['spec']['containers'][0]['image']


def require_minikube_postgres(*, allow_empty=False):
    if command('kubectl', 'config', 'current-context', capture=True).strip() != 'minikube':
        raise ReleaseError('Select the minikube Kubernetes context first.')
    secret = kubectl_object('secret', 'labsatyale-secrets')
    if 'POSTGRES_PASSWORD' not in secret.get('data', {}):
        raise ReleaseError('Update labsatyale-secrets with POSTGRES_PASSWORD before deploying.')
    kubectl_object('configmap', 'postgres-schema')
    kubectl_object('service', 'postgres')
    command('kubectl', 'rollout', 'status', 'deployment/postgres', '--timeout=60s')
    count = command(
        'kubectl', 'exec', 'deployment/postgres', '-c', 'postgres', '--',
        'psql', '-w', '-U', 'labsatyale', '-d', 'labsatyale', '-At',
        '-c', 'SELECT count(*) FROM users', capture=True,
    ).strip()
    if not count.isdecimal():
        raise ReleaseError('Could not verify the PostgreSQL users table.')
    if int(count) == 0 and not allow_empty:
        raise ReleaseError('PostgreSQL has no users. Transfer and verify data before releasing.')
    analytics_count = command(
        'kubectl', 'exec', 'deployment/postgres', '-c', 'postgres', '--',
        'psql', '-w', '-U', 'labsatyale', '-d', 'labsatyale_analytics', '-At',
        '-c', 'SELECT count(*) FROM ab_events', capture=True,
    ).strip()
    if not analytics_count.isdecimal():
        raise ReleaseError('Could not verify the PostgreSQL analytics database.')


def require_stable_on_postgres():
    stable = kubectl_object('deployment', 'web-stable')
    spec = stable['spec']['template']['spec']
    if not (env_value(stable, 'DATABASE_URL') or '').startswith('postgresql://'):
        raise ReleaseError('Stable is still on SQLite. Complete the PostgreSQL cutover first.')
    if spec.get('initContainers') or any(
        mount['mountPath'] == '/data'
        for container in spec['containers'] for mount in container.get('volumeMounts', [])
    ):
        raise ReleaseError('Stable still mounts SQLite data. Complete the PostgreSQL cutover first.')
    version = env_value(stable, 'APP_VERSION')
    if image(stable) != 'labsatyale-web:' + str(version) or not str(version).startswith('git-'):
        raise ReleaseError('Stable image and APP_VERSION must have the same commit tag.')
    analytics = kubectl_object('deployment', 'analytics')
    mailer = kubectl_object('deployment', 'message-mailer')
    if not (env_value(analytics, 'ANALYTICS_DATABASE_URL') or '').startswith('postgresql://'):
        raise ReleaseError('Analytics is still on SQLite.')
    if not (env_value(mailer, 'DATABASE_URL') or '').startswith('postgresql://'):
        raise ReleaseError('The message mailer is still on SQLite.')
    if image(analytics) != 'labsatyale-analytics:' + version:
        raise ReleaseError('Analytics image does not match the stable Git commit.')
    if image(mailer) != 'labsatyale-web:' + version:
        raise ReleaseError('Mailer image does not match the stable Git commit.')
    command('kubectl', 'rollout', 'status', 'deployment/web-stable', '--timeout=60s')
    command('kubectl', 'rollout', 'status', 'deployment/analytics', '--timeout=60s')
    command('kubectl', 'rollout', 'status', 'deployment/message-mailer', '--timeout=60s')
    return stable


def require_legacy_writers_stopped():
    for name, key in (('web-stable', 'DATABASE_URL'),
                      ('analytics', 'ANALYTICS_DATABASE_URL'),
                      ('message-mailer', 'DATABASE_URL'),
                      ('calendar-worker', 'DATABASE_URL')):
        deployment = kubectl_object('deployment', name, missing_ok=True)
        if deployment and env_value(deployment, key) is None and deployment['spec'].get('replicas', 1):
            raise ReleaseError(f'Scale legacy {name} to zero after backing up SQLite data.')
    if kubectl_object('deployment', 'web-canary', missing_ok=True):
        raise ReleaseError('Remove the canary before the stable PostgreSQL cutover.')


def build_images(tag):
    # Build from Git's committed tree, so ignored or untracked local files
    # cannot silently change an image carrying a commit-derived tag.
    with tempfile.TemporaryDirectory(prefix='labsatyale-release-') as directory:
        for service in ('web', 'analytics'):
            archive = subprocess.run(
                ('git', 'archive', '--format=tar', 'HEAD', service),
                cwd=ROOT, check=True, stdout=subprocess.PIPE,
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as files:
                files.extractall(directory, filter='data')
            command('minikube', 'image', 'build', '-t',
                    f'labsatyale-{service}:{tag}', str(Path(directory) / service))


def apply_manifests(paths, tag):
    manifest = '\n---\n'.join(render(path, tag).rstrip() for path in paths) + '\n'
    command('kubectl', 'apply', '-f', '-', input_text=manifest)


def deploy_stable(tag, *, allow_empty=False):
    require_minikube_postgres(allow_empty=allow_empty)
    require_legacy_writers_stopped()
    build_images(tag)
    apply_manifests([
        Path('k8s/analytics.yaml'), Path('k8s/message-mailer.yaml'),
        Path('k8s/calendar-worker.yaml'), Path('k8s/web-stable.yaml'),
    ], tag)
    command('kubectl', 'rollout', 'status', 'deployment/analytics', '--timeout=120s')
    command('kubectl', 'rollout', 'status', 'deployment/web-stable', '--timeout=120s')
    command('kubectl', 'rollout', 'status', 'deployment/message-mailer', '--timeout=120s')
    command('kubectl', 'rollout', 'status', 'deployment/calendar-worker', '--timeout=120s')
    command('kubectl', 'apply', '-f', 'k8s/ingress.yaml')
    print(f'Stable release {tag} is running. Verify login, fellowships, applications, and messages.')


def deploy_canary(tag):
    require_minikube_postgres()
    require_stable_on_postgres()
    if kubectl_object('ingress', 'web-canary', missing_ok=True):
        command('kubectl', 'annotate', 'ingress', 'web-canary', '--overwrite',
                'nginx.ingress.kubernetes.io/canary-weight=0')
    build_images(tag)
    apply_manifests([Path('k8s/canary/web-canary.yaml'),
                     Path('k8s/calendar-worker.yaml')], tag)
    command('kubectl', 'annotate', 'ingress', 'web-canary', '--overwrite',
            'nginx.ingress.kubernetes.io/canary-weight=0')
    command('kubectl', 'rollout', 'status', 'deployment/web-canary', '--timeout=120s')
    command('kubectl', 'rollout', 'status', 'deployment/calendar-worker', '--timeout=120s')
    canary = kubectl_object('deployment', 'web-canary')
    if image(canary) != 'labsatyale-web:' + tag or env_value(canary, 'APP_VERSION') != tag:
        raise ReleaseError('Canary image and APP_VERSION do not match the Git commit.')
    ingress = kubectl_object('ingress', 'web-canary')
    if ingress['metadata'].get('annotations', {}).get(
            'nginx.ingress.kubernetes.io/canary-weight') != '0':
        raise ReleaseError('Canary Ingress is not at zero traffic.')
    print(f'Canary {tag} is ready at 0% traffic.')
    print('Check it with: kubectl port-forward svc/web-canary 8082:80')
    print('Then set 10%: kubectl annotate ingress web-canary --overwrite nginx.ingress.kubernetes.io/canary-weight=10')


def promote(tag):
    require_minikube_postgres()
    require_stable_on_postgres()
    canary = kubectl_object('deployment', 'web-canary')
    if image(canary) != 'labsatyale-web:' + tag or env_value(canary, 'APP_VERSION') != tag:
        raise ReleaseError('Checkout the same commit used to build the canary before promotion.')
    command('kubectl', 'rollout', 'status', 'deployment/web-canary', '--timeout=60s')
    apply_manifests([
        Path('k8s/analytics.yaml'), Path('k8s/message-mailer.yaml'),
        Path('k8s/calendar-worker.yaml'), Path('k8s/web-stable.yaml'),
    ], tag)
    for name in ('analytics', 'web-stable', 'message-mailer', 'calendar-worker'):
        command('kubectl', 'rollout', 'status', f'deployment/{name}', '--timeout=120s')
    command('kubectl', 'delete', '-f', 'k8s/canary/web-canary.yaml')
    print(f'Promoted {tag}; web, workers, and analytics now use images from the same commit.')


def stop_canary():
    require_minikube_postgres()
    stable = require_stable_on_postgres()
    stable_tag = env_value(stable, 'APP_VERSION')
    apply_manifests([Path('k8s/calendar-worker.yaml')], stable_tag)
    command('kubectl', 'rollout', 'status', 'deployment/calendar-worker', '--timeout=120s')
    command('kubectl', 'delete', '-f', 'k8s/canary/web-canary.yaml', '--ignore-not-found')
    print(f'Canary stopped; calendar worker restored to {stable_tag}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stable', 'canary', 'promote', 'stop-canary'))
    parser.add_argument('--allow-empty', action='store_true',
                        help='Allow an empty PostgreSQL database for a new installation (stable only)')
    args = parser.parse_args()
    if args.allow_empty and args.action != 'stable':
        parser.error('--allow-empty is only valid with stable')
    try:
        if args.action == 'stop-canary':
            stop_canary()
        elif args.action == 'stable':
            tag = commit_tag()
            deploy_stable(tag, allow_empty=args.allow_empty)
        elif args.action == 'canary':
            deploy_canary(commit_tag())
        else:
            promote(commit_tag())
    except (ReleaseError, subprocess.CalledProcessError) as exc:
        print(f'Release stopped: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
