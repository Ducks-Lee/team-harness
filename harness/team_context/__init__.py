"""대화 기록 수집(팀원 PC): 이 프로젝트의 Claude Code·Codex 대화를 가려서 팀 공유 폴더에 모은다.

PM 저장소 tools/team-context(Node)의 collect와 같은 결과(보관 경로, 목록 형식, 가린 내용, 해시)를 낸다.
팀원 본인이 동의하고 개인 설정에서 켜야만 모은다. 기본은 꺼짐이다.

계층
  도메인: jsjson.py(Node JSON.parse·JSON.stringify와 같은 결과), redact.py(가림 규칙), domain.py(대화 고르기, 목록 판정, 동의 문구)
  인프라: files.py(파일, 잠금), scheduler.py(Windows 작업 스케줄러)
  응용: app.py(모으기, 켜기, 끄기, 상태)
  표현: cli.py
"""
