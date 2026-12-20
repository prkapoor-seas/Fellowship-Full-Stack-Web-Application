"""Release safety checks that do not touch a Kubernetes cluster."""

from pathlib import Path

import pytest
import yaml

from scripts import minikube_release as release
from scripts.migrate_sqlite_to_postgres import with_legacy_standings


def test_commit_tag_is_used_for_both_web_releases_and_analytics():
    tag = 'git-0123456789ab'
    for file, deployment in (
        ('k8s/web-stable.yaml', 'web-stable'),
        ('k8s/canary/web-canary.yaml', 'web-canary'),
        ('k8s/analytics.yaml', 'analytics'),
        ('k8s/message-mailer.yaml', 'message-mailer'),
        ('k8s/calendar-worker.yaml', 'calendar-worker'),
    ):
        rendered = release.render(Path(file), tag)
        document = next(doc for doc in yaml.safe_load_all(rendered)
                        if doc['kind'] == 'Deployment')
        assert document['metadata']['name'] == deployment
        container = document['spec']['template']['spec']['containers'][0]
        expected = 'labsatyale-analytics:' if deployment == 'analytics' else 'labsatyale-web:'
        assert container['image'] == expected + tag
        if deployment.startswith('web-'):
            assert next(env['value'] for env in container['env']
                        if env['name'] == 'APP_VERSION') == tag
        if deployment == 'web-canary':
            ingress = next(doc for doc in yaml.safe_load_all(rendered)
                           if doc['kind'] == 'Ingress')
            assert ingress['metadata']['annotations']['nginx.ingress.kubernetes.io/canary-weight'] == '0'


def test_images_are_built_from_committed_files(monkeypatch):
    built = []

    def fake_command(*args, **kwargs):
        context = Path(args[-1])
        assert (context / 'Dockerfile').is_file()
        assert (context / 'requirements.txt').is_file()
        built.append((args[4], context.name))

    monkeypatch.setattr(release, 'command', fake_command)
    release.build_images('git-0123456789ab')
    assert built == [
        ('labsatyale-web:git-0123456789ab', 'web'),
        ('labsatyale-analytics:git-0123456789ab', 'analytics'),
    ]


def test_legacy_sqlite_stable_is_rejected(monkeypatch):
    old_stable = {
        'spec': {'template': {'spec': {
            'containers': [{'image': 'labsatyale-web:v1', 'env': [],
                            'volumeMounts': [{'mountPath': '/data'}]}],
            'initContainers': [{'name': 'seed-db'}],
        }}}
    }
    monkeypatch.setattr(release, 'kubectl_object', lambda *_: old_stable)
    with pytest.raises(release.ReleaseError, match='still on SQLite'):
        release.require_stable_on_postgres()


def test_stable_requires_analytics_and_mailer_from_same_commit(monkeypatch):
    def deployment(image, key, value, version=None):
        env = [{'name': key, 'value': value}]
        if version:
            env.append({'name': 'APP_VERSION', 'value': version})
        return {'spec': {'template': {'spec': {
            'containers': [{'image': image, 'env': env}],
        }}}}

    tag = 'git-0123456789ab'
    objects = {
        'web-stable': deployment('labsatyale-web:' + tag, 'DATABASE_URL',
                                 'postgresql://example', tag),
        'analytics': deployment('labsatyale-analytics:git-older',
                                'ANALYTICS_DATABASE_URL', 'postgresql://example'),
        'message-mailer': deployment('labsatyale-web:' + tag, 'DATABASE_URL',
                                     'postgresql://example'),
    }
    monkeypatch.setattr(release, 'kubectl_object', lambda kind, name: objects[name])
    with pytest.raises(release.ReleaseError, match='Analytics image'):
        release.require_stable_on_postgres()


def test_existing_canary_traffic_is_disabled_before_replacement(monkeypatch):
    calls = []
    monkeypatch.setattr(release, 'require_minikube_postgres', lambda: None)
    monkeypatch.setattr(release, 'require_stable_on_postgres', lambda: None)
    monkeypatch.setattr(release, 'build_images', lambda tag: calls.append('build'))
    monkeypatch.setattr(release, 'apply_manifests',
                        lambda paths, tag: calls.append('apply'))
    monkeypatch.setattr(release, 'command',
                        lambda *args, **kwargs: calls.append(' '.join(args)))
    monkeypatch.setattr(release, 'kubectl_object', lambda kind, name, **kwargs: (
        {'spec': {'template': {'spec': {'containers': [{
            'image': 'labsatyale-web:git-0123456789ab',
            'env': [{'name': 'APP_VERSION', 'value': 'git-0123456789ab'}],
        }]}}}} if kind == 'deployment' else
        {'metadata': {'annotations': {'nginx.ingress.kubernetes.io/canary-weight': '0'}}}
    ))
    release.deploy_canary('git-0123456789ab')
    assert 'canary-weight=0' in calls[0]
    assert calls.index('build') < calls.index('apply')
    assert any('canary-weight=0' in call for call in calls[calls.index('apply') + 1:])


def test_stopping_canary_restores_stable_calendar_worker(monkeypatch):
    calls = []
    monkeypatch.setattr(release, 'require_minikube_postgres', lambda: None)
    monkeypatch.setattr(release, 'require_stable_on_postgres',
                        lambda: {'spec': {'template': {'spec': {'containers': [{
                            'env': [{'name': 'APP_VERSION', 'value': 'git-stable'}]
                        }]}}}})
    monkeypatch.setattr(release, 'apply_manifests',
                        lambda paths, tag: calls.append((str(paths[0]), tag)))
    monkeypatch.setattr(release, 'command',
                        lambda *args, **kwargs: calls.append(' '.join(args)))
    release.stop_canary()
    assert calls[0] == ('k8s/calendar-worker.yaml', 'git-stable')
    assert calls[-1].startswith('kubectl delete -f k8s/canary/web-canary.yaml')


def test_legacy_eligibility_is_preserved_during_copy():
    columns, rows = with_legacy_standings(
        'fellowships', ['fellowship_id', 'class_years'],
        [(1, '2026,2027'), (2, '2026,2027,2028,2029')],
    )
    assert columns[-1] == 'minimum_standing_rank'
    assert [row[-1] for row in rows] == [3, 1]
    columns, rows = with_legacy_standings(
        'students', ['net_id', 'class_year'], [('one', 2026), ('two', 2027)],
    )
    assert columns[-1] == 'academic_standing'
    assert [row[-1] for row in rows] == ['Senior', 'Junior']
    with pytest.raises(RuntimeError, match='Unknown legacy fellowship'):
        with_legacy_standings('fellowships', ['class_years'], [('2035',)])
