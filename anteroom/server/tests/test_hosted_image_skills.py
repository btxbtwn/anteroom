"""The hosted image must carry every skill folder the server reads at runtime."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / 'anteroom/server/anteroom'


def _skills_read_by_server() -> set[str]:
    pattern = re.compile(r'skills_dir\(\)\s*/\s*"([^"/]+)')
    return {name for path in SERVER.rglob('*.py') for name in pattern.findall(path.read_text(encoding='utf-8'))}


def test_hosted_image_copies_every_skill_the_server_reads():
    skills = _skills_read_by_server()
    assert {'list-this', 'measure-this'} <= skills
    dockerfile = (ROOT / 'deploy/fly/Dockerfile').read_text(encoding='utf-8')
    dockerignore = (ROOT / '.dockerignore').read_text(encoding='utf-8').splitlines()
    for name in sorted(skills):
        assert re.search(rf'^COPY skills/{re.escape(name)}/\S* /app/skills/{re.escape(name)}/', dockerfile, re.M), name
        assert f'!skills/{name}/' in dockerignore, name


def test_hosted_image_carries_the_favicon_the_server_serves():
    # hosted.py serves web_dir / "favicon.png", which Vite copies from public/.
    # Without it in the build context, /favicon.png answers 500.
    hosted = (SERVER / 'hosted.py').read_text(encoding='utf-8')
    assert 'web_dir / "favicon.png"' in hosted
    dockerignore = (ROOT / '.dockerignore').read_text(encoding='utf-8').splitlines()
    assert '!anteroom/public/' in dockerignore
    assert '!anteroom/public/favicon.png' in dockerignore
    assert 'web_dir / "favicon.ico"' in hosted
    assert '!anteroom/public/favicon.ico' in dockerignore
    assert 'web_dir / "apple-touch-icon.png"' in hosted
    assert '!anteroom/public/apple-touch-icon.png' in dockerignore
    assert 'web_dir / "og-image.png"' in hosted
    assert '!anteroom/public/og-image.png' in dockerignore
    assert 'web_dir / "privacy.html"' in hosted
    assert '!anteroom/public/privacy.html' in dockerignore
    assert 'web_dir / "terms.html"' in hosted
    assert '!anteroom/public/terms.html' in dockerignore
    assert 'web_dir / "404.html"' in hosted
    assert '!anteroom/public/404.html' in dockerignore
    assert 'web_dir / "robots.txt"' in hosted
    assert '!anteroom/public/robots.txt' in dockerignore
    assert 'web_dir / "sitemap.xml"' in hosted
    assert '!anteroom/public/sitemap.xml' in dockerignore
    for public_file in ("llms.txt", "llms-full.txt", "cross-listing.html", "compare.html", "mcp.html", "faq.html"):
        assert f'web_dir / "{public_file}"' in hosted
        assert f"!anteroom/public/{public_file}" in dockerignore
