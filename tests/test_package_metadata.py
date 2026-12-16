"""The Registry entry, the package and the README marker must agree, or publishing fails half-way."""
import json
import re
from pathlib import Path

from piko_crm_mcp import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_versions_agree():
    project = re.search(r'^version = "([^"]+)"', (ROOT / 'pyproject.toml').read_text(), re.M).group(1)
    server = json.loads((ROOT / 'server.json').read_text())
    assert __version__ == project == server['version'] == server['packages'][0]['version']


def test_registry_entry():
    server = json.loads((ROOT / 'server.json').read_text())
    assert server['name'] == 'io.github.prysai/piko-crm-mcp'
    assert 1 <= len(server['description']) <= 100
    package = server['packages'][0]
    assert package['registryType'] == 'pypi' and package['identifier'] == 'piko-crm-mcp'
    assert package['transport'] == {'type': 'stdio'}
    assert f"<!-- mcp-name: {server['name']} -->" in (ROOT / 'README.md').read_text()
    assert 'piko-crm-mcp = "piko_crm_mcp.cli:main"' in (ROOT / 'pyproject.toml').read_text()   # uvx piko-crm-mcp


def test_readme_links_work_off_github():
    readme = (ROOT / 'README.md').read_text()
    assert not re.findall(r'src="(?!https://)', readme)
    assert not re.findall(r'\]\((?!https://|#)', readme)
