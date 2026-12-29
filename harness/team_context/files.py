"""파일 다루기(인프라): 대화 기록 찾기, 읽기·쓰기, 잠금. PM 저장소 tools/team-context/src/infra/files.js와 같다."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.team_context.jsjson import parse, stringify

_SURROGATE = re.compile("[\ud800-\udfff]")


def to_bytes(text: str) -> bytes:
    """Node가 문자열을 UTF-8로 쓸 때처럼 짝 없는 서로게이트는 U+FFFD로 바꾼다."""
    return _SURROGATE.sub("�", text).encode("utf-8")


def sha256(text: str) -> str:
    return hashlib.sha256(to_bytes(text)).hexdigest()


def _mtime_ms(path: Path) -> float:
    return path.stat().st_mtime_ns / 1e6


def remote_url(folder) -> str | None:
    """폴더가 속한 git 저장소의 origin 주소. 폴더가 없거나 git 저장소가 아니면 None."""
    if not folder or not Path(folder).is_dir():
        return None
    try:
        out = subprocess.run(["git", "-C", str(folder), "remote", "get-url", "origin"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def account_folders(home: Path, base: str) -> list[str]:
    """홈 폴더의 추가 구독 계정 폴더 이름(.codex-2처럼 기본 폴더 이름 뒤에 '-'), 이름 순."""
    try:
        return sorted(e.name for e in os.scandir(home) if e.is_dir(follow_symlinks=False) and e.name.startswith(base + "-"))
    except OSError:
        return []


def _hermes_db(db: Path):
    """Hermes state.db를 읽기 전용으로 연다(쓰지도, 잠그지도 않는다)."""
    return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def hermes_sessions(db: Path, sources) -> list[dict]:
    """지정한 출처의 Hermes 세션 목록: 번호, 출처, 마지막 활동 시각(ms). 파일이 없거나 형식이 다르면 빈 목록."""
    if not db.is_file() or not sources:
        return []
    marks = ",".join("?" * len(sources))
    try:
        con = _hermes_db(db)
        try:
            rows = con.execute(
                f"select s.id, s.source, max(coalesce(s.last_activity_at, 0), coalesce(max(m.timestamp), 0), "
                f"coalesce(s.started_at, 0)) from sessions s left join messages m on m.session_id = s.id "
                f"where s.source in ({marks}) group by s.id", tuple(sources)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [{"id": r[0], "source": r[1], "mtime_ms": float(r[2] or 0) * 1000} for r in rows]


def hermes_messages(db: Path, session_id: str) -> list[dict] | None:
    """한 세션의 메시지(되감아 지운 것은 빼고) 순서대로. 읽지 못하면 None(빈 대화와 구별한다)."""
    try:
        con = _hermes_db(db)
        try:
            cur = con.execute("select role, content, tool_name, tool_calls, timestamp from messages "
                              "where session_id = ? and coalesce(active, 1) = 1 order by id", (session_id,))
            names = [c[0] for c in cur.description]
            return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()
    except sqlite3.Error:
        return None


def list_dirs(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return [e.name for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]


def list_jsonl(folder: Path) -> list[dict]:
    if not folder.is_dir():
        return []
    return [{"path": Path(e.path), "name": e.name, "mtime_ms": _mtime_ms(Path(e.path))}
            for e in os.scandir(folder) if e.is_file(follow_symlinks=False) and e.name.endswith(".jsonl")]


def walk_codex(root: Path) -> list[dict]:
    """하위 폴더까지 돌며 Codex 세션 파일(rollout-*.jsonl)을 찾는다."""
    if not root.is_dir():
        return []
    out = []
    for folder, _dirs, names in os.walk(root):
        for name in names:
            path = Path(folder) / name
            if name.startswith("rollout-") and name.endswith(".jsonl") and not path.is_symlink():
                out.append({"path": path, "name": name, "mtime_ms": _mtime_ms(path)})
    return out


def read_head(path: Path, size: int = 256 * 1024) -> str:
    with open(path, "rb") as fh:
        return fh.read(size).decode("utf-8", errors="replace")


def first_line(path: Path) -> str:
    head = read_head(path)
    i = head.find("\n")
    return head if i == -1 else head[:i]


def read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def write_atomic(path: Path, text: str) -> None:
    """쓰는 도중 꺼져도 깨지지 않게 임시 파일에 쓴 뒤 이름을 바꾼다. Nextcloud가 잡고 있으면 몇 번 다시 시도한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(to_bytes(text))
    for i in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 4:
                raise
            time.sleep(0.5 * (i + 1))


def read_json(path: Path, fallback):
    if not path.is_file():
        return fallback
    return parse(path.read_bytes().decode("utf-8"))


def write_json(path: Path, value) -> None:
    """Node의 JSON.stringify(value, null, 1) + 줄바꿈과 같은 글로 쓴다."""
    write_atomic(path, stringify(value, indent=1) + "\n")


def acquire_lock(path: Path, max_age_s: float = 3 * 3600):
    """같은 명령이 겹쳐 돌지 않게 잠근다(Node판과 같은 파일이라 두 판도 서로 막는다). 풀기 함수, 잠겨 있으면 None."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age < max_age_s:
                return None
            path.unlink(missing_ok=True)
            continue
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        os.write(fd, f"{os.getpid()} {stamp}".encode())
        os.close(fd)
        return lambda: path.unlink(missing_ok=True)
    return None
