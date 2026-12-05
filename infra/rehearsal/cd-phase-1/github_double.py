#!/usr/bin/env python3
"""GitHub double of the CD phase 1 rehearsal (F1-20i): a local HTTPS server, never the real GitHub.

    python3 github_double.py serve <dir>
    python3 github_double.py scenario <dir> <case> <run id> <base> <sha> <release.env> [<older run id>…]

`serve` listens on 127.0.0.2:443 with the rehearsal CA. /etc/hosts sends these names there:
  api.github.com         the REST answers of <dir>/routes.json (exact path and query), ETag/304 on the
                         deployments list; anything else is 404
  blob.rehearsal.test    the artifact zip, after the 302 that GitHub answers (it must arrive WITHOUT the token)
  git.rehearsal.test     the rehearsal repository over git's dumb HTTP (static files of the bare repository)
  notify.rehearsal.test  the push channel: each POST body goes to <dir>/notices.jsonl
Every request goes to <dir>/requests.jsonl with the host, the path and whether it carried the token,
never its value. `scenario` writes what release.yml would have left for one case (release_record.py of
the checkout computes the fingerprint, as release.yml does): ok, intruder (approver not in
CD_APPROVERS), self (the owner launched the run and approved it) or fingerprint (the approved tuple has
other digests). The deployments list holds that record and the older run ids given.
"""

import base64
import datetime as dt
import hashlib
import http.server
import io
import json
import pathlib
import ssl
import sys
import zipfile

sys.path.insert(0, "/opt/crm/.github/scripts")
import release_record as rr  # noqa: E402

REPO = "PapiCuche/crm-gooddoggy"
API = f"/repos/{REPO}/"
DEPLOYMENTS = "deployments?task=crm-release&environment=production&per_page=100&page=1"
GIT = pathlib.Path("/srv/git")


def ok_run(**fields):
    return {"status": "completed", "conclusion": "success", "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO}, **fields}


def scenario(d: pathlib.Path, case: str, run: int, base: str, sha: str, release: str, older: list[str]) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    at = {h: (now - dt.timedelta(hours=h)).strftime(rr.TIME) for h in (1, 2, 3, 4)}
    lines = rr.release_env(pathlib.Path(release).read_text(), sha)
    approved = lines if case != "fingerprint" else \
        [line.split("@")[0] + "@sha256:" + "0" * 64 if line.startswith("FRONTEND") else line for line in lines]
    images, artifact = 4000 + run, 5000 + run
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        archive.writestr("release.env", "".join(f"{line}\n" for line in lines))
    payload = {"schema": 1, "sha": sha, "base": base, "class": "A1", "fingerprint": rr.fingerprint(approved),
               "repository": REPO, "run_id": str(run), "run_attempt": "1", "images_run_id": str(images),
               "approved_by": ["owner"], "approved_at": at[1], "expires_at": (now + dt.timedelta(hours=23)).strftime(rr.TIME)}
    actor = {"login": "owner" if case == "self" else "agent-bot"}
    job = {"run_id": run, "run_attempt": 1, "conclusion": "success"}
    routes = json.loads((d / "routes.json").read_text()) if (d / "routes.json").exists() else {}
    routes.update({
        f"record {run}": {"id": 900 + run, "sha": sha, "ref": sha, "task": "crm-release", "environment": "production",
                          "created_at": at[1], "payload": payload,
                          "creator": {"login": "github-actions[bot]", "type": "Bot", "id": 41898282}},
        f"actions/runs/{run}": ok_run(id=run, path=".github/workflows/release.yml", event="workflow_dispatch",
                                      head_branch="main", head_sha=sha, run_attempt=1, actor=actor,
                                      triggering_actor=actor, display_title=f"release {sha} base {base}"),
        f"actions/runs/{run}/attempts/1/jobs?per_page=100": {"total_count": 2, "jobs": [
            {**job, "name": "release prepare", "started_at": at[2]}, {**job, "name": "release approve", "started_at": at[1]}]},
        f"actions/runs/{run}/approvals?per_page=100": [{"state": "approved", "environments": [{"name": "production"}],
                                                        "user": {"login": "intruder" if case == "intruder" else "owner",
                                                                 "type": "User"}}],
        f"actions/workflows/images.yml/runs?head_sha={sha}&per_page=100": {"total_count": 1, "workflow_runs": [ok_run(
            id=images, head_sha=sha, event="push", head_branch="main", path=rr.IMAGES_WORKFLOW, run_started_at=at[4])]},
        f"actions/runs/{images}/jobs?filter=latest&per_page=100": {"total_count": 2, "jobs": [
            {"run_id": images, "name": n, "conclusion": "success"} for n in rr.IMAGES_JOBS]},
        f"actions/runs/{images}/artifacts?name=release-env": {"total_count": 1, "artifacts": [
            {"id": artifact, "name": "release-env", "expired": False, "created_at": at[3],
             "workflow_run": {"id": images, "head_sha": sha}}]},
        f"actions/artifacts/{artifact}/zip": {"redirect": f"https://blob.rehearsal.test/artifacts/{artifact}.zip"},
        f"blob /artifacts/{artifact}.zip": {"zip": base64.b64encode(blob.getvalue()).decode()},
        f"actions/runs?head_sha={sha}&event=push&per_page=100": {"total_count": 3, "workflow_runs": [
            ok_run(id=6000 + run + i, workflow_id=i, name=n, head_sha=sha, event="push")
            for i, n in ((1, "backend"), (2, "frontend"), (3, "images"))]},
    })
    for label in ("incident", "stop-the-line"):  # cd-preflight.sh, without credentials
        routes[f"labels/{label}"] = {"name": label, "archived_at": None}
        routes[f"issues?state=open&labels={label}&per_page=1"] = []
    routes[DEPLOYMENTS] = [routes[f"record {r}"] for r in [str(run), *older]]
    tmp = d / "routes.json.tmp"
    tmp.write_text(json.dumps(routes))
    tmp.replace(d / "routes.json")


class Handler(http.server.BaseHTTPRequestHandler):
    d: pathlib.Path
    token: str

    def log_message(self, *args):
        pass

    def note(self, name: str, row: dict) -> None:
        with open(self.d / name, "a") as out:
            out.write(json.dumps(row) + "\n")

    def send(self, code: int, body: bytes = b"", headers: dict | None = None) -> None:
        self.send_response(code)
        for key, value in {"Content-Length": str(len(body)), **(headers or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        auth = self.headers.get("Authorization")
        self.note("requests.jsonl", {"host": host, "method": "GET", "path": self.path,
                                     "token": "absent" if auth is None else "ok" if auth == f"Bearer {self.token}" else "other"})
        if host == "git.rehearsal.test":
            path = (GIT / self.path.lstrip("/").split("?")[0]).resolve()
            if path.is_relative_to(GIT) and path.is_file():
                return self.send(200, path.read_bytes())
            return self.send(404)
        routes = json.loads((self.d / "routes.json").read_text())
        key = f"blob {self.path}" if host == "blob.rehearsal.test" else self.path.removeprefix(API)
        value = routes.get(key) if host in ("api.github.com", "blob.rehearsal.test") and key != self.path else None
        if value is None:
            return self.send(404, b'{"message":"Not Found"}')
        if isinstance(value, dict) and "redirect" in value:
            return self.send(302, headers={"Location": value["redirect"]})
        if isinstance(value, dict) and "zip" in value:
            return self.send(200, base64.b64decode(value["zip"]), {"Content-Type": "application/zip"})
        body = json.dumps(value).encode()
        etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
        if key == DEPLOYMENTS and self.headers.get("If-None-Match") == etag:
            return self.send(304, headers={"ETag": etag})
        return self.send(200, body, {"Content-Type": "application/json", "ETag": etag})

    def do_POST(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096))
        self.note("requests.jsonl", {"host": host, "method": "POST", "path": self.path.split("/")[-1],
                                     "token": "absent" if self.headers.get("Authorization") is None else "present"})
        if host != "notify.rehearsal.test":
            return self.send(404)
        self.note("notices.jsonl", {"to": self.path.split("/")[-1], "notice": json.loads(body or b"null")})
        return self.send(200)


def serve(d: pathlib.Path) -> None:
    Handler.d = d
    Handler.token = rr.read("/etc/crm/cd.env").strip().partition("=")[2]
    server = http.server.ThreadingHTTPServer(("127.0.0.2", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(d / "server.crt", d / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(pathlib.Path(sys.argv[2]))
    else:
        scenario(pathlib.Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), *sys.argv[5:8], sys.argv[8:])
