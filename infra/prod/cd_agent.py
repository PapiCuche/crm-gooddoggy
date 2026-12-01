#!/usr/bin/env python3
"""CD server agent: polls GitHub and decides, with its own data, whether an approved release is deployable.

    sudo python3 infra/prod/cd_agent.py [--config /etc/crm/cd.conf] [--loop]

F1-20e1 (ADR-048 §4, §5, §7 and §11). One cycle per run; --loop repeats it every 2 min. In mode `approve` it
writes /var/lib/crm-cd/deployable.json, logs DEPLOYABLE and executes that release once (F1-20e2, §8 to §10).
Installing it (crm-cd-agent.service and .timer) or changing its mode is the owner's decision (amendment E1).

/etc/crm/cd.conf (root, no group/other write), KEY=value lines:
    MODE=off|approve     anything else, `auto` included (phase 2, not authorized), is off: no network at all
    CD_APPROVERS=login[,login]   the server's own list (§4); never taken from GitHub
    TOKEN_FILE=/etc/crm/cd.env   root, 0600, one line CD_GITHUB_TOKEN=<fine-grained read token> (decision 4)
    ENV_DIR=/etc/crm  GIT_DIR=<this checkout>  GIT_REMOTE=<https URL, no credential>
    NOTIFY_FILE=/etc/crm/cd-notify   root, 0600: 1 to 4 https URLs of the push channel, one per line (decision 8)

A crm-release deployment record is data, not authentication (any workflow can POST one). It is deployable only
if EVERY check of verify() passes; anything else (network, 304 without cache, 403/429, JSON, a missing field,
any exception) is "not deployable" and deployable.json is removed first. The token goes only in an
unredirected Authorization header to api.github.com: never in argv, environment, files or logs. Received data
is validated (40 hex, sha256: + 64 hex, numeric ids) and reaches subprocesses only as list arguments.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release_record as rr  # noqa: E402  (same checks and fingerprint as release.yml)
from deploy_class import classify  # noqa: E402

Refused = rr.Refused
REPO = "PapiCuche/crm-gooddoggy"
API = "https://api.github.com"
REMOTE = f"https://github.com/{REPO}.git"
REMOTE_RE = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/[\w.-]+/[\w.-]+")  # no user:token@
MAIN = "refs/remotes/cd-agent/main"
BOT = ("github-actions[bot]", "Bot", 41898282)  # the only creator of a crm-release record (§11)
WORKFLOW = ".github/workflows/release.yml"
JOBS = ("release prepare", "release approve")
EVERY = 120  # seconds between polls (§11)
STATE_DIR = "/var/lib/crm-cd"  # fixed, not configurable: a missing cd.conf must still clear the verdict
NUM = re.compile(r"[1-9][0-9]{0,19}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")
ETAG = re.compile(r'(W/)?"[\w.:+/=-]{1,200}"')
LIMIT = 4 << 20
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}  # no token, no credential helper
PREFLIGHT = [str(ROOT / "infra/prod/cd-preflight.sh")]
ATTEST = [sys.executable, "-I", str(ROOT / "infra/prod/verify_attestations.py")]
# F1-20e2. The commands are module constants so that the tests can put fakes in their place.
DEPLOY_DIR = "/var/lib/crm-deploy"  # deploy.sh's state: the stop mark cd-halted (§9)
DEPLOY, WATCH = str(ROOT / "infra/prod/deploy.sh"), str(ROOT / "infra/prod/neighbor-watch.sh")
OBSERVE = [str(ROOT / "infra/prod/cd-preflight.sh"), "--observe"]
UNIT, SYSTEMCTL, CURL = ["systemd-run", "--quiet", "--collect"], ["systemctl"], ["curl"]
WINDOW, PROBE, UNHEALTHY = 30 * 60, 30, 3  # observation (§9): 30 min, a probe every 30 s, 3 bad probes in a row
WATCH_MAX = 3 * 3600  # the watcher never outlives a run (review of #1221), even if the agent dies
PREFLIGHT_RETRY = 600  # a red cd-preflight.sh waits 10 min: it makes 4 anonymous GitHub calls (60/h per IP)
MAX_RANGE = 200
NOTIFY_URL = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/?=&%+:@!$,;*-]*)?")
REVERTS = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
CONDITION = re.compile(r"BLOQUEA ([a-z-]{1,30}):")
clock, pause = time.monotonic, time.sleep


def private_file(path: str, secret: bool) -> str:
    """A regular file of root (or of whoever runs the tests), not a symlink, 0600 if it holds a secret."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or \
                info.st_mode & (0o077 if secret else 0o022):
            raise Refused(f"{path} must be a regular file of root, mode {'0600' if secret else 'go-w'}")
        return os.read(fd, 1 << 16).decode()
    finally:
        os.close(fd)


def parse(text: str) -> dict:
    return dict(line.strip().split("=", 1) for line in text.splitlines() if "=" in line and line[:1] != "#")


def num(value, what: str) -> str:
    text = str(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    if not NUM.fullmatch(text):
        raise Refused(f"{what} is not a numeric id")
    return text


def when(value, what: str) -> dt.datetime:
    try:
        return dt.datetime.strptime(value, rr.TIME).replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        raise Refused(f"{what} is not a UTC time") from None


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise Refused("redirect to a non-https URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class GitHub:
    def __init__(self, token: str, opener=None) -> None:
        self._token = token
        self.opener = opener or urllib.request.build_opener(HttpsOnly)

    def get(self, path: str, etag: str | None = None, raw: bool = False):
        """(body, ETag). body None on a 304. Any other non-2xx, network or JSON error refuses."""
        req = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json",
                                                          "X-GitHub-Api-Version": "2022-11-28",
                                                          "User-Agent": "crm-cd-agent"})
        req.add_unredirected_header("Authorization", f"Bearer {self._token}")  # not to the artifact blob
        if etag:
            req.add_header("If-None-Match", etag)
        try:
            with self.opener.open(req, timeout=30) as resp:
                body, tag = resp.read(LIMIT + 1), resp.headers.get("ETag")
        except urllib.error.HTTPError as error:
            if error.code == 304 and etag:
                return None, etag
            raise Refused(f"GitHub answered {error.code} for {path.split('?')[0]} (rate limit?)") from None
        except (OSError, ValueError) as error:  # URLError, timeouts, TLS
            raise Refused(f"GitHub unreachable ({type(error).__name__})") from None
        if len(body) > LIMIT:
            raise Refused("GitHub response too large")
        if raw:
            return body, None
        try:
            return json.loads(body), tag
        except ValueError:
            raise Refused(f"GitHub answered invalid JSON for {path.split('?')[0]}") from None


def git(repo: str, *args: str) -> bool:
    return git_out(repo, *args) is not None


def git_out(repo: str, *args: str) -> str | None:
    rc, out = run_out(["git", "-C", repo, *args], 300)
    return out if rc == 0 else None


def owned(path: pathlib.Path) -> None:
    """Root's (or the tests' user), not a symlink, no group/other write: what root executes or trusts (#1222)."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
        raise Refused(f"{path} must be root's, not a link, without group/other write")


def halted() -> bool:
    return os.path.lexists(os.path.join(DEPLOY_DIR, "cd-halted"))


def halt(reason: str) -> None:
    """Stops the line (§9). An earlier mark stays as it is: only the owner removes it (deploy.sh --resume)."""
    os.makedirs(DEPLOY_DIR, mode=0o700, exist_ok=True)
    try:
        fd = os.open(os.path.join(DEPLOY_DIR, "cd-halted"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w") as handle:
        handle.write(f"{dt.datetime.now(dt.timezone.utc).strftime(rr.TIME)} cd_agent: {reason[:300]}\n")


def one_per_name(body, run_id: int, names: tuple[str, ...], attempt: int | None = None) -> dict:
    """Exactly one job per name (release_record keeps the last one of a repeated name), all successful."""
    jobs = body.get("jobs")
    if not isinstance(jobs, list) or body.get("total_count") != len(jobs):
        raise Refused(f"jobs of run {run_id}: incomplete list")
    found: dict = {}
    for job in jobs:
        if job.get("run_id") != run_id or (attempt is not None and job.get("run_attempt") != attempt):
            raise Refused(f"jobs of run {run_id}: a job of another run or attempt")
        if job.get("name") in found:
            raise Refused(f"jobs of run {run_id}: two jobs named {str(job.get('name'))[:40]!r}")
        found[job.get("name")] = job
    for name in names:
        if (found.get(name) or {}).get("conclusion") != "success":
            raise Refused(f"jobs of run {run_id}: {name!r} missing or not successful")
    return found


def release_env_of(blob: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if archive.namelist() != ["release.env"] or archive.getinfo("release.env").file_size > 1 << 16:
                raise Refused("release-env artifact: not exactly one small release.env")
            return archive.read("release.env").decode()
    except (zipfile.BadZipFile, UnicodeDecodeError, OSError):
        raise Refused("release-env artifact: not a readable zip") from None


class Agent:
    def __init__(self, conf: dict, gh: GitHub, now: dt.datetime, log=print) -> None:
        self.conf, self.gh, self.now, self.log = conf, gh, now, log
        self.state = pathlib.Path(STATE_DIR)
        self.git_dir = conf.get("GIT_DIR", str(ROOT))
        self.started, self.lines = clock(), {}

    def api(self, path: str):
        body = self.gh.get(f"/repos/{REPO}/{path}")[0]
        if not isinstance(body, (dict, list)):
            raise Refused(f"GitHub answered no object for {path.split('?')[0]}")
        return body

    def in_main(self, sha: str) -> bool:
        return git(self.git_dir, "merge-base", "--is-ancestor", sha, MAIN)

    def revision(self) -> str:
        """REVISION of the release in production (the base of §5)."""
        values = parse(rr.read(str(pathlib.Path(self.conf.get("ENV_DIR", "/etc/crm"), "release.env"))))
        return rr.sha_arg(values.get("REVISION", ""), "REVISION of the release in production")

    def deployments(self) -> list:
        """The latest records, with ETag. On a 304 the cached body is verified again (the 24 h window moves)."""
        cache, tag_file = self.state / "deployments.json", self.state / "etag"
        try:
            cached, etag = json.loads(cache.read_text()), tag_file.read_text().strip()
        except (OSError, ValueError):
            cached, etag = None, None
        body, tag = self.gh.get(f"/repos/{REPO}/deployments?task=crm-release&environment=production&per_page=10",
                                etag if cached is not None and ETAG.fullmatch(etag or "") else None)
        if body is None:
            body = cached
        elif tag and ETAG.fullmatch(tag):
            write(cache, json.dumps(body))
            write(tag_file, tag)
        if not isinstance(body, list):
            raise Refused("deployments: not a list")
        return body

    def cycle(self) -> dict | None:
        records = self.deployments()
        remote = self.conf.get("GIT_REMOTE", REMOTE)
        if not REMOTE_RE.fullmatch(remote):
            raise Refused("GIT_REMOTE must be an https URL without credentials")
        if records and not git(self.git_dir, "fetch", "--quiet", "--no-tags", remote, f"+refs/heads/main:{MAIN}"):
            raise Refused("cannot fetch main: ancestry unknown")
        best = None
        for record in records:
            rid = str(record.get("id"))[:20] if isinstance(record, dict) else "?"
            try:
                if self.now - when(record.get("created_at"), "created_at") > rr.VALID_FOR:
                    continue  # created after the approval: older than 24 h cannot be valid
                result = self.verify(record)
            except (Refused, KeyError, TypeError, AttributeError, ValueError) as error:
                self.log(f"record {rid}: not deployable: {error if isinstance(error, Refused) else type(error).__name__}")
                continue
            if best is None or result["approved_at"] > best["approved_at"]:
                best = result  # the most recent approval wins over an older genuine record posted again (#1222)
        if best is None:
            self.log("nothing deployable")
            return None
        try:
            self.attest(best["sha"], best["fingerprint"], self.lines[best["run_id"]])
            self.preflight(best)
        except Refused as error:
            self.log(f"record {best['deployment_id']}: not deployable: {error}")
            return None
        write(self.state / "deployable.json", json.dumps(best, indent=2))
        self.log(f"DEPLOYABLE record {best['deployment_id']}: {best['sha']} class {best['class']} until {best['expires_at']}")
        self.execute(best)
        return best

    def verify(self, record: dict) -> dict:
        if tuple((record.get("creator") or {}).get(k) for k in ("login", "type", "id")) != BOT:
            raise Refused("record not created by github-actions[bot]")
        if record.get("task") != "crm-release" or record.get("environment") != "production":
            raise Refused("not a crm-release record of production")
        p = record["payload"]
        if not isinstance(p, dict) or p.get("schema") != 1 or p.get("repository") != REPO:
            raise Refused("payload: unknown schema or another repository")
        sha, base = rr.sha_arg(p.get("sha"), "sha"), rr.sha_arg(p.get("base"), "base")
        if record.get("sha") != sha or record.get("ref") != sha:
            raise Refused("record sha/ref differ from the payload")
        if not DIGEST.fullmatch(str(p.get("fingerprint"))) or p.get("class") not in rr.APPROVABLE:
            raise Refused("payload: invalid fingerprint or class")
        run_id, attempt, images_id = (num(p.get(k), k) for k in ("run_id", "run_attempt", "images_run_id"))
        if run_id in self.ledger("consumed"):
            raise Refused(f"release run {run_id} was already executed: one approval, one deploy (#1222)")
        # payload approved_at / expires_at are ignored on purpose: whoever forges the record controls them.

        run = self.api(f"actions/runs/{run_id}")
        expected = {"id": int(run_id), "path": WORKFLOW, "event": "workflow_dispatch", "head_branch": "main",
                    "status": "completed", "conclusion": "success", "run_attempt": int(attempt),
                    "display_title": f"release {sha} base {base}"}
        for key, value in expected.items():
            if run.get(key) != value:
                raise Refused(f"release run: {key} is {str(run.get(key))[:60]!r}, not {value!r}")
        if any((run.get(k) or {}).get("full_name") != REPO for k in ("repository", "head_repository")):
            raise Refused("release run: not from this repository")
        if not self.in_main(rr.sha_arg(run.get("head_sha"), "release run head_sha")):
            raise Refused("release run: head_sha not in main (a tag or branch named main?)")
        if not self.in_main(sha):
            raise Refused("the SHA is not an ancestor of main")
        actors = {(run.get(k) or {}).get("login") for k in ("actor", "triggering_actor")}
        if not all(isinstance(a, str) and a for a in actors):
            raise Refused("release run: unknown actor")

        jobs = one_per_name(self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"),
                            int(run_id), JOBS, int(attempt))
        approved_at = when(jobs["release approve"].get("started_at"), "approve job started_at")
        prepared_at = when(jobs["release prepare"].get("started_at"), "prepare job started_at")
        if not dt.timedelta(0) <= self.now - approved_at <= rr.VALID_FOR:
            raise Refused("approval expired: the approve job started more than 24 h ago (§5)")
        approvals = self.api(f"actions/runs/{run_id}/approvals?per_page=100")
        if len(approvals) >= 100:
            raise Refused("approvals: the list may continue on another page")
        by = rr.approved_by(approvals,
                            rr.approvers(self.conf.get("CD_APPROVERS", "")), {a.lower() for a in actors})

        if base != self.revision():
            raise Refused("base is not the REVISION in production (deployed since the preparation, §5)")
        runs = self.api(f"actions/workflows/images.yml/runs?head_sha={sha}&per_page=100")
        if str(rr.images_run(runs, sha, REPO)) != images_id:
            raise Refused("images_run_id is not THE images run of the SHA")
        # Its latest attempt started before prepare: a re-run after it can publish other digests (§5).
        images_started = when(runs["workflow_runs"][0].get("run_started_at"), "images run start")
        if not images_started < prepared_at:
            raise Refused("images run re-run after the preparation (§5)")
        one_per_name(self.api(f"actions/runs/{images_id}/jobs?filter=latest&per_page=100"), int(images_id),
                     rr.IMAGES_JOBS)
        artifacts = self.api(f"actions/runs/{images_id}/artifacts?name=release-env").get("artifacts")
        if not isinstance(artifacts, list) or len(artifacts) != 1 or artifacts[0].get("name") != "release-env" \
                or artifacts[0].get("expired") is not False:
            raise Refused("images run: not exactly one live release-env artifact")
        made = artifacts[0].get("workflow_run") or {}
        created = when(artifacts[0].get("created_at"), "artifact created_at")
        if made.get("id") != int(images_id) or made.get("head_sha") != sha or not images_started <= created < prepared_at:
            raise Refused("release-env artifact not of the latest attempt of that run, or created after prepare (§5)")
        artifact = num(artifacts[0].get("id"), "artifact id")
        lines = rr.release_env(release_env_of(self.gh.get(f"/repos/{REPO}/actions/artifacts/{artifact}/zip",
                                                          raw=True)[0]), sha)
        if rr.fingerprint(lines) != p["fingerprint"]:
            raise Refused("fingerprint differs from the recomputed release.env (§5)")
        report = classify(self.git_dir, base, sha)
        if report["errors"] or report["class"] != p["class"]:
            raise Refused(f"class recomputed as {report['class']}, not {p['class']} (§5)")
        self.lines[run_id] = lines
        return {"deployment_id": num(record.get("id"), "record id"), "sha": sha, "base": base,
                "class": p["class"], "fingerprint": p["fingerprint"], "images_run_id": images_id,
                "run_id": run_id, "run_attempt": attempt, "approved_by": by,
                "approved_at": approved_at.strftime(rr.TIME),
                "expires_at": (approved_at + rr.VALID_FOR).strftime(rr.TIME),
                "verified_at": self.now.strftime(rr.TIME)}

    def attest(self, sha: str, fingerprint: str, lines: list[str]) -> None:
        """verify_attestations.py once per release (anonymous quota): its result is cached by fingerprint."""
        done, key = self.state / "attested", f"{sha} {fingerprint}"
        if done.exists() and done.read_text() == key:
            return
        env_file = self.state / "release.env.verify"
        write(env_file, "".join(f"{line}\n" for line in lines))
        if not run([*ATTEST, "--sha", sha, str(env_file)], 600):
            raise Refused("verify_attestations.py failed (provenance, §7)")
        write(done, key)

    def preflight(self, rel: dict) -> None:
        red = self.state / "preflight-red"
        if 0 <= self.now.timestamp() - float((self.ledger("preflight-red") + ["0"])[0] or 0) < PREFLIGHT_RETRY:
            raise Refused("cd-preflight.sh was red less than 10 min ago (GitHub quota)")
        rc, out = run_out(PREFLIGHT, 300)
        if rc == 0:
            red.unlink(missing_ok=True)
            return
        write(red, str(self.now.timestamp()))
        seen = set(self.ledger("notified"))
        for line in out.splitlines():
            found = CONDITION.match(line)
            if found:
                self.log(f"preflight: {line[:200]}")
            if found and f"{rel['run_id']} {found[1]}" not in seen:  # one notice per release and condition (§10)
                self.append("notified", f"{rel['run_id']} {found[1]}")
                self.notify(self.urls(quiet=True), "bloqueado", found[1], rel, self.started)
        raise Refused("cd-preflight.sh is not green (§7)")

    # --- F1-20e2: one execution per approved run (§8, §9 and §10) ---

    def ledger(self, name: str) -> list[str]:
        path = self.state / name
        return path.read_text().split("\n") if path.exists() else []

    def append(self, name: str, line: str) -> None:
        write(self.state / name, "\n".join([*filter(None, self.ledger(name)), line]))

    def urls(self, quiet: bool = False) -> list[str]:
        try:
            text = private_file(self.conf.get("NOTIFY_FILE", "/etc/crm/cd-notify"), secret=True)
            urls = [u.strip() for u in text.splitlines() if u.strip() and not u.lstrip().startswith("#")]
            if not 1 <= len(urls) <= 4 or not all(NOTIFY_URL.fullmatch(u) for u in urls):
                raise Refused("NOTIFY_FILE: 1 to 4 https URLs, one per line")
            return urls
        except (Refused, OSError) as error:
            if not quiet:
                raise Refused(f"no push channel: {error if isinstance(error, Refused) else type(error).__name__}") from None
            self.log("no push channel: notice not sent")
            return []

    def notify(self, urls: list[str], event: str, step: str, rel: dict, start: float, high: bool = False) -> None:
        """Only the event, short SHA, class, step, duration and run link (§10). The URL goes to curl on stdin."""
        body = json.dumps({"event": event, "sha": rel["sha"][:12], "class": rel["class"], "step": step,
                           "duration_s": int(clock() - start), "priority": "high" if high else "normal",
                           "run": f"https://github.com/{REPO}/actions/runs/{rel['run_id']}"}, sort_keys=True)
        sent = 0
        for url in urls:
            rc, _ = run_out([*CURL, "-q", "-s", "-f", "--proto", "=https", "--max-time", "10", "--config", "-", "-H",
                             "Content-Type: application/json", "--data-binary", body], 30, f'url = "{url}"\n')
            sent += rc == 0
        self.log(f"notice {event} ({step}): delivered to {sent} of {len(urls)}")

    def range_checks(self, base: str, sha: str) -> None:
        """§7 right before executing: CI green over (base, SHA] and no later commit of main reverts one of it."""
        commits = (git_out(self.git_dir, "rev-list", f"{base}..{sha}") or "").split()
        if not 1 <= len(commits) <= MAX_RANGE or not all(rr.SHA.fullmatch(c) for c in commits):
            raise Refused(f"range (base, SHA] unreadable or longer than {MAX_RANGE} commits")
        latest: dict = {}
        for commit in commits:  # newest first: a workflow's latest run in the range decides
            body = self.api(f"actions/runs?head_sha={commit}&event=push&per_page=100")
            runs = body.get("workflow_runs")
            if not isinstance(runs, list) or body.get("total_count") != len(runs):
                raise Refused("CI runs of the range: incomplete list")
            mine: dict = {}
            for run_ in runs:
                if run_.get("head_sha") != commit or run_.get("event") != "push":
                    raise Refused("CI runs of the range: a run of another commit or event")
                wid, rid = num(run_.get("workflow_id"), "workflow_id"), int(num(run_.get("id"), "run id"))
                if wid not in latest and (wid not in mine or rid > mine[wid][0]):
                    mine[wid] = (rid, run_)
            latest.update(mine)
        red = sorted(str(r.get("name"))[:40] for _, r in latest.values() if (r.get("status"), r.get("conclusion")) !=
                     ("completed", "success"))
        if red or not latest:
            raise Refused(f"CI not green in the range (§7): {', '.join(red) or 'no runs'}")
        later = git_out(self.git_dir, "log", "--format=%B", f"{sha}..{MAIN}")
        if later is None or any(c.startswith(m[1]) for m in REVERTS.finditer(later) for c in commits):
            raise Refused("a later commit of main reverts one of the range, or main is unreadable (§5)")

    def execute(self, rel: dict) -> None:
        sha, run_id = rel["sha"], rel["run_id"]
        for path in (self.state, *(pathlib.Path(self.git_dir, x) for x in ("", ".git", ".git/hooks", ".git/config", "infra/prod"))):
            owned(path)
        urls = self.urls()
        if self.now + dt.timedelta(seconds=clock() - self.started) >= when(rel["expires_at"], "expires_at"):
            raise Refused("approval expired before the execution (§5)")
        if halted():
            raise Refused("cd-halted exists: the line is stopped (§9)")
        if run_id in self.ledger("consumed"):
            raise Refused(f"release run {run_id} was already executed")
        self.range_checks(rel["base"], sha)
        self.append("consumed", run_id)  # before anything runs: a crash never deploys the same approval twice
        write(self.state / "executing", run_id)
        start = clock()
        try:
            self.deploy(rel, urls, start)
        except Exception as error:
            halt(f"error of the agent in the middle of the run ({type(error).__name__})")
            self.notify(urls, "fallo", "agente", rel, start, high=True)
            raise
        finally:
            (self.state / "executing").unlink(missing_ok=True)

    def stop(self, rel: dict, urls: list[str], start: float, step: str, why: str, event: str = "parada") -> None:
        halt(why)  # an earlier mark (the first reason) stays
        self.log(f"LINE STOPPED ({step}): {why}")
        self.notify(urls, event, step, rel, start, high=True)

    def deploy(self, rel: dict, urls: list[str], start: float) -> None:
        if not git(self.git_dir, "checkout", "--quiet", "--detach", rel["sha"]):
            raise Refused("git checkout of the SHA failed")
        release = self.state / f"release-{rel['sha']}.env"
        write(release, "".join(f"{line}\n" for line in self.lines[rel["run_id"]]))
        self.notify(urls, "inicio", "deploy.sh", rel, start)
        # Its own unit, started before deploy.sh takes the host lock: never a child that inherits that fd (#1221).
        if run_out([*UNIT, "--unit=crm-cd-watch", f"--property=RuntimeMaxSec={WATCH_MAX}", WATCH], 60)[0]:
            return self.stop(rel, urls, start, "vigilante", "neighbor-watch.sh does not start", "fallo")
        rc = run_out([*UNIT, "--unit=crm-cd-deploy", "--wait", DEPLOY, str(release)], None)[0]
        if rc:
            run_out([*SYSTEMCTL, "stop", "crm-cd-watch.service"], 60)
            return self.stop(rel, urls, start, "deploy.sh", f"deploy.sh exit {rc}", "fallo")
        self.log(f"DEPLOY OK {rel['sha']}: observing for {WINDOW // 60} min")
        self.notify(urls, "despliegue-ok", "deploy.sh", rel, start)
        deployed = clock()
        breach = self.observe()
        run_out([*SYSTEMCTL, "stop", "crm-cd-watch.service"], 60)
        if breach is None:
            self.log("observation OK")
            return None
        unsafe = self.unsafe(rel, deployed)
        why = f"observation: {breach}" + (f"; no automatic rollback: {unsafe}" if unsafe else "")
        halt(why)  # always, before any rollback: at most one per run, never a retry
        if unsafe:
            return self.stop(rel, urls, start, "observacion", why)
        self.log(f"observation: {breach}: rollback to {rel['base']}")
        done = git(self.git_dir, "checkout", "--quiet", "--detach", rel["base"]) and \
            run_out([*UNIT, "--unit=crm-cd-rollback", "--wait", DEPLOY, "--rollback"], None)[0] == 0
        return self.stop(rel, urls, start, "vuelta-atras", f"rollback {'OK' if done else 'FAILED'}",
                         "vuelta-atras" if done else "fallo")

    def observe(self) -> str | None:
        """§9: restarts, /health/ready and the containers (cd-preflight.sh --observe), and the stop mark."""
        end, bad, first = clock() + WINDOW, 0, None
        while clock() < end:
            if halted():
                return "the stop mark appeared (watcher or operator)"
            rc, out = run_out(OBSERVE, 120)
            found = re.search(r"^reinicios ([0-9]{1,9})$", out, re.M)
            if found is None or (first is not None and int(found[1]) > first):
                return "a CRM container restarted (or the count is unreadable)"
            first = int(found[1]) if first is None else first
            bad = bad + 1 if rc else 0
            if bad >= UNHEALTHY:
                return f"production not healthy in {UNHEALTHY} probes in a row"
            pause(PROBE)
        return None

    def unsafe(self, rel: dict, deployed: float) -> str | None:
        """Decision 7 and E2: a rollback only when it is the approved procedure (README «Volver atrás»)."""
        if rel["class"] not in rr.APPROVABLE:
            return f"class {rel['class']}"
        if clock() - deployed > WINDOW:
            return "outside the observation window"
        env = pathlib.Path(self.conf.get("ENV_DIR", "/etc/crm"))
        names = ("release.env", "release.env.previous")
        if [parse(rr.read(str(env / n)) if (env / n).is_file() else "").get("REVISION") for n in names] != [rel["sha"], rel["base"]]:
            return "release.env.previous is not the base of this release (someone deployed in between)"
        return None


def run(argv: list[str], timeout: int) -> bool:
    return run_out(argv, timeout)[0] == 0


def run_out(argv: list[str], timeout: int | None, stdin: str | None = None) -> tuple[int, str]:
    """(exit code, stdout). stderr is never kept: curl could echo the notice URL there."""
    try:
        done = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=timeout, env=ENV, input=stdin)
    except (OSError, subprocess.SubprocessError):
        return 255, ""
    return done.returncode, done.stdout


def write(path: pathlib.Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # never reuse a stale .tmp (or its mode)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def drop(state: str) -> None:
    pathlib.Path(state, "deployable.json").unlink(missing_ok=True)


def once(config: str, opener=None, now: dt.datetime | None = None) -> int:
    lock = None
    try:
        lock = os.open(os.path.join(STATE_DIR, "agent.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run of the agent is in progress: nothing done")
            return 0
        drop(STATE_DIR)  # first: an unreadable or missing cd.conf must not leave an old verdict
        owned(pathlib.Path(STATE_DIR))  # it holds the attested cache and the ledger of executed runs (#1222)
        cut = pathlib.Path(STATE_DIR, "executing")
        if os.path.lexists(cut):  # the unit's ExecStopPost misses a power cut
            halt("the agent was cut in the middle of a deploy or of its observation")
            cut.unlink()
            raise Refused("the previous run was cut in the middle: cd-halted set")
        conf = parse(private_file(config, secret=False))
        if conf.get("MODE") != "approve":
            print("mode off: no polling and nothing deployable (only MODE=approve polls; auto is phase 2)")
            return 0
        token = parse(private_file(conf.get("TOKEN_FILE", "/etc/crm/cd.env"), secret=True)).get("CD_GITHUB_TOKEN")
        if not TOKEN.fullmatch(token or ""):
            raise Refused("TOKEN_FILE has no valid CD_GITHUB_TOKEN")
        Agent(conf, GitHub(token, opener), now or dt.datetime.now(dt.timezone.utc)).cycle()
        return 0
    except Exception as error:  # noqa: BLE001 — fail closed; the type only, never a value
        print(f"not deployable: {error if isinstance(error, Refused) else type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        if lock is not None:
            os.close(lock)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="/etc/crm/cd.conf")
    parser.add_argument("--loop", action="store_true", help="poll every 2 min instead of once")
    args = parser.parse_args(argv)
    while True:
        code = once(args.config)
        if not args.loop:
            return code
        time.sleep(EVERY)


if __name__ == "__main__":
    sys.exit(main())
