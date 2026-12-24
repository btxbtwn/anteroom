import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from test_seller_sessions import PROJECT_URL, USER_ID, jwks, signing_keys, session_token  # noqa: F401
from anteroom.hosted import create_app
from anteroom.models.conversation import Conversation

BOB = str(uuid.uuid4())


@pytest.fixture
def cloud(migrated_engine, jwks, monkeypatch):  # noqa: F811
    if migrated_engine.dialect.name != 'postgresql':
        pytest.skip('Hosted data routes require PostgreSQL')
    monkeypatch.setattr('anteroom.database.engine', migrated_engine)
    with TestClient(create_app(PROJECT_URL)) as client:
        yield client, migrated_engine


def headers(keys, user=USER_ID):
    return {'Authorization': 'Bearer ' + session_token(keys, sub=user)}


def test_draft_http_flow_is_private_and_rejects_stale_updates(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    assert client.get('/api/drafts').status_code == 401
    assert client.post('/api/drafts', json={'title':'No sign-in'}).status_code == 401
    created = client.post('/api/drafts', headers=alice, json={'title':'Vintage coat','notes':'Check measurements'})
    assert created.status_code == 201
    draft = created.json()
    assert 'user_id' not in draft
    assert draft['title'] == 'Vintage coat'
    assert client.get('/api/drafts', headers=bob).json() == []
    assert client.get('/api/drafts/'+draft['id'], headers=bob).status_code == 404
    body = {'title':'Edited coat','notes':'Ready for photos','expected_updated_at':draft['updated_at']}
    assert client.patch('/api/drafts/'+draft['id'], headers=bob, json=body).status_code == 404
    updated = client.patch('/api/drafts/'+draft['id'], headers=alice, json=body)
    assert updated.status_code == 200
    assert updated.json()['updated_at'] != draft['updated_at']
    assert client.patch('/api/drafts/'+draft['id'], headers=alice, json=body).status_code == 409
    assert client.get('/api/drafts/'+draft['id'], headers=alice).json()['notes'] == 'Ready for photos'
    assert client.get('/api/drafts', headers=alice).json()[0]['title'] == 'Edited coat'
    assert updated.headers['cache-control'] == 'no-store'
    with Session(engine) as db:
        assert db.get(Conversation, draft['id']).user_id == USER_ID
        assert db.get(Conversation, draft['id']).status == 'draft'


@pytest.mark.parametrize('extra', [{'user_id':BOB}, {'id':'chosen'}, {'status':'published'}, {'box_id':'foreign'}, {'listing_json':{}}])
def test_only_draft_text_can_be_supplied(cloud, signing_keys, extra):  # noqa: F811
    client, _engine = cloud
    response = client.post('/api/drafts', headers=headers(signing_keys), json={'title':'Coat', **extra})
    assert response.status_code == 422
    assert client.get('/api/drafts', headers=headers(signing_keys)).json() == []


def test_non_draft_records_are_not_exposed_or_editable(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    with Session(engine) as db:
        db.add(Conversation(id='sold-record', user_id=USER_ID, status='sold', title='Sold coat'))
        db.commit()
    assert client.get('/api/drafts', headers=headers(signing_keys)).json() == []
    assert client.get('/api/drafts/sold-record', headers=headers(signing_keys)).status_code == 404


def test_public_web_assets_do_not_expose_data_routes(jwks, tmp_path):  # noqa: F811
    (tmp_path/'assets').mkdir()
    (tmp_path/'assets'/'cloud-abc123.js').write_text('console.log("cloud")')
    (tmp_path/'assets'/'theme-boot.js').write_text('console.log("boot")')
    (tmp_path/'cloud.html').write_text('<!doctype html><title>Anteroom</title>')
    (tmp_path/'favicon.png').write_bytes(b'\x89PNG')
    (tmp_path/'favicon.ico').write_bytes(b'\x00\x00\x01\x00')
    (tmp_path/'apple-touch-icon.png').write_bytes(b'\x89PNG')
    (tmp_path/'og-image.png').write_bytes(b'\x89PNG')
    (tmp_path/'privacy.html').write_text('<!doctype html><title>Privacy</title>')
    (tmp_path/'terms.html').write_text('<!doctype html><title>Terms</title>')
    (tmp_path/'cross-listing.html').write_text('<!doctype html><title>Cross-Listing</title>')
    (tmp_path/'compare.html').write_text('<!doctype html><title>Compare</title>')
    (tmp_path/'mcp.html').write_text('<!doctype html><title>MCP</title>')
    (tmp_path/'faq.html').write_text('<!doctype html><title>FAQ</title>')
    (tmp_path/'llms.txt').write_text('# Anteroom\n')
    (tmp_path/'llms-full.txt').write_text('# Anteroom Full\n')
    (tmp_path/'404.html').write_text('<!doctype html><title>Page not found</title>')
    (tmp_path/'robots.txt').write_text('User-agent: *\nAllow: /\nSitemap: https://myanteroom.com/sitemap.xml\n')
    (tmp_path/'sitemap.xml').write_text('<?xml version="1.0" encoding="UTF-8"?><urlset/>')
    with TestClient(create_app(PROJECT_URL, web_dir=Path(tmp_path))) as client:
        assert client.get('/').status_code == 200
        # The browser fetches icons and social preview without a session.
        icon = client.get('/favicon.png')
        assert icon.status_code == 200
        assert icon.headers['content-type'] == 'image/png'
        ico = client.get('/favicon.ico')
        assert ico.status_code == 200
        assert ico.headers['content-type'] == 'image/x-icon'
        apple_icon = client.get('/apple-touch-icon.png')
        assert apple_icon.status_code == 200
        assert apple_icon.headers['content-type'] == 'image/png'
        og_image = client.get('/og-image.png')
        assert og_image.status_code == 200
        assert og_image.headers['content-type'] == 'image/png'
        # The Chrome Web Store listing and legal footers link privacy and terms; visitors have no session.
        privacy = client.get('/privacy')
        assert privacy.status_code == 200
        assert privacy.headers['content-type'].startswith('text/html')
        assert client.get('/privacy.html').status_code == 401
        terms = client.get('/terms')
        assert terms.status_code == 200
        assert terms.headers['content-type'].startswith('text/html')
        assert client.get('/terms.html').status_code == 401
        for public_path in ('/cross-listing', '/compare', '/mcp', '/faq'):
            page_resp = client.get(public_path)
            assert page_resp.status_code == 200
            assert page_resp.headers['content-type'].startswith('text/html')
            assert client.get(f'{public_path}.html').status_code == 401
        for llms_path in ('/llms.txt', '/llms-full.txt'):
            llms = client.get(llms_path)
            assert llms.status_code == 200
            assert llms.headers['content-type'].startswith('text/plain')
            assert 'Anteroom' in llms.text
        robots = client.get('/robots.txt')
        assert robots.status_code == 200
        assert robots.headers['content-type'].startswith('text/plain')
        sitemap = client.get('/sitemap.xml')
        assert sitemap.status_code == 200
        assert sitemap.headers['content-type'].startswith('application/xml')
        # Unknown browser navigations get a branded 404 page; API paths stay fail-closed 401.
        not_found = client.get('/does-not-exist', headers={'Accept': 'text/html,application/xhtml+xml'})
        assert not_found.status_code == 404
        assert not_found.headers['content-type'].startswith('text/html')
        assert 'Page not found' in not_found.text
        assert client.get('/api/does-not-exist', headers={'Accept': 'text/html'}).status_code == 401
        assert client.head('/').status_code == 405  # GET-only index, no SPA fallback.
        chunk = client.get('/assets/cloud-abc123.js')
        assert chunk.status_code == 200
        assert 'immutable' in chunk.headers['cache-control']
        boot = client.get('/assets/theme-boot.js')
        assert boot.status_code == 200
        assert boot.headers['cache-control'] == 'no-cache'
        for path in ['/api/drafts','/api/account','/api/conversations','/docs','/cloud.html','/api/health/']:
            assert client.get(path).status_code == 401
        assert client.post('/').status_code == 401
        assert client.get('/assets/../../hosted.py').status_code == 401
        policy = client.get('/').headers['content-security-policy']
        assert "frame-ancestors 'none'" in policy
        # Live updates arrive over Supabase Realtime's websocket; pinned to the
        # configured project origin rather than allowing arbitrary *.supabase.co projects.
        ws_origin = PROJECT_URL.replace('https://', 'wss://', 1)
        assert f"connect-src 'self' {PROJECT_URL} {ws_origin};" in policy
        assert f"img-src 'self' data: blob: {PROJECT_URL};" in policy
        assert '*.supabase.co' not in policy
        assert 'googletagmanager.com' not in policy
        assert 'clarity.ms' not in policy


def test_public_analytics_and_verification_meta_tags_and_csp(jwks, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / 'assets').mkdir()
    (tmp_path / 'cloud.html').write_text('<!doctype html><html><head><title>Anteroom</title></head><body></body></html>')
    monkeypatch.setenv('ANTEROOM_GA4_MEASUREMENT_ID', 'G-TEST12345')
    monkeypatch.setenv('ANTEROOM_CLARITY_PROJECT_ID', 'clarity99abc')
    monkeypatch.setenv('ANTEROOM_GOOGLE_SITE_VERIFICATION', 'google-token_123')
    monkeypatch.setenv('ANTEROOM_BING_SITE_VERIFICATION', 'BINGTOKEN456')
    monkeypatch.setenv('ANTEROOM_OPENAI_SITE_VERIFICATION', 'openai-verify-789')
    with TestClient(create_app(PROJECT_URL, web_dir=Path(tmp_path))) as client:
        resp = client.get('/')
        assert resp.status_code == 200
        assert '<meta name="google-site-verification" content="google-token_123" />' in resp.text
        assert '<meta name="msvalidate.01" content="BINGTOKEN456" />' in resp.text
        assert '<meta name="business-profile-verification" content="openai-verify-789" />' in resp.text
        assert '<meta name="anteroom-ga4-id" content="G-TEST12345" />' in resp.text
        assert '<meta name="anteroom-clarity-id" content="clarity99abc" />' in resp.text
        assert resp.text.index('anteroom-clarity-id') < resp.text.index('</head>')
        policy = resp.headers['content-security-policy']
        assert 'https://www.googletagmanager.com' in policy
        assert 'https://www.google-analytics.com' in policy
        assert 'https://www.clarity.ms' in policy
        assert 'https://scripts.clarity.ms' in policy
        assert 'https://*.clarity.ms' in policy
        assert 'https://c.bing.com' in policy


def test_public_analytics_and_verification_reject_invalid_env_values(jwks, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / 'assets').mkdir()
    (tmp_path / 'cloud.html').write_text('<!doctype html><html><head><title>Anteroom</title></head><body></body></html>')
    monkeypatch.setenv('ANTEROOM_GA4_MEASUREMENT_ID', '"><script>alert(1)</script>')
    monkeypatch.setenv('ANTEROOM_CLARITY_PROJECT_ID', 'bad id')
    monkeypatch.setenv('ANTEROOM_GOOGLE_SITE_VERIFICATION', '" onclick="alert(1)')
    with TestClient(create_app(PROJECT_URL, web_dir=Path(tmp_path))) as client:
        resp = client.get('/')
        assert resp.status_code == 200
        assert 'anteroom-ga4-id' not in resp.text
        assert 'anteroom-clarity-id' not in resp.text
        assert 'google-site-verification' not in resp.text
        policy = resp.headers['content-security-policy']
        assert 'googletagmanager.com' not in policy
        assert 'clarity.ms' not in policy


def test_missing_cloud_database_does_not_fall_back_to_local_data(jwks, signing_keys, monkeypatch, tmp_path):  # noqa: F811
    from anteroom.database import make_engine
    local = make_engine(f"sqlite:///{tmp_path / 'local.db'}")
    try:
        monkeypatch.setattr('anteroom.database.engine', local)
        with TestClient(create_app(PROJECT_URL)) as client:
            response = client.get('/api/drafts', headers=headers(signing_keys))
            assert response.status_code == 503
            assert response.json()['detail'] == 'The cloud database is not configured'
    finally:
        local.dispose()


def test_fresh_hosted_process_uses_writable_runtime_directory(tmp_path):
    """Match the non-root container: application resources are not writable."""
    import os
    import subprocess
    import sys

    resources = tmp_path / 'resources'
    resources.mkdir()
    web = tmp_path / 'web'
    (web / 'assets').mkdir(parents=True)
    (web / 'cloud.html').write_text('<title>Anteroom</title>')
    resources.chmod(0o555)
    runtime = tmp_path / 'runtime'
    env = dict(os.environ, ANTEROOM_RESOURCE_DIR=str(resources), ANTEROOM_DATA_DIR=str(runtime),
               ANTEROOM_WEB_DIR=str(web), SUPABASE_URL=PROJECT_URL)
    script = '''
from fastapi.testclient import TestClient
from anteroom.hosted import app
with TestClient(app) as client:
    assert client.get('/api/health').status_code == 200
    assert client.get('/').status_code == 200
    assert client.get('/api/drafts').status_code == 401
'''
    try:
        result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[2],
                                env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert runtime.is_dir()
        assert not (resources / 'data').exists()
    finally:
        resources.chmod(0o755)
