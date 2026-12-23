"""Inactive oMLX must not be discovered, contacted, or consume saved settings."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest


@pytest.mark.parametrize('enabled', [False, True])
def test_fresh_process_omlx_opt_in_controls_discovery_and_health_polling(enabled):
    env = dict(os.environ)
    env.pop('OMLX_ENABLED', None)
    if enabled:
        env['OMLX_ENABLED'] = 'true'
    env['PYTHON_DOTENV_DISABLED'] = '1'
    script = '''
from config import Config
from providers import PROVIDER_REGISTRY, get_client
from providers.omlx import OmlxClient
from flask import Flask
import worker
enabled = EXPECTED
assert ('omlx' in PROVIDER_REGISTRY) is enabled
checked = []
worker._check_provider = checked.append
worker._tick(Flask(__name__))
assert ('omlx' in checked) is enabled
for create in (lambda: get_client('omlx', {'api_key': 'disposable-test-key'}),
               lambda: OmlxClient({'api_key': 'disposable-test-key'})):
    if enabled:
        assert isinstance(create(), OmlxClient)
    else:
        try:
            create()
        except ValueError as error:
            assert 'disabled' in str(error)
        else:
            raise AssertionError('inactive provider accepted a credential')
print('ok')
'''.replace('EXPECTED', repr(enabled))
    result = subprocess.run([sys.executable, '-c', script], env=env,
                            cwd=Path(__file__).parents[1], text=True,
                            capture_output=True, check=True)
    assert result.stdout.strip() == 'ok'


@pytest.fixture
def disabled(monkeypatch):
    from config import Config
    from providers import PROVIDER_REGISTRY
    from providers.omlx import Config as AdapterConfig
    monkeypatch.setattr(Config, 'OMLX_ENABLED', False, raising=False)
    monkeypatch.setattr(AdapterConfig, 'OMLX_ENABLED', False, raising=False)
    monkeypatch.delitem(PROVIDER_REGISTRY, 'omlx', raising=False)


def test_saved_settings_are_preserved_without_decryption_or_dispatch(app, disabled):
    from database import db
    from dispatcher import _execute, _load_config
    from storage.models import ProviderConfig
    row = ProviderConfig(user_id='inactive-test', provider_id='omlx',
                         config_encrypted='retained-encrypted-settings')
    db.session.add(row)
    db.session.commit()
    with patch.object(ProviderConfig, 'get_config', side_effect=AssertionError('decrypted')), \
            patch('requests.sessions.Session.request', side_effect=AssertionError('outbound HTTP')):
        assert _load_config('inactive-test', 'omlx') is None
        with pytest.raises(ValueError):
            _execute('inactive-test', 'omlx', 'saved-model', [], 16)
        with pytest.raises(ValueError, match='disabled'):
            _execute('inactive-test', 'omlx', 'saved-model', [], 16,
                     config_override={'api_key': 'disposable-test-key'})
    retained = ProviderConfig.query.filter_by(user_id='inactive-test', provider_id='omlx').one()
    assert retained.config_encrypted == 'retained-encrypted-settings'


def test_authenticated_routes_hide_and_reject_inactive_omlx(client, disabled):
    headers = {'Authorization': 'Bearer test-token'}
    response = client.get('/providers?user_id=inactive-test', headers=headers)
    assert response.status_code == 200
    payload = response.get_json()
    assert 'omlx' not in [p['id'] for p in payload['providers'] + payload['hidden_providers']]
    assert 'omlx' not in client.get('/health').get_json()['providers']
    assert client.get('/providers/omlx/models', headers=headers).status_code == 404
    assert client.get('/providers/omlx/health', headers=headers).status_code == 404
    response = client.post('/v1/chat/completions', headers=headers, json={
        'model': 'omlx/saved-model',
        'messages': [{'role': 'user', 'content': 'inactive provider probe'}],
    })
    assert response.status_code == 400
    assert response.get_json()['error']['message'] == 'Unknown provider: omlx'


def test_host_docs_collector_does_not_contact_inactive_omlx():
    script = Path(__file__).parents[1] / 'scripts/check_provider_docs.py'
    spec = importlib.util.spec_from_file_location('inactive_docs_monitor', script)
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)

    def fetch(url):
        assert 'jundot/omlx' not in url, 'inactive oMLX documentation was fetched'
        source = next(s for s in monitor.SOURCES if s['url'] == url)
        return '<p>Authorization ' + source['anchor'] + '</p>'

    with patch('cli._parse_opencode_pricing'):
        result = monitor.collect(fetcher=fetch)
    assert 'omlx' not in result['sources']
    assert len(result['sources']) == 10
    assert all(item['error'] is None for item in result['sources'].values())
