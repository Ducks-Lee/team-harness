"""대화 기록 수집의 흐름(응용): 모으기, 켜기(동의), 끄기, 상태.

개인 설정 파일: <TEAM_CONTEXT_HOME 또는 ~/.team-context>/config.json. 팀 설정(team.json)으로는 켤 수 없다.
형식은 Node판 설정과 같은 이름(member, repoPaths, archiveDir, minIdleMinutes)에 enabled, enabledAt, at을 더한 것이다.
"""
from __future__ import annotations

import json
import os
import re
import socket
import time
from pathlib import Path

from harness.team_context import domain as d
from harness.team_context import files
from harness.team_context.redact import redact_jsonl, redact_string

DEFAULT_AT = "18:00"
DEFAULT_IDLE = 120


def home() -> Path:
    return Path(os.environ.get("TEAM_CONTEXT_HOME") or Path.home() / ".team-context")


def load_config(base: Path) -> dict:
    return files.read_json(base / "config.json", {}) or {}


def save_config(base: Path, cfg: dict) -> None:
    files.write_json(base / "config.json", cfg)


def hostname() -> str:
    return socket.gethostname()


# ---- 모으기 ----

def collect(cfg: dict, fs=files, now_ms: int | None = None, host: str | None = None, keep_going=None,
            hermes_home: Path | None = None) -> dict:
    """Node판 collect와 같은 순서와 결과. cfg: member, repoPaths, archiveDir, claudeProjectsDir, codexSessionsDir, minIdleMinutes.
    팀 저장소 범위(scope)로 동의한 설정이면 추가 구독 계정 폴더의 대화와 Hermes와 나눈 대화도 모은다."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    host = host or hostname()
    repos = cfg["repoPaths"]
    claude_root = Path(cfg.get("claudeProjectsDir") or Path.home() / ".claude" / "projects")
    codex_root = Path(cfg.get("codexSessionsDir") or Path.home() / ".codex" / "sessions")
    # 설정한 폴더 밖이어도 원격 주소가 팀 저장소면 모은다(작업 트리, 다른 위치에 받은 사본).
    # 이 범위로 동의한 설정(scope)에서만 넓힌다. 예전 동의로 켠 PC는 설정한 폴더 안만 모은다.
    wide = cfg.get("scope") in d.WIDE_SCOPES
    more = cfg.get("scope") == d.SCOPE_TEAM_REPO  # 추가 계정 폴더와 Hermes 대화는 지금 문구로 동의한 PC만
    urls = [u for u in (fs.remote_url(p) for p in repos) if u] if wide else []
    remote_of: dict[str, str | None] = {}

    def team_cwd(cwd, recorded_url=None) -> bool:
        if d.is_project_cwd(cwd, repos):
            return True
        if not urls:
            return False
        if recorded_url:  # 대화에 적힌 저장소 주소가 있으면 그것만 본다(그 폴더에 나중에 받은 다른 저장소와 섞이지 않게)
            return d.is_team_repo_url(recorded_url, urls)
        if not isinstance(cwd, str) or not cwd:
            return False
        if cwd not in remote_of:
            remote_of[cwd] = fs.remote_url(cwd)
        return d.is_team_repo_url(remote_of[cwd], urls)

    # 기본 계정 폴더와, 넓은 범위면 추가 구독 계정 폴더(홈의 .claude-2·.codex-2 등). 추가 계정 대화는 세션 번호 앞에
    # 계정 폴더 이름을 붙여 보관한다(기본 계정 폴더를 복사해 만든 계정에서 같은 번호가 나와도 서로 덮어쓰지 않게).
    home = Path(cfg.get("homeDir") or Path.home())
    claude_roots = [(claude_root, "")]
    codex_roots = [(codex_root, "")]
    if more:
        claude_roots += [(home / n / "projects", d.account_tag(n)) for n in fs.account_folders(home, ".claude")]
        codex_roots += [(home / n / "sessions", d.account_tag(n)) for n in fs.account_folders(home, ".codex")]

    candidates = []
    for root, tag in claude_roots:
        _claude_candidates(fs, root, tag, repos, urls, team_cwd, candidates)
    for root, tag in codex_roots:
        for f in fs.walk_codex(root):
            meta = d.parse_codex_meta(fs.first_line(f["path"]))
            if meta and team_cwd(meta["cwd"], meta.get("repo_url")):
                sid = meta["id"] if meta["id"] is not None else f["name"][: -len(".jsonl")]
                candidates.append({**f, "source": "codex", "session_id": d.tagged_id(tag, sid)})
    if more and hermes_home is not None:
        # Hermes와 담당자가 Discord에서 나눈 대화. 예약 작업이 돌린 세션은 빼고, 읽기 전용으로 연다.
        db = hermes_home / "state.db"
        for h in fs.hermes_sessions(db, d.HERMES_HUMAN_SOURCES):
            candidates.append({"mtime_ms": h["mtime_ms"], "source": "hermes", "session_id": h["id"],
                               "load": lambda sid=h["id"]: _hermes_text(fs, db, sid)})

    archive = Path(cfg["archiveDir"])
    manifest_path = archive / d.safe_name(cfg["member"]) / d.manifest_name(host)
    manifest = fs.read_json(manifest_path, {"sessions": {}})
    manifest.setdefault("sessions", {})
    result = {"new": 0, "updated": 0, "skipped": 0, "notIdle": 0}
    for c in candidates:
        if not d.is_idle(c["mtime_ms"], now_ms, cfg.get("minIdleMinutes", DEFAULT_IDLE)):
            result["notIdle"] += 1
            continue
        if keep_going is not None and not keep_going():  # 도중에 끄면 다음 파일부터 올리지 않는다
            result["stopped"] = True
            break
        rel = d.archive_path(cfg["member"], c["source"], c["session_id"])
        raw = c["load"]() if "load" in c else fs.read_text(c["path"])
        if raw is None:  # 읽지 못했으면(봇이 쓰는 중이라 잠김 등) 보관본을 빈 글로 덮어쓰지 않고 다음에 다시 본다
            result["skipped"] += 1
            continue
        redacted = redact_jsonl(raw)
        digest = fs.sha256(redacted)
        kind = d.classify(manifest["sessions"].get(rel), digest)
        if kind == "skip":
            result["skipped"] += 1
            continue
        fs.write_atomic(archive / rel, redacted)
        manifest["sessions"][rel] = {"hash": digest, "source": c["source"], "sessionId": c["session_id"],
                                     "status": kind, "collectedAt": d.iso_ms(now_ms)}
        result[kind] += 1
        fs.write_json(manifest_path, manifest)  # 하나씩 저장해 중간에 멈춰도 파일과 목록이 어긋나지 않게 한다
    return result


def _hermes_text(fs, db: Path, session_id: str) -> str | None:
    messages = fs.hermes_messages(db, session_id)
    return d.hermes_jsonl(messages) if messages else None


def _claude_candidates(fs, root: Path, tag: str, repos, urls, team_cwd, out: list) -> None:
    for folder in fs.list_dirs(root):
        sessions = fs.list_jsonl(root / folder)
        if not d.is_project_claude_folder(folder, repos):  # 폴더 이름은 후보 찾기에만 쓴다
            if not urls:
                continue
            # 이름이 맞지 않는 폴더는 작업 폴더가 처음 보이는 대화로 판정한다(폴더 하나는 작업 폴더 하나다).
            first = next((c for f in sessions if (c := d.claude_cwd(fs.read_head(f["path"])))), None)
            if not team_cwd(first):
                continue
        for f in sessions:
            if team_cwd(d.claude_cwd(fs.read_head(f["path"]))):
                out.append({**f, "source": "claude", "session_id": d.tagged_id(tag, f["name"][: -len(".jsonl")])})


def write_hermes_snapshot(cfg: dict, state_path: Path, now_ms: int, host: str, fs=files) -> bool:
    if not state_path.is_file():
        return False
    state = fs.read_json(state_path, {})
    target = Path(cfg["archiveDir"]) / d.safe_name(cfg["member"]) / f"hermes-flow-{d.safe_name(host)}.json"
    fs.write_json(target, d.hermes_snapshot(state, now_ms))
    return True


def read_skill_ledger(hermes_home: Path, fs=files) -> list[dict]:
    """Hermes 스킬 수정 기록(<Hermes 폴더>/skills/.curator_ledger.jsonl). 깨진 줄은 건너뛴다."""
    path = hermes_home / "skills" / ".curator_ledger.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in fs.read_text(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def write_skill_changes(cfg: dict, hermes_home: Path, now_ms: int, host: str, fs=files) -> int:
    """Hermes가 스스로 고친 스킬의 전후 차이를 비밀값을 가려 보관 폴더에 쓴다. 쓴 변경 수를 돌려준다."""
    entries = read_skill_ledger(hermes_home, fs)
    if not entries:
        return 0
    blobs = hermes_home / ".curator_backups" / "blobs"

    def read_blob(digest):
        p = blobs / str(digest)
        return fs.read_text(p) if digest and re.fullmatch(r"[0-9a-f]{64}", str(digest)) and p.is_file() else None

    data = d.skill_changes(entries, read_blob, now_ms)
    data["changes"] = [{k: redact_string(v) for k, v in c.items()} for c in data["changes"]]
    target = Path(cfg["archiveDir"]) / d.safe_name(cfg["member"]) / f"hermes-skills-{d.safe_name(host)}.json"
    fs.write_json(target, data)
    return len(data["changes"])


def run_collect(base: Path, hermes_state: Path | None, fs=files, now_ms: int | None = None,
                hermes_home: Path | None = None) -> tuple[int, list[str]]:
    """예약 작업이 부르는 모으기. 꺼져 있으면 아무것도 하지 않는다."""
    cfg = load_config(base)
    if not cfg.get("enabled"):
        return 0, ["대화 기록 수집이 꺼져 있어 모으지 않았다"]
    archive = Path(cfg.get("archiveDir") or "")
    if not cfg.get("archiveDir") or not archive.is_dir():
        return 1, [f"보관 폴더가 없다: {archive}. Nextcloud 동기화 프로그램이 팀 공유 폴더를 동기화하는지 확인한다"]
    release = fs.acquire_lock(base / "collect.lock")
    if release is None:
        return 3, [f"모으기가 이미 돌고 있다(잠금 파일 {base / 'collect.lock'})"]
    try:
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        host = hostname()
        result = collect(cfg, fs, now_ms, host, keep_going=lambda: bool(load_config(base).get("enabled")),
                         hermes_home=hermes_home)
        snap = write_hermes_snapshot(cfg, hermes_state, now_ms, host, fs) if hermes_state else False
        still_on = bool(load_config(base).get("enabled"))  # 모으는 도중에 껐으면 올리지 않는다
        skills = write_skill_changes(cfg, hermes_home, now_ms, host, fs) if hermes_home and still_on else 0
        fs.write_json(base / "collect-last.json", {"at": d.iso_ms(now_ms), "result": result, "hermes": snap,
                                                    "skillChanges": skills})
    finally:
        release()
    return 0, [(f"새 대화 {result['new']}개, 갱신 {result['updated']}개, 그대로 {result['skipped']}개, "
               f"아직 진행 중 {result['notIdle']}개")]


# ---- 켜기·끄기 ----

def enable(base: Path, member: str, repo_paths: list[str], archive_dir: str, at: str, confirm, scheduler,
           command: list[str], min_idle: int = DEFAULT_IDLE) -> tuple[int, list[str]]:
    problems = []
    if not member:
        problems.append("팀원 이름(--member)이 없다")
    if not repo_paths:
        problems.append("모을 폴더(--repo)가 없다")
    if not archive_dir or not Path(archive_dir).is_dir():
        problems.append(f"보관 폴더가 없다: {archive_dir}. Nextcloud로 팀 공유 폴더를 먼저 동기화한다")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
        problems.append(f"모을 시각은 HH:MM 형식이다: {at}")
    if problems:
        return 1, ["켜지 않았다: " + "; ".join(problems)]
    archive_dir = str(Path(archive_dir).resolve())  # 예약 작업은 다른 폴더에서 돌므로 절대 경로로 저장한다
    repo_paths = [str(Path(p).resolve()) for p in repo_paths]
    if not confirm(d.consent_text(member, repo_paths, archive_dir, min_idle, at)):
        return 1, ["동의하지 않아 켜지 않았다"]
    ok, text = scheduler.register(at, command)
    if not ok:
        return 1, [f"작업 스케줄러에 등록하지 못해 켜지 않았다: {text}"]
    cfg = load_config(base)
    cfg.update(enabled=True, scope=d.SCOPE_TEAM_REPO, member=member, repoPaths=list(repo_paths), archiveDir=archive_dir,
               minIdleMinutes=min_idle, at=at, enabledAt=d.iso_ms(int(time.time() * 1000)))
    save_config(base, cfg)
    return 0, [f"켰다. 매일 {at}에 모은다. 지금 한 번 모으려면 cli.py collect를 실행한다"]


def disable(base: Path, scheduler) -> tuple[int, list[str]]:
    cfg = load_config(base)
    ok, text = scheduler.remove()
    if cfg:
        cfg["enabled"] = False
        save_config(base, cfg)
    lines = ["껐다. 더는 모으지 않는다. 이미 올린 파일은 팀 공유 폴더의 내 폴더에 남아 있다"]
    if not ok:
        return 1, [*lines, f"작업 스케줄러에서 지우지 못했다: {text}. 작업 스케줄러에서 {'team-context-collect'}를 직접 지운다"]
    return 0, lines


def status(base: Path) -> tuple[str, str]:
    """설치 점검 한 줄: (상태, 설명). 상태는 '켜짐'·'꺼짐'·'문제'."""
    cfg = load_config(base)
    if not cfg.get("enabled"):
        return "꺼짐", "대화 기록 수집이 꺼져 있다(동의한 뒤에만 켠다)"
    archive = Path(cfg.get("archiveDir") or "")
    last = files.read_json(base / "collect-last.json", {}) or {}
    when = last.get("at", "아직 없음")
    if not archive.is_dir():
        return "문제", f"켜져 있지만 보관 폴더가 없다: {archive}. 마지막 모은 시각 {when}"
    return "켜짐", f"켜짐, 보관 폴더 있음, 마지막 모은 시각 {when}"
