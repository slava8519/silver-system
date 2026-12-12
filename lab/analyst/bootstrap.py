"""Provision a single isolated lab. Administrative credentials stay on the controller."""
from __future__ import annotations

import base64
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
from typing import Any
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

TELEMETRY = Path(__file__).with_name("telemetry")


class NoRedirect(HTTPRedirectHandler):
    """Never forward bootstrap credentials to an address chosen by a server."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


HTTP = build_opener(ProxyHandler({}), NoRedirect())


def _save(path: Path, value: str) -> None:
    if not value or any(char.isspace() for char in value):
        raise ValueError(f"Invalid secret for {path.name}")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as handle:
        handle.write(value)
    os.replace(handle.name, path)


def prepare(run: Path) -> None:
    """Create the three owner credentials before Compose mounts grafana-admin."""
    directory = run / "secrets"
    if directory.is_symlink():
        raise ValueError("Unexpected secrets directory symlink")
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    for name in ("grafana-admin", "gitea-admin", "gitea-reader", "metrics", "logs", "code"):
        path = directory / name
        if path.is_symlink():
            raise ValueError("Unexpected secret symlink")
        if path.exists():
            path.chmod(0o600)
        elif name not in ("metrics", "logs", "code"):
            _save(path, secrets.token_urlsafe(32))


def _basic(user: str, password: Path) -> str:
    raw = f"{user}:{password.read_text().strip()}"
    return "Basic " + base64.b64encode(raw.encode()).decode()


def _api(url: str, auth: str = "", *, org: int = 0, method: str = "GET",
         body: dict[str, Any] | None = None, absent: tuple[int, ...] = ()) -> Any:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    if org:
        headers["X-Grafana-Org-Id"] = str(org)
    request = Request(url, method=method, headers=headers,
                      data=None if body is None else json.dumps(body).encode())
    try:
        with HTTP.open(request, timeout=10) as response:
            data = response.read()
            return json.loads(data) if data else {}
    except HTTPError as error:
        if error.code in absent:
            return None
        # Response bodies may contain credentials, especially on token endpoints.
        raise RuntimeError(f"Bootstrap {method} {url}: HTTP {error.code}") from None


def _wait(url: str) -> None:
    until = time.monotonic() + 90
    while True:
        try:
            if _api(url):
                return
        except (HTTPException, OSError, ValueError, RuntimeError):
            pass
        if time.monotonic() > until:
            raise RuntimeError(f"Lab service not ready: {url}")
        time.sleep(1)


def _gitea_user(url: str, compose: list[str], name: str, password: Path) -> str:
    auth = _basic(name, password)
    if not _api(url + "/user", auth, absent=(401, 403)):
        # Pass the password through stdin. Neither host argv nor exceptions contain it.
        create = """
        read -r password
        exec gitea -c /etc/gitea/app.ini admin user create --username "$1" \
          --email "$1@example.org" --must-change-password=false --password "$password"
        """
        process = subprocess.run(
            [*compose, "exec", "-T", "gitea", "sh", "-ec", create, "bootstrap", name],
            input=password.read_bytes().strip() + b"\n", capture_output=True, timeout=45,
        )
        if process.returncode:
            raise RuntimeError(f"Gitea could not create {name} (exit {process.returncode})")
    if _api(url + "/user", auth)["login"] != name:
        raise RuntimeError("Unexpected Gitea account")
    return auth


def _gitea(url: str, directory: Path, compose: list[str]) -> None:
    _wait(url + "/api/healthz")
    api = url + "/api/v1"
    owner = _gitea_user(api, compose, "shop", directory / "gitea-admin")
    reader = _gitea_user(api, compose, "analyst", directory / "gitea-reader")
    for name in ("orders", "restricted"):
        repo = _api(api + "/repos/shop/" + name, owner, absent=(404,))
        if not repo:
            repo = _api(api + "/user/repos", owner, method="POST", body={
                "name": name, "private": True, "auto_init": False, "default_branch": "main",
            })
        if not repo["private"] or repo["full_name"] != "shop/" + name:
            raise RuntimeError("Unexpected repository identity or access")
    repo_url = api + "/repos/shop/orders"
    _api(repo_url + "/collaborators/analyst", owner, method="PUT", body={"permission": "read"})
    tokens = api + "/users/analyst/tokens"
    token_file = directory / "code"
    token = token_file.read_text().strip() if token_file.exists() else ""
    if not token or not _api(repo_url, "token " + token, absent=(401, 403, 404)):
        for row in _api(tokens, reader):
            if row["name"] == "shop-read":
                _api(f"{tokens}/{row['id']}", reader, method="DELETE")
        key = _api(tokens, reader, method="POST", body={
            "name": "shop-read", "scopes": ["read:repository"],
        })
        token = key["sha1"]
        _save(token_file, token)
    rights = _api(repo_url, "token " + token)["permissions"]
    if not rights["pull"] or rights["push"] or rights["admin"]:
        raise RuntimeError("Expected read-only access to shop/orders")
    if _api(api + "/repos/shop/restricted", "token " + token, absent=(403, 404)) is not None:
        raise RuntimeError("Unexpected access to the private control repository")


def _grafana_token(api: str, auth: str, org: int, path: Path, uid: str) -> None:
    name = "shop-" + path.name
    service = api + "/serviceaccounts"
    result = _api(service + "/search?query=" + name, auth, org=org)
    account = next((row for row in result["serviceAccounts"] if row["name"] == name), None)
    if not account:
        account = _api(service, auth, org=org, method="POST", body={"name": name, "role": "Viewer"})
    if account["role"] != "Viewer" or account.get("isDisabled"):
        raise RuntimeError("Unexpected Grafana role")
    token = path.read_text().strip() if path.exists() else ""
    sources = _api(api + "/datasources", "Bearer " + token, absent=(401,)) if token else None
    if sources is None:
        tokens = f"{service}/{account['id']}/tokens"
        for row in _api(tokens, auth, org=org):
            if row["name"] == "shop-read":
                _api(f"{tokens}/{row['id']}", auth, org=org, method="DELETE")
        token = _api(tokens, auth, org=org, method="POST", body={"name": "shop-read"})["key"]
        _save(path, token)
        sources = _api(api + "/datasources", "Bearer " + token)
    if [row["uid"] for row in sources] != [uid]:
        raise RuntimeError("Expected one isolated Grafana datasource per reader")


def _grafana(url: str, directory: Path, delivery: bool = False) -> None:
    api = url + "/api"
    _wait(api + "/health")
    auth = _basic("admin", directory / "grafana-admin")
    # Grafana persists the admin’s last selected organization across restarts.
    # The initial organization on our fresh volume always has ID 1.
    main = _api(api + "/org", auth, org=1)["id"]
    org = _api(api + "/orgs/name/ShopLogs", auth, absent=(404,))
    if not org:
        org = _api(api + "/orgs", auth, method="POST", body={"name": "ShopLogs"})
    logs = org.get("orgId") or org["id"]
    if main != 1 or main == logs:
        raise RuntimeError("Grafana organizations must be separate")
    readers = [("metrics", main), ("logs", logs)]
    if delivery:
        trace_org = _api(api + "/orgs/name/ShopTraces", auth, absent=(404,))
        if not trace_org:
            trace_org = _api(api + "/orgs", auth, method="POST", body={"name": "ShopTraces"})
        readers.append(("traces", trace_org.get("orgId") or trace_org["id"]))
        if len(set(org_id for _, org_id in readers)) != len(readers):
            raise RuntimeError("Tracing needs an isolated organization")
    for name, org_id in readers:
        source = json.loads((TELEMETRY / f"{name}.json").read_text())
        endpoint = api + "/datasources"
        current = _api(endpoint + "/uid/" + source["uid"], auth, org=org_id, absent=(404,))
        if not current:
            _api(endpoint, auth, org=org_id, method="POST", body=source)
        elif any(current[k] != source[k] for k in ("url", "type", "access", "name")):
            raise RuntimeError(f"Unexpected datasource for {name}")
        _grafana_token(api, auth, org_id, directory / name, source["uid"])
    dashboard = json.loads((TELEMETRY / ("delivery.json" if delivery else "dashboard.json")).read_text())
    _api(api + "/dashboards/db", auth, org=main, method="POST",
         body={"dashboard": dashboard, "overwrite": True})


def bootstrap(run: Path, compose: list[str], grafana_url: str, gitea_url: str, *, delivery: bool = False) -> None:
    """Provision scoped readers, the shop repository and the dashboard on this run only."""
    for url in (grafana_url, gitea_url):
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", url):
            raise ValueError("The lab requires a loopback URL")
    _gitea(gitea_url, run / "secrets", compose)
    _grafana(grafana_url, run / "secrets", delivery)
