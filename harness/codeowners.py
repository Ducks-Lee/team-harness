"""팀 저장소 .github/CODEOWNERS 만들기: harness/roles.json의 역할 폴더와 담당자로 PR 검토자를 정한다.

  python harness/codeowners.py            만든 내용을 화면에 출력한다(파일은 쓰지 않는다)
  python harness/codeowners.py > CODEOWNERS

규칙(아래 줄이 위 줄보다 우선한다)
  1. 역할 폴더: 그 역할을 맡은 팀원 모두(예: /mlops/는 ML과 인프라 담당)
  2. 공용 폴더(common 역할): PM
  3. 추가 규칙(codeowners.extra): 서빙에 쓰는 파일처럼 따로 정한 검토자
  4. 규칙 파일(codeowners.rule_paths): PM
표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROLES_FILE = Path(__file__).resolve().parent / "roles.json"
HEADER = ("# 이 파일은 하네스 저장소의 harness/codeowners.py가 harness/roles.json으로 만든다. 직접 고치지 않는다.\n"
          "# 브랜치 규칙의 \"코드 담당자 검토 필수\"는 켜지 않는다. GitHub가 PR마다 이 목록의 검토자에게 검토를 요청한다.\n")



def _pattern(path: str) -> str:
    """폴더는 끝에 /를 붙이고(그 아래 전부), README.md 같은 파일은 그 파일 하나만 잡는다."""
    p = path.strip("/")
    return f"/{p}" if "." in p.rsplit("/", 1)[-1].lstrip(".") else f"/{p}/"

def _owners(logins) -> str:
    return " ".join(f"@{x}" for x in logins)


def resolve_owners(names, roles: dict, pm: str) -> list[str]:
    """owners 값을 GitHub 로그인으로 바꾼다. "pm", "role:<역할>"(그 역할 팀원 모두), 그 밖은 로그인 그대로."""
    out = []
    for name in names:
        if name == "pm":
            found = [pm]
        elif name.startswith("role:"):
            role = name[5:]
            if role not in roles.get("roles", {}):
                raise ValueError(f"codeowners.extra의 없는 역할 이름: {role}")
            found = [login for login, rs in roles.get("members", {}).items() if role in rs]
        else:
            found = [name]
        out += [x for x in found if x not in out]
    return out


def build_codeowners(roles: dict) -> str:
    """roles.json 내용으로 CODEOWNERS 본문을 만든다(판단만, 파일을 읽거나 쓰지 않는다)."""
    conf = roles.get("codeowners") or {}
    pm = conf.get("pm")
    if not pm:
        raise ValueError("roles.json의 codeowners.pm이 비었다")
    role_folders = roles.get("roles", {})
    common = role_folders.get("common", [])
    folder_owners: dict[str, list[str]] = {}
    for login, names in roles.get("members", {}).items():
        for name in names:
            if name == "common":
                continue
            for folder in role_folders.get(name, []):
                folder_owners.setdefault(folder.strip("/"), [])
                if login not in folder_owners[folder.strip("/")]:
                    folder_owners[folder.strip("/")].append(login)
    lines = [HEADER, "# 역할 폴더: 그 역할 담당자"]
    lines += [f"{_pattern(folder)} {_owners(owners)}" for folder, owners in folder_owners.items()]
    lines += ["", "# 공용 폴더: PM"] + [f"{_pattern(f)} @{pm}" for f in common]
    extra = conf.get("extra") or []
    if extra:
        lines += ["", "# 따로 정한 파일" + (f": {conf['extra_note']}" if conf.get("extra_note") else "")]
        for rule in extra:
            if not rule.get("path") or not rule.get("owners"):
                raise ValueError(f"codeowners.extra 항목에 path와 owners가 있어야 한다: {rule}")
            owners = resolve_owners(rule["owners"], roles, pm)
            if not owners:
                raise ValueError(f"codeowners.extra 항목의 검토자가 비었다: {rule['path']}")
            lines.append(f"{rule['path']} {_owners(owners)}")
    lines += ["", "# 규칙 파일: PM"] + [f"{p} @{pm}" for p in conf.get("rule_paths", [])]
    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    try:
        sys.stdout.write(build_codeowners(json.loads(ROLES_FILE.read_text(encoding="utf-8"))))
    except ValueError as e:
        print(f"[실패] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
