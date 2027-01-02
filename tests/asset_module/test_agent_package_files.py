"""U230：Push Agent 安裝包的回應要帶齊主機端腳本要的三樣，而且兩個資料檔過得了腳本自己的格式檢查。"""
import re
import tempfile

from test_collect_dispatch import ROOT, _client

import api

SH = (ROOT / "APP" / "asset-module" / "backend" / "agent_scripts" / "bootstrap_watcher.sh").read_text(encoding="utf-8")


def _script_regex(var: str) -> str:
    return re.search(rf"""echo "\${var}" \| grep -Eq '([^']+)'""", SH).group(1)


def test_回應帶齊腳本要的檔_格式過得了腳本檢查():
    data_files = re.findall(r"^check_data_file (\S+)$", SH, re.M)
    assert data_files == ["agent_key", "collector_url"]
    with tempfile.TemporaryDirectory() as tmp:
        client, _ = _client(tmp)
        body = client.post("/api/collect/agent-package", json={"ip": "10.99.0.3"}).json()
        api.app.dependency_overrides.clear()
    assert set(body["files"]) == {*data_files, "bootstrap_watcher.sh"}
    assert body["files"]["bootstrap_watcher.sh"] == SH
    assert re.fullmatch(_script_regex("AGENT_KEY"), body["files"]["agent_key"])
    assert re.fullmatch(_script_regex("COLLECTOR_URL"), body["files"]["collector_url"])
    assert body["install_command"] == "sudo sh ~/bootstrap_watcher.sh"
