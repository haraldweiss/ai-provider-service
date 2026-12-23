"""Retirement must stop discovery, saved credentials and all outbound Cline calls."""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest


def test_fresh_process_defaults_off_without_test_opt_in():
    env = dict(os.environ)
    env.pop('CLINE_ENABLED', None)
    env['PYTHON_DOTENV_DISABLED'] = '1'
    script = '''
from config import Config
from providers import PROVIDER_REGISTRY, get_client
from providers.cline import ClineClient
assert Config.CLINE_ENABLED is False
assert 'cline' not in PROVIDER_REGISTRY
for create in (lambda: get_client('cline', {'api_key': 'disposable-test-key'}),
               lambda: ClineClient({'api_key': 'disposable-test-key'})):
    try:
        create()
    except ValueError as error:
        assert 'disabled' in str(error)
    else:
        raise AssertionError('disabled provider accepted a credential')
from provider_docs import PROVIDER_DOC_SOURCES
assert not any(s['id'].startswith('cline-') for s in PROVIDER_DOC_SOURCES)
print('retired')
'''
    result = subprocess.run([sys.executable, '-c', script], env=env,
                            cwd=Path(__file__).parents[1], text=True,
                            capture_output=True, check=True)
    assert result.stdout.strip() == 'retired'


@pytest.fixture
def disabled(monkeypatch):
    from config import Config
    from providers import PROVIDER_REGISTRY
    monkeypatch.setattr(Config, 'CLINE_ENABLED', False)
    monkeypatch.delitem(PROVIDER_REGISTRY, 'cline', raising=False)


def test_saved_key_is_not_decrypted_or_used(app, disabled):
    from storage.models import ProviderConfig
    from database import db
    from dispatcher import _load_config, _execute
    row = ProviderConfig(user_id='retirement-test', provider_id='cline',
                         config_encrypted='unreadable-retained-credential')
    db.session.add(row)
    db.session.commit()
    with patch.object(ProviderConfig, 'get_config', side_effect=AssertionError('decrypted')):
        assert _load_config('retirement-test', 'cline') is None
        with pytest.raises(ValueError):
            _execute('retirement-test', 'cline', 'old-model', [], 16)
        with pytest.raises(ValueError, match='disabled'):
            _execute('retirement-test', 'cline', 'old-model', [], 16,
                     config_override={'api_key': 'disposable-test-key'})


def test_authenticated_discovery_and_settings_reject_retired_provider(client, disabled):
    headers = {'Authorization': 'Bearer test-token'}
    response = client.get('/providers?user_id=retirement-test', headers=headers)
    assert response.status_code == 200
    payload = response.get_json()
    assert 'cline' not in [p['id'] for p in payload['providers']]
    assert 'cline' not in [p['id'] for p in payload['hidden_providers']]
    response = client.post('/configs/retirement-test/cline', headers=headers,
                           json={'config': {'api_key': 'disposable-test-key'}})
    assert response.status_code == 400
    assert response.get_json()['error'] == 'Unbekannter Provider: cline'
    from storage.models import ProviderConfig
    assert ProviderConfig.query.filter_by(
        user_id='retirement-test', provider_id='cline').first() is None


@pytest.mark.parametrize('command', ['check-cline-catalog', 'update-cline-catalog'])
def test_catalog_commands_do_not_fetch_or_notify(app, disabled, command):
    with patch('cli.urllib.request.urlopen', side_effect=AssertionError('outbound HTTP')):
        result = app.test_cli_runner().invoke(args=[command])
    assert result.exit_code == 0
    assert 'disabled' in result.output


def test_host_monitor_has_no_retired_sources():
    import importlib.util
    script = Path(__file__).parents[1] / 'scripts/check_provider_docs.py'
    spec = importlib.util.spec_from_file_location('retirement_monitor', script)
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    assert len(monitor.SOURCES) == 10
    assert not any(s['id'].startswith('cline-') for s in monitor.SOURCES)
