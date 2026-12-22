"""중앙 Hermes 예약 작업 만들기: Hermes scripts 폴더에 둘 짧은 실행 파일과 `hermes cron create` 명령.

Hermes는 예약 작업 스크립트를 <Hermes 폴더>/scripts/ 안의 파일 이름으로만 받는다(절대 경로 거부).
그래서 하네스의 명령을 부르는 몇 줄짜리 파일을 그곳에 두고, 실제 일은 하네스 저장소 코드가 한다.
기본은 출력만 한다. --write를 주면 실행 파일을 쓴다. 예약 작업 등록은 사람이 출력된 명령으로 한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PRECHECK_PROMPT = "스크립트 출력 맨 위의 지시를 그대로 따른다."


@dataclass(frozen=True)
class Job:
    name: str
    args: tuple[str, ...]
    schedule: str
    deliver: str  # planner, notice, local, 또는 팀원 전용 채널 ID
    agent: bool = False
    prompt: str = ""

    @property
    def script(self) -> str:
        return f"{self.name}.py"


def jobs(members: dict[str, str], planner_channel: str, notice_channel: str, context: bool = False) -> list[Job]:
    """members: GitHub 로그인 → 팀원 전용 채널 ID. context: 대화 기록 보관 폴더가 설정돼 매일 정리를 돌릴 수 있다."""
    out = [
        Job("central-briefing", ("briefing",), "0 9 * * *", notice_channel),
        Job("central-precheck", ("precheck",), "every 30m", planner_channel, agent=True, prompt=PRECHECK_PROMPT),
        Job("central-rule-prs", ("rule-prs",), "every 10m", planner_channel),
        Job("central-pull-harness", ("pull-harness",), "0 8 * * *", planner_channel),
        Job("central-knowledge", ("refresh-knowledge",), "every 1h", "local"),
    ]
    if context:
        out.append(Job("central-context", ("context-digest",), "0 19 * * *", planner_channel, agent=True,
                       prompt=PRECHECK_PROMPT))
    for login, channel in sorted(members.items()):
        out.append(Job(f"central-nudge-{login.lower()}", ("nudge", "--member", login), "0 10 * * *", channel))
    return out


def wrapper(harness_root: Path, job: Job, home: Path | None = None) -> str:
    """home을 주면 그 중앙 설정 폴더를 쓰게 한다(기본: <Hermes 폴더>/team_central)."""
    argv = (["--home", str(home)] if home else []) + list(job.args)
    return ("# 하네스 중앙 Hermes 예약 작업(자동 생성). 고치지 말고 harness/central/hermes_jobs.py로 다시 만든다.\n"
            "import sys\n"
            f"sys.path.insert(0, {str(harness_root)!r})\n"
            "from harness.central.cli import main\n"
            f"sys.exit(main({argv!r}))\n")


def deliver_target(job: Job) -> str:
    return "local" if job.deliver == "local" else f"discord:{job.deliver}"


def cron_command(job: Job) -> str:
    """PowerShell에 그대로 붙여 넣을 등록 명령."""
    parts = ["hermes", "cron", "create", "--name", job.name, "--script", job.script,
             "--deliver", deliver_target(job), "--no-wrap-response"]
    if not job.agent:
        parts.append("--no-agent")
    parts.append(f"'{job.schedule}'")
    if job.agent:
        parts.append(f"'{job.prompt}'")
    return " ".join(parts)


def write_wrappers(scripts_dir: Path, harness_root: Path, all_jobs: list[Job], home: Path | None = None) -> list[Path]:
    scripts_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for job in all_jobs:
        path = scripts_dir / job.script
        path.write_text(wrapper(harness_root, job, home), encoding="utf-8")
        written.append(path)
    return written
