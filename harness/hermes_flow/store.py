"""이 PC의 상태 파일(인프라): 진행 중 태스크, 자동 시작 상태, 마지막 후보 목록.

위치: <Hermes 폴더>/team_flow/state.json. 여러 예약 작업이 동시에 고칠 수 있어 잠금 파일로 차례를 지킨다.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

EMPTY = {"auto": {"mode": "off"}, "last_candidates": [], "running": {}}


class Store:
    def __init__(self, home: Path):
        self.home = home
        self.path = home / "state.json"
        self.lock = home / "state.lock"

    def read(self) -> dict:
        if not self.path.is_file():
            return json.loads(json.dumps(EMPTY))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for key, value in EMPTY.items():
            data.setdefault(key, json.loads(json.dumps(value)))
        return data

    def write(self, data: dict) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    @contextmanager
    def editing(self, wait_seconds: float = 30):
        """잠금을 잡고 상태를 읽어 넘긴 뒤, 블록이 끝나면 저장한다."""
        self.home.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + wait_seconds
        while True:
            try:
                fd = os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    age = time.time() - self.lock.stat().st_mtime
                except FileNotFoundError:  # 그 사이 다른 프로세스가 잠금을 풀었다
                    continue
                if age > 600:  # 10분 넘은 잠금은 죽은 프로세스의 것
                    self.lock.unlink(missing_ok=True)
                    continue
                if time.time() > deadline:
                    raise TimeoutError("상태 파일 잠금을 얻지 못했다")
                time.sleep(0.2)
        try:
            data = self.read()
            yield data
            self.write(data)
        finally:
            os.close(fd)
            self.lock.unlink(missing_ok=True)
