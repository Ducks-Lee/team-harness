"""Hermes 태스크 흐름 설치: 팀 설정 파일 하나로 이 PC의 Hermes를 한 번에 맞춘다.

  python <하네스>/harness/hermes_flow/install.py --team <team.json> --team-repo <팀 저장소 폴더> [--me <GitHub 로그인>] [--dry-run]

하는 일(기존 파일은 고치기 전에 같은 폴더에 .bak-<시각>으로 남긴다)
  1. 개인 설정 쓰기: <Hermes 폴더>/team_flow/settings.json
  2. Hermes .env의 Discord 허용값: DISCORD_ALLOWED_USERS(나, 기획자), DISCORD_ALLOWED_CHANNELS, DISCORD_HOME_CHANNEL(내 채널), 명령 대기 상한 TERMINAL_MAX_FOREGROUND_TIMEOUT(60분)
  3. 상시 지시 파일: <Hermes 폴더>/SOUL.md
  4. Plane 연결: hermes mcp add plane (키는 ${PLANE_API_KEY} 참조로만 적는다)
  5. 예약 작업 스크립트(<Hermes 폴더>/scripts/team_*.py)와 예약 작업 다섯 개 등록
비밀값은 받지 않는다. PLANE_API_KEY는 사용자 환경 변수로 미리 넣어 둔다.
계층: 무엇을 바꿀지 정하는 함수(plan_*)는 순수 함수, 파일 쓰기와 hermes 명령은 Installer에만 있다.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.hermes_flow import settings as cfg

CLI = ROOT / "harness" / "hermes_flow" / "cli.py"
COMMAND_TIMEOUT = 3600  # 명령 하나를 기다리는 상한(초)
DEFAULT_COMMAND_TIMEOUT = 1800  # 봇이 대기 시간을 정하지 않은 명령의 대기 시간(초)
CLARIFY_TIMEOUT = 1800  # 승인·시작 버튼을 30분 띄워 둔다(Hermes 기본 90초는 자리를 비우면 놓친다)
CONFIG = (  # (설정 이름, 값, 실패 때 보일 이름)
    ("agent.clarify_timeout", str(CLARIFY_TIMEOUT), "버튼 대기 시간 설정"),
    # 봇이 명령에 대기 시간을 붙이지 않았을 때 쓰는 값(Hermes 기본 3분). .env보다 이 설정이 먼저다.
    ("terminal.timeout", str(DEFAULT_COMMAND_TIMEOUT), "기본 명령 대기 시간 설정"),
    ("display.language", "ko", "안내 문구 한국어 설정"),  # 버튼 질문, 종료·재시작 알림을 한국어로
    ("display.platforms.discord.tool_progress", "off", "도구 실행 표시 끄기"),  # 채널에 명령 줄이 쌓이지 않게
)
SOUL_TEMPLATE = ROOT / "harness" / "hermes_flow" / "SOUL.template.md"
LOCALE_KO = ROOT / "harness" / "hermes_flow" / "locale.ko.yaml"  # Discord에서 길게 보이는 Hermes 문구를 줄인다
SCRIPTS = {"team_candidates.py": ("candidates", "--notice"), "team_sync.py": "sync", "team_heartbeat.py": "heartbeat",
           "team_autopick.py": "auto-run", "team_pull_harness.py": "pull-harness"}


# ---- 무엇을 바꿀지(판단) ----

def plan_env(env_text: str, member: cfg.Member, planner_id: str) -> str:
    """Hermes .env에서 Discord 허용값 세 줄과 명령 대기 상한만 바꾸거나 더한다. 다른 줄(봇 토큰 등)은 그대로 둔다."""
    want = {"DISCORD_ALLOWED_USERS": f"{member.discord_id},{planner_id}",
            "DISCORD_ALLOWED_CHANNELS": member.channel_id,
            "DISCORD_HOME_CHANNEL": member.channel_id,
            # Hermes는 명령 하나를 기본 10분까지만 기다린다. 코딩 에이전트, 미리 검사, 승인(push 직전 검사 포함)은 더 걸릴 수 있다.
            "TERMINAL_MAX_FOREGROUND_TIMEOUT": str(COMMAND_TIMEOUT)}
    out, seen = [], set()
    for line in env_text.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in want:
            out.append(f"{key}={want[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in want.items() if k not in seen]
    return "\n".join(out) + "\n"


# 코딩 에이전트를 비대화 모드로 부르는 명령. 허락해 줄 사람이 없으므로 필요한 것만 미리 허용하고 push는 막는다.
CLAUDE_CMD = ('claude -p --permission-mode acceptEdits '
              '--allowedTools "Bash(python:*)" "Bash(python3:*)" "Bash(pytest:*)" "Bash(uv run:*)" '
              '"Bash(git status:*)" "Bash(git diff:*)" "Bash(git log:*)" "Bash(git show:*)" '
              '"Bash(git add:*)" "Bash(git commit:*)" '
              '--disallowedTools "Bash(git push:*)" "Bash(rm -rf:*)" -- "<지시>"')
# 작업 폴더의 git 기록은 원래 저장소의 .git에 있어서 커밋하려면 그 폴더도 쓰기 허용이 필요하다.
CODEX_CMD = ('codex exec -C <작업 폴더> --sandbox workspace-write '
             '--add-dir <작업 폴더에서 git rev-parse --git-common-dir 결과> "<지시>"')


def plan_soul(template: str, member: cfg.Member, harness_home: Path, base_branch: str = "dev") -> str:
    coder = "Claude Code" if member.coder == "claude" else "Codex"
    template = template.replace("{CODER_CMD}", CLAUDE_CMD if member.coder == "claude" else CODEX_CMD)
    return (template.replace("{NAME}", member.name).replace("{LOGIN}", member.login).replace("{BASE}", base_branch)
            .replace("{DISCORD_ID}", member.discord_id)
            .replace("{HARNESS}", harness_home.as_posix()).replace("{CODER}", coder))


def plan_script(cli: Path, command) -> str:
    args = ", ".join(repr(a) for a in ((command,) if isinstance(command, str) else command))
    return ("# 하네스 설치 스크립트가 만든 파일이다. 하네스 저장소를 옮기면 설치를 다시 실행한다.\n"
            "import subprocess\nimport sys\n\n"
            f"sys.exit(subprocess.call([sys.executable, {str(cli)!r}, {args}]))\n")


def plan_cron(member: cfg.Member) -> list[dict]:
    target = f"discord:{member.channel_id}"
    tz = ["--timezone", "Asia/Seoul"]
    return [
        {"name": "팀 후보 알림", "args": ["0 9 * * 1-5", "--name", "팀 후보 알림", "--no-agent",
                                      "--script", "team_candidates.py", "--deliver", target, "--no-wrap-response", *tz]},
        {"name": "팀 병합 확인", "args": ["every 10m", "--name", "팀 병합 확인", "--no-agent",
                                         "--script", "team_sync.py", "--deliver", target, "--no-wrap-response", *tz]},
        {"name": "팀 생존 신호", "args": ["every 5m", "--name", "팀 생존 신호", "--no-agent",
                                      "--script", "team_heartbeat.py", "--deliver", "local", *tz]},
        {"name": "팀 하네스 받기", "args": ["30 8 * * *", "--name", "팀 하네스 받기", "--no-agent",
                                       "--script", "team_pull_harness.py", "--deliver", target, "--no-wrap-response", *tz]},
        # 에이전트 없이 스크립트가 고르고 시작한 뒤 새 스레드에서 Hermes를 깨운다(autothread.py).
        {"name": "팀 자동 시작", "args": ["every 30m", "--name", "팀 자동 시작", "--no-agent",
                                      "--script", "team_autopick.py", "--deliver", target, "--no-wrap-response", *tz]},
    ]


MCP_PYTHON = "3.12"


def plan_mcp(team: cfg.Team) -> list[str]:
    # --args는 뒤의 값을 모두 먹으므로 맨 뒤에 둔다.
    # Python 판을 정한다: uvx가 free-threaded 판(3.14t)을 고르면 pywin32 휠이 없어 서버를 설치하지 못한다.
    return ["mcp", "add", "plane", "--command", "uvx",
            "--env", "PLANE_API_KEY=${PLANE_API_KEY}", f"PLANE_BASE_URL={team.plane_base_url}",
            f"PLANE_WORKSPACE_SLUG={team.workspace}", "--args", "--python", MCP_PYTHON, "plane-mcp-server"]


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI.sub("", text or "")


def mcp_registered(list_output: str, name: str = "plane") -> bool:
    """`hermes mcp list` 출력의 줄 첫 낱말이 서버 이름이다."""
    return any(line.split()[:1] == [name] for line in _plain(list_output).splitlines())


def mcp_disabled(list_output: str, name: str = "plane") -> bool:
    """등록은 됐지만 꺼진 서버(줄 끝에 'disabled')."""
    return any(line.split()[:1] == [name] and "disabled" in line for line in _plain(list_output).splitlines())


def parse_cron_list(list_output: str) -> dict[str, dict]:
    """`hermes cron list --all` 출력 → 작업 이름별 {id, state, deliver, monitor}. 작업 머리 줄은 '  <id> [active]' 꼴이다.

    monitor는 '감시 스크립트가 바뀌면 에이전트를 부르는' 옛 방식 작업인지다(목록의 Monitor 줄)."""
    jobs, current = {}, None
    for line in _plain(list_output).splitlines():
        head = re.match(r"^  (\S+) \[(\w+)\]\s*$", line)
        if head:
            current = {"id": head.group(1), "state": head.group(2), "deliver": "", "monitor": False}
            continue
        row = re.match(r"^    (Name|Deliver|Monitor):\s*(.*)$", line)
        if current is not None and row:
            if row.group(1) == "Name":
                jobs[row.group(2).strip()] = current
            elif row.group(1) == "Monitor":
                current["monitor"] = bool(row.group(2).strip())
            else:
                current["deliver"] = row.group(2).strip()
    return jobs


def jobs_to_recreate(listed: dict[str, dict], planned: list[dict]) -> list[str]:
    """돌리는 방식이 바뀌어 지우고 다시 만들 작업: 계획은 에이전트 없는 스크립트인데 있는 것은 옛 감시 방식."""
    return [job["name"] for job in planned
            if job["name"] in listed and "--no-agent" in job["args"] and listed[job["name"]].get("monitor")]


def planned_deliver(job: dict) -> str:
    args = job["args"]
    return args[args.index("--deliver") + 1]


def cron_fixes(listed: dict[str, dict], planned: list[dict]) -> list[list[str]]:
    """이미 있는 작업을 계획에 맞추는 명령: 멈췄거나 꺼졌으면 다시 켜고, 배달 목적지가 다르면 고친다."""
    out, recreate = [], set(jobs_to_recreate(listed, planned))
    for job in planned:
        have = listed.get(job["name"])
        if not have:
            continue
        if job["name"] in recreate:
            out.append(["cron", "remove", have["id"]])  # 다시 만드는 작업은 고치지 않는다
            continue
        if have["state"] != "active":
            out.append(["cron", "resume", have["id"]])
        if have["deliver"] != planned_deliver(job):
            out.append(["cron", "edit", have["id"], "--deliver", planned_deliver(job)])
        if "--no-wrap-response" in job["args"]:  # 목록에 보이지 않는 값이라 매번 맞춘다(영어 머리말·꼬리말 없이 보낸다)
            out.append(["cron", "edit", have["id"], "--no-wrap-response"])
    return out


def job_problems(listed: dict[str, dict], planned: list[dict]) -> list[str]:
    problems = []
    for job in planned:
        have = listed.get(job["name"])
        if not have:
            problems.append(f"예약 작업 '{job['name']}'이 등록되지 않았다")
        elif have["state"] != "active":
            problems.append(f"예약 작업 '{job['name']}'이 켜져 있지 않다({have['state']})")
        elif have["deliver"] != planned_deliver(job):
            problems.append(f"예약 작업 '{job['name']}'의 배달 목적지가 {have['deliver']}이다({planned_deliver(job)}이어야 한다)")
    return problems


# ---- 실행(인프라) ----

class Installer:
    def __init__(self, home: Path, hermes: list[str], dry_run: bool, out=print):
        self.home, self.hermes, self.dry, self.out = home, hermes, dry_run, out
        self.stamp = datetime.now().strftime("%Y%m%d%H%M%S")

    def write(self, path: Path, text: str) -> None:
        if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == text:
            self.out(f"[그대로] {path}")
            return
        if self.dry:
            self.out(f"[바꿀 예정] {path}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            shutil.copy2(path, path.with_name(f"{path.name}.bak-{self.stamp}"))
        path.write_text(text, encoding="utf-8", newline="\n")
        self.out(f"[썼다] {path}")

    def run(self, args: list[str], answer: str | None = None) -> tuple[int, str]:
        if self.dry:
            self.out("[실행할 예정] hermes " + " ".join(args))
            return 0, ""
        return self._call(args, answer)

    def existing(self, args: list[str]) -> str:
        return self._call(args)[1]

    def _call(self, args: list[str], answer: str | None = None) -> tuple[int, str]:
        """answer: 명령이 묻는 물음에 넣을 답(표준 입력). 없으면 표준 입력을 닫는다."""
        try:
            proc = subprocess.run([*self.hermes, *args], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", check=False, timeout=120, input=answer,
                                  stdin=None if answer is not None else subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return 124, "hermes 명령이 2분 안에 끝나지 않았다"
        return proc.returncode, (proc.stdout + proc.stderr)


def find_hermes() -> list[str]:
    exe = cfg.hermes_home() / "bin" / ("hermes.exe" if sys.platform == "win32" else "hermes")
    if exe.is_file():
        return [str(exe)]
    found = shutil.which("hermes")
    if found:
        return [found]
    raise FileNotFoundError("hermes 명령을 찾지 못했다. INSTALL.md 4장대로 Hermes를 먼저 설치한다")


def github_login() -> str:
    proc = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True, check=False)
    return proc.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="Hermes 태스크 흐름 설치")
    p.add_argument("--team", required=True, help="PM이 준 팀 설정 파일(team.json)")
    p.add_argument("--team-repo", required=True, help="팀 저장소를 받은 폴더")
    p.add_argument("--me", help="내 GitHub 로그인(비우면 gh로 확인)")
    p.add_argument("--worktree-root", help="태스크별 작업 폴더를 둘 곳(기본: 팀 저장소 옆 agent-work)")
    p.add_argument("--dry-run", action="store_true", help="바꿀 것만 보여 주고 아무것도 바꾸지 않는다")
    a = p.parse_args(argv)

    team_file = Path(a.team).resolve()
    team = cfg.load_team(team_file)
    me = a.me or github_login()
    if me not in team.members:
        print(f"[실패] 팀 설정 파일 members에 {me or '(GitHub 로그인 확인 실패)'}가 없다. --me로 정한다")
        return 1
    member = team.members[me]
    try:
        cfg.load_role_folders(me)
    except ValueError as e:
        print(f"[실패] {e}. PM에게 하네스 harness/roles.json에 역할을 넣어 달라고 한다")
        return 1
    repo = Path(a.team_repo).resolve()
    if not (repo / ".git").exists():
        print(f"[실패] 팀 저장소 폴더가 아니다: {repo}")
        return 1
    worktrees = Path(a.worktree_root).resolve() if a.worktree_root else repo.parent / "agent-work"
    if not cfg.plane_api_key():
        print("[주의] PLANE_API_KEY 환경 변수가 없다. INSTALL.md 6장대로 넣은 뒤 새 PowerShell에서 다시 실행한다")

    home = cfg.hermes_home()
    inst = Installer(home, find_hermes(), a.dry_run)
    env_path = home / ".env"
    env_text = env_path.read_text(encoding="utf-8", errors="replace") if env_path.is_file() else ""
    inst.write(env_path, plan_env(env_text, member, team.planner_discord_id))
    inst.write(home / "SOUL.md", plan_soul(SOUL_TEMPLATE.read_text(encoding="utf-8"), member, ROOT, team.base_branch))
    inst.write(home / "locales" / "ko.yaml", LOCALE_KO.read_text(encoding="utf-8"))
    for name, command in SCRIPTS.items():
        inst.write(home / "scripts" / name, plan_script(CLI, command))

    failed = []
    for key, value, label in CONFIG:
        rc, _ = inst.run(["config", "set", key, value])
        if rc != 0:
            failed.append(label)
    mcp_list = inst.existing(["mcp", "list"])
    if mcp_registered(mcp_list) and mcp_disabled(mcp_list):
        inst.run(["mcp", "enable", "plane"])
        if not a.dry_run and mcp_disabled(inst.existing(["mcp", "list"])):
            failed.append("Plane 연결 켜기")
            print("[실패] Plane 연결(plane)이 꺼져 있고 켜지지 않았다. hermes mcp enable plane을 실행해 본다")
    elif mcp_registered(mcp_list):
        print("[그대로] Plane 연결(plane)이 이미 있다")
    else:
        # mcp add는 연결 시험 뒤 "도구를 모두 켤까?"를 묻는다. 빈 줄(기본값: 모두)로 답한다.
        rc, out = inst.run(plan_mcp(team), answer="\n")
        if not a.dry_run:
            if mcp_registered(inst.existing(["mcp", "list"])):
                print("[했다] Plane 연결(plane)")
            else:
                failed.append("Plane 연결")
                print("[실패] Plane 연결이 저장되지 않았다. PLANE_API_KEY와 Plane 주소를 확인한다: " + out.strip()[-300:])
    planned = plan_cron(member)
    listed = parse_cron_list(inst.existing(["cron", "list", "--all"]))
    removed = set()
    for fix in cron_fixes(listed, planned):  # 이미 있는 작업이 꺼졌거나 다른 채널로 배달되면 맞춘다
        rc, out = inst.run(fix)
        if rc and not a.dry_run:
            print(f"[실패] {' '.join(fix)}: " + out.strip()[-300:])
            failed.append(f"예약 작업 고치기({' '.join(fix[1:3])})")
        elif fix[1] == "remove":
            removed.add(fix[2])
    for name in jobs_to_recreate(listed, planned):  # 옛 방식 작업을 지웠으면 아래에서 새로 만든다
        if listed[name]["id"] in removed:
            listed.pop(name)
    for job in planned:
        if job["name"] in listed:
            print(f"[그대로] 예약 작업 '{job['name']}'이 이미 있다")
            continue
        rc, out = inst.run(["cron", "create", *job["args"]])
        if rc and not a.dry_run:
            print(f"[실패] 예약 작업 '{job['name']}': " + out.strip()[-300:])
    if a.dry_run:
        print(f"[바꿀 예정] 팀 저장소 git 설정 harness.baseBranch = {team.base_branch}")
        print("[바꿀 예정] " + str(cfg.flow_home() / "settings.json"))
        print("바꾼 것은 없다. 확인했으면 --dry-run을 빼고 다시 실행한다.")
        return 0
    for problem in job_problems(parse_cron_list(inst.existing(["cron", "list", "--all"])), planned):
        failed.append(problem)
        print(f"[실패] {problem}")
    if failed:
        print("[실패] 설치가 끝나지 않았다: " + ", ".join(failed) + ". 원인을 고친 뒤 다시 실행한다(이미 된 것은 건너뛴다).")
        return 1
    # push 직전 검사와 Hermes가 같은 기준 브랜치를 쓰게 맞춘다(팀 저장소 폴더의 git 설정, 파일은 바꾸지 않는다).
    out = subprocess.run(["git", "-C", str(repo), "config", "harness.baseBranch", team.base_branch], check=False,
                         capture_output=True, text=True)
    if out.returncode != 0:
        print(f"[실패] 팀 저장소 git 설정 harness.baseBranch를 쓰지 못했다: {out.stderr.strip()}. 원인을 고친 뒤 다시 실행한다.")
        return 1
    # 개인 설정은 마지막에 쓴다. 설치 점검(setup_check)이 이 파일로 설치가 끝났는지 본다.
    inst.write(cfg.flow_home() / "settings.json", json.dumps(
        {"me": me, "team_file": str(team_file), "team_repo": str(repo), "worktree_root": str(worktrees)},
        ensure_ascii=False, indent=1) + "\n")
    print("[했다] 설치를 마쳤다. hermes gateway restart로 Hermes를 다시 켠 뒤, 내 채널에서 봇에게 \"후보\"라고 보내 확인한다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
