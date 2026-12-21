"""Docker로 폴더 테스트와 하네스 검사를 돌리는 부분(외부 호출: git, docker).

GitHub 우분투 러너와 같은 조건(파이썬 3.12, Java 17, PostgreSQL 16)을 PC에서 맞추려고 묶음마다 이미지를 쓴다.
  - 이미지 이름: harness-<묶음>:<설정 파일과 의존성 목록의 해시 앞 12자리>. 목록이 바뀔 때만 다시 만든다.
  - 소스: 검사할 커밋을 `git -c core.autocrlf=false archive`로 꺼낸다. Windows의 줄 끝 변환(CRLF)을 피하기 위해서다.
  - 컨테이너는 소스를 읽기 전용으로 받아 안에서 복사한 뒤 돈다. PC의 작업 폴더는 건드리지 않는다.
"""
from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

DOCKER_DIR = Path(__file__).resolve().parent.parent / "docker"
# 묶음마다 이미지에 넣는 팀 저장소의 의존성 목록
REQUIREMENTS = {
    "recommendation_api": ("web/recommendation_api/requirements.txt",),
    "data": ("data-pipeline/requirements.txt", "data-pipeline/requirements-dev.txt"),
    "store": ("web/requirements.txt",),
}
# 시험용 DB 값. 이 컨테이너 안에서만 쓰며 비밀값이 아니다. DB 이름은 작업마다 따로 준다(동시에 도는 작업끼리 겹치지 않게).
STORE_DB_ENV = {
    "DJANGO_SECRET_KEY": "ci-only-not-a-secret",
    "POSTGRES_USER": "postgres",
    "POSTGRES_PASSWORD": "ci-only-password",
    "POSTGRES_PORT": "5432",
}


@dataclass
class Job:
    """컨테이너 하나에서 돌릴 일."""
    name: str          # 보고에 쓰는 이름(예: 폴더 테스트 store)
    group: str         # 쓸 이미지 묶음
    script: str        # 컨테이너 안에서 bash로 돌릴 명령
    source: Path       # 읽기 전용으로 넣을 소스 폴더(/ro에 붙고 /w로 복사된다)
    needs_db: bool = False
    extra_mounts: tuple[tuple[Path, str], ...] = ()


@dataclass
class JobResult:
    name: str
    rc: int
    seconds: float
    log: Path


class DockerError(RuntimeError):
    pass


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def docker_ready() -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "docker 명령이 없다. 설치 안내서의 Docker Desktop 설치를 따른다"
    out = _run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if out.returncode != 0:
        return False, "Docker가 켜져 있지 않다. Docker Desktop을 켠 뒤 다시 push한다"
    return True, out.stdout.strip()


def git_show(repo: Path, commit: str, path: str) -> bytes | None:
    out = subprocess.run(["git", "-C", str(repo), "show", f"{commit}:{path}"], capture_output=True)
    return out.stdout if out.returncode == 0 else None


def image_tag(group: str, dockerfile: bytes, requirements: dict[str, bytes | None]) -> str:
    h = hashlib.sha256(dockerfile)
    for path in sorted(requirements):
        h.update(path.encode() + b"\0" + (requirements[path] or b"<none>") + b"\0")
    return f"harness-{group.replace('_', '-')}:{h.hexdigest()[:12]}"


def ensure_image(repo: Path, commit: str, group: str, log: Path) -> str:
    """이 커밋의 의존성 목록으로 묶음 이미지를 준비한다. 같은 이름이 이미 있으면 그대로 쓴다."""
    dockerfile = (DOCKER_DIR / group / "Dockerfile").read_bytes()
    reqs = {p: git_show(repo, commit, p) for p in REQUIREMENTS[group]}
    missing = [p for p, data in reqs.items() if data is None]
    if missing:
        raise DockerError(f"{group} 묶음의 의존성 목록이 이 커밋에 없다: {', '.join(missing)}")
    tag = image_tag(group, dockerfile, reqs)
    if _run(["docker", "image", "inspect", tag]).returncode == 0:
        return tag
    with tempfile.TemporaryDirectory(prefix="harness-ctx-") as tmp:
        ctx = Path(tmp)
        (ctx / "Dockerfile").write_bytes(dockerfile)
        for path, data in reqs.items():
            dest = ctx / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        print(f"  이미지 준비: {tag} (처음이나 의존성 목록이 바뀐 뒤에만, 수 분 걸릴 수 있음)", flush=True)
        with log.open("ab") as fh:
            rc = subprocess.run(["docker", "build", "-t", tag, str(ctx)], stdout=fh, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        raise DockerError(f"{group} 이미지를 만들지 못했다. 기록: {log}")
    return tag


def export_commit(repo: Path, commit: str, dest: Path) -> Path:
    """커밋의 파일을 줄 끝 변환 없이 dest에 꺼낸다."""
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false", "archive", "--format=tar", commit],
                          capture_output=True)
    if proc.returncode != 0:
        raise DockerError(f"커밋 {commit[:12]}을 꺼내지 못했다: {proc.stderr.decode('utf-8', 'replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tar:
        if sys.version_info >= (3, 12):
            tar.extractall(dest, filter="data")
        else:  # pragma: no cover - 안내서는 3.12 이상을 요구한다
            tar.extractall(dest)
    return dest


# 소스를 쓰기 가능한 자리로 복사하고 git 저장소로 만든다. 검사 도구가 `git ls-files`로 대상 파일을 고르기 때문이다.
# 꺼낸 파일은 모두 커밋에 있던 것이므로 .gitignore에 걸려도 넣는다(-f). 빠지면 있는 파일을 없다고 판정한다.
PREPARE = ("cp -r /ro /w && cd /w && git init -q && git add -A -f && "
           "git -c user.email=harness@local -c user.name=harness -c commit.gpgsign=false commit -qm snapshot && ")


class Session:
    """한 번의 검사 동안 쓰는 Docker 자원(시험용 DB 네트워크)을 열고 닫는다."""

    def __init__(self, harness_home: Path, log_dir: Path):
        self.harness_home = harness_home
        self.log_dir = log_dir
        self.suffix = uuid.uuid4().hex[:8]
        self.network = f"harness-net-{self.suffix}"
        self.db = f"harness-pg-{self.suffix}"
        self._db_started = False
        self._db_count = 0
        self._lock = threading.Lock()

    def start_db(self) -> None:
        with self._lock:
            if self._db_started:
                return
            _run(["docker", "network", "create", self.network])
            env = ["-e", f"POSTGRES_USER={STORE_DB_ENV['POSTGRES_USER']}", "-e", f"POSTGRES_PASSWORD={STORE_DB_ENV['POSTGRES_PASSWORD']}"]
            out = _run(["docker", "run", "-d", "--rm", "--name", self.db, "--network", self.network, *env, "postgres:16"])
            if out.returncode != 0:
                raise DockerError(f"시험용 PostgreSQL을 띄우지 못했다: {out.stderr.strip()}")
            for _ in range(90):
                if _run(["docker", "exec", self.db, "pg_isready", "-U", "postgres"]).returncode == 0:
                    self._db_started = True
                    return
                threading.Event().wait(1)
            raise DockerError("시험용 PostgreSQL이 90초 안에 준비되지 않았다")

    def new_database(self) -> str:
        """작업 하나가 쓸 DB를 만든다. Django 시험은 이 이름 앞에 test_를 붙인 DB를 따로 만들고 지운다."""
        self.start_db()
        with self._lock:
            self._db_count += 1
            name = f"store{self._db_count}"
        out = _run(["docker", "exec", self.db, "createdb", "-U", "postgres", name])
        if out.returncode != 0:
            raise DockerError(f"시험용 DB를 만들지 못했다: {out.stderr.strip()}")
        return name

    def close(self) -> None:
        _run(["docker", "rm", "-f", self.db])
        _run(["docker", "network", "rm", self.network])

    def run_job(self, job: Job, image: str) -> JobResult:
        import time
        log = self.log_dir / f"{job.name.replace(' ', '_').replace('/', '_')}.log"
        cmd = ["docker", "run", "--rm", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HARNESS_TEAM_REPO=/w",
               "-v", f"{job.source}:/ro:ro", "-v", f"{self.harness_home}:/harness:ro"]
        for host, inside in job.extra_mounts:
            cmd += ["-v", f"{host}:{inside}:ro"]
        if job.needs_db:
            cmd += ["--network", self.network, "-e", f"POSTGRES_HOST={self.db}", "-e", f"POSTGRES_DB={self.new_database()}"]
            for k, v in STORE_DB_ENV.items():
                cmd += ["-e", f"{k}={v}"]
        cmd += [image, "bash", "-c", PREPARE + job.script]
        start = time.monotonic()
        with log.open("wb") as fh:
            rc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT).returncode
        return JobResult(job.name, rc, time.monotonic() - start, log)


def run_parallel(session: Session, jobs: list[tuple[Job, str]]) -> list[JobResult]:
    """여러 컨테이너를 동시에 돌린다. 결과는 jobs 순서대로 돌려준다."""
    results: list[JobResult | None] = [None] * len(jobs)

    def work(i: int, job: Job, image: str) -> None:
        try:
            results[i] = session.run_job(job, image)
        except Exception as err:  # noqa: BLE001 - 어떤 오류든 그 작업은 실패로 남겨야 통과로 잘못 기록되지 않는다
            log = session.log_dir / f"{job.name.replace(' ', '_')}-error.log"
            try:
                log.write_text(f"{type(err).__name__}: {err}", encoding="utf-8")
            except OSError:
                pass
            results[i] = JobResult(job.name, 1, 0.0, log)

    threads = [threading.Thread(target=work, args=(i, j, img)) for i, (j, img) in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [r if r is not None else JobResult(jobs[i][0].name, 1, 0.0, session.log_dir / "missing.log")
            for i, r in enumerate(results)]
