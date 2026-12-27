"""Windows 작업 스케줄러에 하루 한 번 모으기를 등록·삭제한다(인프라). 시험에서는 같은 메서드의 가짜로 바꾼다."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TASK_NAME = "team-context-collect"


def python_for_task() -> str:
    """창이 뜨지 않게 pythonw를 쓰고, 없으면 지금 python을 쓴다."""
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return str(quiet if quiet.is_file() else exe)


class WindowsScheduler:
    def _run(self, args: list[str]) -> tuple[bool, str]:
        try:
            # schtasks는 콘솔 코드 페이지(한국어 Windows는 cp949)로 출력한다. Python UTF-8 모드에서 기본 해석에
            # 맡기면 출력을 읽지 못해 stdout이 None이 되므로, 코드 페이지를 정하고 못 읽는 글자는 바꿔 넣는다.
            out = subprocess.run(["schtasks", *args], capture_output=True, text=True, timeout=60, check=False,
                                 encoding="oem" if sys.platform == "win32" else None, errors="replace")
        except (OSError, subprocess.TimeoutExpired) as err:
            return False, str(err)
        return out.returncode == 0, ((out.stdout or "") + (out.stderr or "")).strip()

    def register(self, at: str, command: list[str]) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Windows 작업 스케줄러만 지원한다"
        return self._run(["/Create", "/F", "/SC", "DAILY", "/ST", at, "/TN", TASK_NAME,
                          "/TR", subprocess.list2cmdline(command)])

    def remove(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return True, ""
        ok, text = self._run(["/Delete", "/F", "/TN", TASK_NAME])
        return (True, "") if ok or not self.exists() else (False, text)

    def exists(self) -> bool:
        if sys.platform != "win32":
            return False
        return self._run(["/Query", "/TN", TASK_NAME])[0]
