"""Hosted stderr output is sanitized independently of email delivery."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from anteroom.hosted import create_app
from anteroom.services import error_alerts

pytestmark = pytest.mark.hosted_logging


@pytest.mark.parametrize('name', ['anteroom.hosted', 'uvicorn.error', 'asyncio'])
def test_hosted_stderr_is_redacted_and_installed_once(monkeypatch, capsys, name):
    for parent in ('anteroom', 'uvicorn.error', 'asyncio'):
        logger = logging.getLogger(parent)
        monkeypatch.setattr(logger, 'handlers', [logging.StreamHandler()])
        monkeypatch.setattr(logger, 'propagate', True)
        monkeypatch.setattr(logger, 'level', logging.WARNING)
    # Stop after logging setup: no database, timers or external services needed.
    from anteroom import hosted

    def stop_startup(_loop):
        raise RuntimeError('startup reached logging setup')

    monkeypatch.setattr(hosted, 'give_threads', stop_startup)

    async def start():
        app = create_app()
        with pytest.raises(RuntimeError, match='startup reached logging setup'):
            async with app.router.lifespan_context(app):
                pass

    asyncio.run(start())
    asyncio.run(start())
    logger = logging.getLogger(name)
    secret = 'private-credential-12345'
    seller = 'seller-private-12345'
    private_title = 'Private seller listing title'
    context = error_alerts.request_context.set({
        'scope': {'state': {'seller': SimpleNamespace(user_id=seller)}, 'method': 'GET'}, 'request_id': 'request-test',
    })
    try:
        logger.info('not a warning')
        logger.warning('Slow response token=%s seller_id=%s for %s', secret, seller, seller)
        try:
            raise RuntimeError(f'database failed api_key={secret}\n[SQL: SELECT 1]\n'
                               f'[parameters: {{"title": "{private_title}"}}]')
        except RuntimeError:
            logger.exception('Request failed', extra={'seller_id': seller, 'payload': private_title})
    finally:
        error_alerts.request_context.reset(context)
    output = capsys.readouterr().err
    assert output.count('WARNING') == 1
    assert output.count('ERROR') == 1
    assert 'Slow response' in output
    assert 'Traceback (most recent call last)' in output
    assert 'RuntimeError: database failed' in output
    assert 'not a warning' not in output
    for private in (secret, seller, private_title):
        assert private not in output


def test_hosted_formatter_preserves_alert_record_and_swallows_format_failures(capsys):
    from anteroom.services.hosted_logging import HostedFormatter
    from anteroom.services.error_log import RedactingStreamHandler

    handler = RedactingStreamHandler()
    handler.setFormatter(HostedFormatter('%(levelname)s %(message)s'))
    try:
        raise ValueError('token=private-error-token')
    except ValueError:
        import sys
        record = logging.LogRecord('anteroom', logging.ERROR, __file__, 1, 'failed', (), sys.exc_info())
    record.exc_text = 'cached token=private-cached-token'
    handler.handle(record)
    assert record.exc_text == 'cached token=private-cached-token'
    assert 'private-error-token' not in capsys.readouterr().err
    # A failed interpolation must never trigger logging's raw-record fallback.
    record.msg, record.args = 'token=%s %s', ('private-format-token',)
    handler.handle(record)
    assert capsys.readouterr().err == ''


def test_hosted_stderr_keeps_uvicorn_lifecycle_info(capsys):
    from anteroom.services import hosted_logging

    uvicorn_error = logging.getLogger('uvicorn.error')
    uvicorn_error.setLevel(logging.INFO)
    uvicorn_error.handlers[:] = [logging.StreamHandler()]
    uvicorn_error.propagate = True
    anteroom_log = logging.getLogger('anteroom')
    anteroom_log.setLevel(logging.INFO)
    anteroom_log.handlers[:] = []
    anteroom_log.propagate = True

    hosted_logging.install()
    uvicorn_error.info('Application startup complete.')
    anteroom_log.info('routine app info stays off stderr')

    output = capsys.readouterr().err
    assert 'Application startup complete.' in output
    assert 'routine app info stays off stderr' not in output
