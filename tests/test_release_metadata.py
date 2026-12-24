import json
import re
from pathlib import Path

import sketchpad_mcp

ROOT = Path(__file__).resolve().parent.parent


def test_versions_match():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "(.+)"$', pyproject, re.MULTILINE).group(1)
    server_json = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))

    assert sketchpad_mcp.__version__ == version
    assert server_json["version"] == version
    assert [p["version"] for p in server_json["packages"]] == [version]


def test_readme_names_the_registry_server():
    # The MCP Registry looks for this in the PyPI description to verify ownership.
    server_json = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"<!-- mcp-name: {server_json['name']} -->" in readme
