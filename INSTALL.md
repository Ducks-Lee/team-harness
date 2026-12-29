# 팀원 PC 설치 안내서

**처음부터 끝까지 순서대로 따라 하면 내 PC에서 Hermes와 코딩 에이전트가 팀 규칙대로 돈다**

모든 명령은 Windows PowerShell에서 실행한다. 중간에 막히면 9장의 설치 점검 명령이 빠진 곳을 알려 준다.

| 순서 | 할 일 | 걸리는 시간 |
|---|---|---|
| 1장 | 준비물 확인 | 5분 |
| 2장 | 팀 저장소와 하네스 저장소 받기 | 5분 |
| 3장 | 코딩 에이전트, Docker, GitHub CLI 설치 | 20분 |
| 4장 | Hermes 설치와 ChatGPT(Codex) 구독 연결 | 15분 |
| 5장 | Discord 봇과 채널 연결 | 20분 |
| 6장 | Plane 키와 태스크 흐름 설치 | 10분 |
| 7장 | push 직전 검사 설치와 첫 실행 | 10분 |
| 8장 | 세션 시작 훅 신뢰 | 2분 |
| 9장 | 설치 점검 명령 실행 | 1분 |
| 10장 | 대화 기록 수집(동의한 팀원만) | 15분 |

## 설치 방법: 에이전트에게 맡기기(추천) 또는 직접 따라 하기

**방법 A. 코딩 에이전트에게 맡기기(추천)**

1. **직접 할 일 세 가지**
   - 1장 준비물(Git, Python)을 설치한다.
   - 3.1(Claude Code) 또는 3.2(Codex CLI) 가운데 하나를 설치하고 로그인한다.
   - 2장 1번대로 두 저장소를 받는다.
2. **팀 저장소 폴더에서 에이전트를 열고 아래 안내문을 붙여 넣는다**
   - 에이전트가 2장부터 9장까지 설치하고, 로그인·토큰·키 입력처럼 사람이 할 단계에서 멈춰 알려 준다.

````text
하네스 저장소의 INSTALL.md를 처음부터 끝까지 읽고, 내 Windows PC에 2장부터 9장까지 순서대로 설치해 줘. 이미 된 단계(저장소 받기, 지금 쓰는 코딩 에이전트 설치와 로그인)는 확인만 하고 건너뛴다.

규칙
1. 각 장의 명령은 INSTALL.md에 적힌 그대로 실행한다. 명령을 바꾸거나 지어내지 않는다.
2. 아래는 내가 직접 해야 하는 일이다. 해당 단계에 오면 멈추고, 무엇을 해야 하는지 알려 준 뒤 내가 끝났다고 답할 때까지 기다린다.
   - claude 로그인, codex 로그인, hermes auth add openai-codex의 ChatGPT 로그인(브라우저 인증)
   - gh auth login(GitHub 브라우저 인증), Docker Desktop 첫 실행 때 나오는 약관 동의
   - Discord 앱 만들기, 봇 토큰 복사, 봇 초대
   - hermes gateway setup(봇 토큰을 입력하므로 내 PowerShell 창에서 직접 실행한다)
   - Plane API 키 만들기와 PLANE_API_KEY 환경 변수 넣기, PM에게 팀 설정 파일 받기
   - 에이전트 첫 실행 때 나오는 세션 훅 신뢰 승인
3. 토큰, API 키, 웹훅 주소는 대화, 파일, 커밋, 로그에 쓰지 않는다. 내가 값을 알려 주겠다고 해도 받지 말고, 내가 직접 입력할 명령만 알려 준다.
4. 관리자 권한이 필요하거나 이미 설치된 프로그램을 지워야 하면 멈추고 먼저 묻는다.
5. 각 장이 끝나면 확인 명령(--version, hermes doctor 등)을 실제로 실행해 결과를 보여 준다. 실행하지 않은 것을 됐다고 말하지 않는다.
6. 마지막에 팀 저장소 루트에서 python $env:HARNESS_HOME\harness\setup_check.py를 실행하고 출력을 그대로 보여 준다. [실패]가 남았으면 고치는 방법대로 고치고 다시 실행한다. [확인 못 함]은 내가 직접 확인할 일로 목록을 만들어 알려 준다.
7. git push, 원격 저장소 변경, 브랜치 변경은 하지 않는다.
8. 설치가 끝날 때까지(9장 점검의 [실패]가 0이 될 때까지) 봇에게 태스크 시작을 지시하지 않고, Plane 태스크 상태·라벨·댓글을 바꾸지 않고, push하지 않는다. 6장 설치 스크립트는 먼저 --dry-run으로 돌려 바꿀 것을 보여 준 뒤 실행한다.
9. 10장(대화 기록 수집)은 하지 않는다. 내가 직접 동의하고 켠다.
````

**방법 B. 직접 따라 하기**: 1장부터 9장까지 순서대로 따라 한다.

## 1. 준비물

1. **계정 네 가지**
   - GitHub 계정: 팀 저장소(`encore-ai-campus/MLO01-FINAL-5TEAM`)에 접근 권한이 있어야 한다.
   - ChatGPT 구독 계정: Hermes가 쓴다.
   - Claude 또는 ChatGPT 구독 계정: 코딩 에이전트(Claude Code 또는 Codex)가 쓴다.
   - Discord 계정과, 팀 Discord 서버에서 봇을 초대할 권한(서버 관리 권한이 없으면 PM에게 부탁한다).
2. **먼저 설치할 프로그램 세 가지**
   - Git for Windows: https://git-scm.com/downloads/win 에서 받아 설치한다.
   - Python 3.12 이상: https://www.python.org/downloads/ 에서 받아 설치한다. 설치 화면에서 "Add python.exe to PATH"를 켠다.
   - uv: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`로 설치한다. 코딩 에이전트가 테스트를 `uv run --no-project --with pytest python -m pytest`로 돌린다. Hermes는 자체 Python을 쓰므로 PC의 Python에 pytest를 깔아도 Hermes 쪽에서는 보이지 않는다.
3. **설치 확인**
   - 새 PowerShell을 열고 `git --version`, `python --version`, `uv --version`이 버전을 보여 주는지 확인한다.
   - 이어서 `uv run --no-project --with pytest python -c 0`을 한 번 실행해 pytest를 미리 받아 둔다. Codex는 인터넷이 막힌 상태로 코딩하므로, 미리 받아 두지 않으면 테스트를 돌리지 못한다.

## 2. 팀 저장소와 하네스 저장소 받기

저장소는 두 개다. 팀 저장소에는 서비스 코드와 팀 규칙이, 하네스 저장소에는 검사 도구와 이 안내서가 있다.

1. **두 저장소를 같은 폴더에 받음**
   - 작업할 폴더에서 아래를 실행한다. GitHub 로그인 창이 뜨면 로그인한다.
   - `git clone https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git`
   - `git clone https://github.com/Ducks-Lee/team-harness.git team-harness`
2. **팀 저장소는 dev 브랜치로**
   - `cd MLO01-FINAL-5TEAM`
   - `git switch dev`
   - 이후 명령은 따로 적지 않으면 이 폴더(팀 저장소 루트)에서 실행한다.
3. **하네스 저장소 위치를 환경 변수로 저장**
   - 아래를 실행하되 경로는 하네스 저장소를 받은 실제 폴더로 바꾼다.
   - `[Environment]::SetEnvironmentVariable("HARNESS_HOME", "C:\work\team-harness", "User")`
   - 새 PowerShell을 열어야 적용된다. `echo $env:HARNESS_HOME`으로 확인한다.
   - 세션 시작 훅과 에이전트 규칙의 명령이 이 값으로 하네스 저장소를 찾는다.

## 3. 코딩 에이전트, Docker, GitHub CLI 설치

Claude Code와 Codex CLI 중 구독하고 있는 것을 하나 이상 설치한다. 둘 다 설치해도 된다. Docker와 GitHub CLI는 push 직전 검사가 쓴다.

### 3.1 Claude Code

1. **Claude Code 설치**
   - `irm https://claude.ai/install.ps1 | iex`
   - 관리자 권한은 필요 없다. 설치가 끝나면 새 PowerShell을 연다.
2. **설치 확인**
   - `claude --version`이 버전을 보여 주면 된다.
3. **구독 계정으로 로그인**
   - 저장소 루트에서 `claude`를 실행하고 브라우저 안내를 따라 로그인한다.
   - 로그인 상태 확인: `claude auth status`(로그인했으면 종료 코드 0)

### 3.2 Codex CLI

1. **Codex CLI 설치**
   - `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"`
   - npm을 쓰는 경우: `npm install -g @openai/codex`
2. **ChatGPT 계정으로 로그인**
   - `codex`를 실행하고 "Sign in with ChatGPT"를 고른다.
   - 로그인 상태 확인: `codex login status`

### 3.3 Docker Desktop

1. **설치**
   - https://docs.docker.com/desktop/setup/install/windows-install/ 에서 Docker Desktop을 받아 설치 안내를 따른다.
   - 설치가 끝나면 Docker Desktop을 켠다. 폴더 테스트를 돌릴 때마다 켜져 있어야 한다.
2. **설치 확인**
   - `docker info`가 오류 없이 서버 정보를 보여 주면 된다.
3. **디스크 공간**
   - 검사 이미지 세 개와 시험용 PostgreSQL 이미지가 약 4.7GB를 쓴다.

### 3.4 GitHub CLI

1. **설치**
   - `winget install --id GitHub.cli`
   - 설치가 끝나면 새 PowerShell을 연다.
2. **로그인**
   - `gh auth login --web`을 실행하고 브라우저에서 GitHub 계정으로 승인한다.
   - 로그인 상태 확인: `gh auth status`
   - 검사를 통과한 커밋에 통과 표시를 붙일 때와, push한 브랜치의 역할 폴더를 확인할 때 내 GitHub 계정을 쓴다.

## 4. Hermes 설치와 구독 연결

### 4.1 설치

1. **Hermes 설치**
   - `iex (irm https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1)`
   - 관리자 권한은 필요 없다. `%LOCALAPPDATA%\hermes`에 깔리고 `hermes` 명령이 등록된다.
   - 설치가 끝나면 PowerShell 창을 새로 연다. 설치 전에 열어 둔 창에서는 `hermes` 명령을 찾지 못한다.
2. **설치 확인**
   - `hermes doctor`를 실행한다. 문제가 없으면 종료 코드 0이다.
   - 문제가 나오면 `hermes doctor --fix`를 실행한다.

### 4.2 ChatGPT(Codex) 구독 연결

1. **ChatGPT 계정으로 로그인**
   - `hermes auth add openai-codex --type oauth --browser`를 실행한다.
   - 브라우저가 열리면 ChatGPT 계정으로 승인한다. Codex CLI 로그인과는 따로 한 번 더 해야 한다.
2. **모델 제공처를 ChatGPT 구독으로 선택**
   - `hermes model`을 실행하고 "ChatGPT or Codex Subscription"과 모델을 고른다.
   - 목록에 `gpt-6.2-sol`이 있으면 그것을 고른다. 요금제에 따라 없을 수 있으며, 없으면 기본값(`gpt-6-sol`)을 그대로 둔다.
3. **로그인 상태 확인**
   - `hermes auth status openai-codex`를 실행해 `logged in`이 나오는지 본다.

## 5. Discord 봇과 채널 연결

팀원마다 봇이 하나씩 필요하다. 내 봇은 내 PC의 Hermes에만 연결한다.

### 5.1 봇 만들기

1. **봇 만들기**
   - https://discord.com/developers/applications 에서 New Application을 눌러 앱을 만든다. 이름은 "이름-hermes"처럼 누구 봇인지 알 수 있게 짓는다.
2. **설치 화면 설정**
   - 왼쪽 메뉴 Installation(설치)에서 Install Link(설치 링크)를 None(없음)으로 바꾸고 저장한다.
   - 이렇게 해야 다음 단계에서 Public Bot(공개 봇)을 끌 수 있다.
3. **Bot 화면 설정**
   - Public Bot(공개 봇)을 끈다. 다른 사람이 내 봇을 자기 서버에 초대하지 못하게 하기 위해서다.
   - Requires OAuth2 Code Grant(OAuth2 코드 승인 필요)와 Presence Intent는 끈다.
   - Message Content Intent와 Server Members Intent를 켠다. Message Content Intent를 켜지 않으면 Discord가 연결을 거부한다.
   - 화면 아래에 뜨는 Save Changes(변경 사항 저장)를 누른다. 저장하지 않고 화면을 떠나면 바꾼 내용이 사라진다.
4. **봇 토큰 복사**
   - Reset Token(토큰 초기화)을 눌러 나온 토큰을 복사한다. 한 번만 보이므로 5.2의 3번에서 바로 쓴다.
   - 토큰은 채팅, 문서, 커밋에 붙여 넣지 않는다. 실수로 붙여 넣었으면 Reset Token을 다시 눌러 새 토큰으로 바꾼다.
5. **내 서버에 초대**
   - 아래 주소의 `YOUR_APP_ID`를 앱의 Application ID로 바꿔 브라우저에서 열고, 팀 서버를 골라 승인한다. Public Bot을 꺼도 이 주소로는 초대된다.
   - `https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=309237763136`

### 5.2 내 채널과 사용자 연결

1. **내 전용 채널 확인**
   - 팀 Discord 서버에서 내 담당자 채널의 이름을 확인한다. 채널이 없으면 PM에게 만들어 달라고 한다.
   - 봇이 그 채널을 읽고 쓸 수 있게 채널 권한에서 내 봇을 추가한다.
2. **내 ID는 PM이 팀 설정 파일에 넣음**
   - 내 Discord 사용자 ID, 내 채널 ID, 기획자 ID는 PM이 팀 설정 파일(6장)에 넣어 준다. 직접 복사할 필요가 없다.
3. **Hermes에 연결**
   - `hermes gateway setup`을 실행하고 Discord를 고른다. 토큰을 물으면 5.1의 4번에서 복사한 토큰을 붙여 넣는다.
   - 설정은 Hermes 데이터 폴더(`%LOCALAPPDATA%\hermes`)의 `.env` 파일에 저장된다. 나(봇을 만든 사람)는 자동으로 허용 사용자에 들어간다.
   - Home channel ID를 물으면 비워 두고 Enter를 누른다. 6장 설치 스크립트가 넣는다.
   - 설정이 끝나면 게이트웨이가 바로 켜진다.
4. **내 글과 기획자 글만 받게 제한**
   - 6장 설치 스크립트가 `.env`에 아래 세 값을 넣는다. 손으로 고치지 않는다.
   - `DISCORD_ALLOWED_USERS`: 내 사용자 ID와 기획자 사용자 ID
   - `DISCORD_ALLOWED_CHANNELS`: 내 채널 ID
   - `DISCORD_HOME_CHANNEL`: 내 채널 ID(Hermes가 먼저 알림을 보내는 곳)
5. **게이트웨이 상태 확인과 다시 켜기**
   - 상태 확인: `hermes gateway status`. `Gateway process running`이 나오면 켜져 있다.
   - 같은 결과에 `Scheduled Task registered`가 없으면 `hermes gateway install`을 실행해 Windows 로그인 때 자동으로 켜지게 한다(처음에 Windows 확인 창이 한 번 뜬다).
   - `.env`를 고친 뒤에는 `hermes gateway restart`로 다시 켠다.
6. **동작 확인**
   - 내 채널에서 `@`를 치고 자동 완성 목록에서 봇 이름을 골라 인사를 보낸다.
   - 봇을 초대하면 봇과 같은 이름의 역할이 함께 생겨 목록에 둘이 나온다. 역할을 고르면 봇이 반응하지 않으므로 봇 계정을 고른다.
   - 봇은 받은 메시지에 👀를 달고, 그 메시지 아래에 스레드를 만들어 답한다. 이어서 시킬 일은 그 스레드 안에 멘션 없이 보낸다.
   - 👀도 붙지 않으면 `%LOCALAPPDATA%\hermes\logs\gateway.log`를 열어 본다.
   - **멘션 주의**: 아래 경우 봇은 메시지를 받지 않고, gateway.log에도 아무 기록을 남기지 않는다.
     1. 내 채널이 아닌 채널이나 다른 채널의 스레드에 보낸 메시지. 봇은 6장 설치 때 정한 내 채널에서만 답한다. 보내기 전에 화면 위쪽의 채널 이름이 내 봇 채널인지 본다(Discord는 마지막에 보던 채널을 열어 두므로, 같은 서버의 일반 채널에 보내기 쉽다).
     2. `@봇이름`을 글자로만 친 메시지. 자동 완성 목록에서 봇 계정을 골라 파란 멘션으로 바뀌어야 한다.
     3. 봇과 같은 이름의 역할을 고른 메시지
     4. 보낸 뒤 수정한 메시지. 봇은 새 메시지만 받는다. 멘션을 빠뜨렸으면 수정하지 말고 새로 보낸다.
7. **반응과 승인 카드 읽는 법**
   - ✅는 봇이 답을 마쳤다는 뜻이다. 작업이 성공했다는 뜻은 아니므로 답의 내용을 읽는다.
   - 봇이 위험할 수 있는 명령을 실행하려 하면 "needs your OK" 카드가 뜬다. 5분 안에 누르지 않으면 그 명령은 실행되지 않는다.
   - Allow Once는 이번 한 번만, Allow Session은 이 대화 동안 허용한다. Always Allow는 누르지 않는다.

## 6. Plane 키와 태스크 흐름 설치

Hermes가 할 일 후보를 알리고, 태스크를 시작하고, 승인 뒤 push·PR을 하게 만든다. 설치 스크립트 하나가 Hermes 설정을 한 번에 맞춘다.

1. **Plane API 키를 환경 변수로**
   - Plane에 로그인해 내 프로필 설정의 API 토큰 화면에서 키를 만든다(화면 이름은 Plane 버전마다 다를 수 있다).
   - `[Environment]::SetEnvironmentVariable("PLANE_API_KEY", "여기에 키", "User")`를 실행하되, 따옴표 안을 내 키로 바꾼다.
   - 새 PowerShell을 열어야 적용된다. 키는 채팅, 문서, 커밋에 붙여 넣지 않는다.
   - push 직전 검사도 이 키로 태스크의 '고칠 폴더'를 읽는다. 역할 폴더 밖 파일을 고치는 태스크는 브랜치 이름이나 커밋 메시지에 태스크 번호를 넣는다.
2. **팀 설정 파일 받기**
   - PM에게 팀 설정 파일(`team.json`)을 받아 팀 저장소 밖, 예를 들어 `C:\work\team.json`에 둔다.
   - 이 파일에는 Plane 주소, 팀원별 Discord ID와 채널 ID, Plane 사용자 ID가 들어 있다. 비밀값은 없지만 팀 밖에 공유하지 않는다.
   - 형식은 하네스 저장소 `harness/templates/team.example.json`에 있다.
3. **먼저 바꿀 것만 보기**
   - `python $env:HARNESS_HOME\harness\hermes_flow\install.py --team C:\work\team.json --team-repo C:\work\MLO01-FINAL-5TEAM --dry-run`
   - 내 GitHub 로그인은 GitHub CLI로 알아낸다. 다르면 `--me <로그인>`을 붙인다.
4. **설치**
   - 같은 명령에서 `--dry-run`을 빼고 실행한다. 기존 파일은 고치기 전에 같은 폴더에 `.bak-<시각>` 이름으로 남는다.
   - 하는 일: Hermes `.env`의 Discord 허용값과 명령 대기 상한(60분), Hermes 설정(기본 명령 대기 30분, 버튼 30분, 한국어 안내, 도구 실행 표시 끔), 상시 지시 파일(`SOUL.md`), Plane 연결, 예약 작업 여섯 개(아침 9시 후보 알림, 10분마다 PR 병합 확인, 5분마다 생존 신호, 15분마다 하네스 받기, 30분마다 자동 시작 확인, 5분마다 담당 태스크와 PR 변동 알림. 자동 시작한 태스크는 담당자 채널의 새 스레드에서 진행한다).
   - Plane 연결과 예약 작업이 실제로 등록됐는지 확인하고, 하나라도 빠지면 `[실패]`와 함께 종료 코드 1로 끝난다. 원인을 고쳐 다시 실행하면 이미 된 것은 건너뛴다.
   - 내 GitHub 계정이 하네스 `harness/roles.json`에 없으면 설치하지 않는다. PM에게 역할을 넣어 달라고 한다.
   - 팀 저장소 폴더의 git 설정 `harness.baseBranch`를 팀 설정 파일의 기준 브랜치로 맞춘다. Hermes는 이 브랜치에서 작업 브랜치를 만들고, push 직전 검사는 dev, doc, infra 가운데 가장 가까운 브랜치가 여럿일 때 이 브랜치를 먼저 고른다.
   - 태스크별 작업 폴더는 팀 저장소 옆 `agent-work` 폴더에 생긴다. 바꾸려면 `--worktree-root <폴더>`를 붙인다.
5. **다시 켜고 확인**
   - `hermes gateway restart`로 Hermes를 다시 켠다.
   - `hermes cron list`에 "팀 후보 알림", "팀 병합 확인", "팀 생존 신호", "팀 자동 시작", "팀 변동 알림"이 보이면 된다.
   - 내 채널에서 봇을 멘션하고 "후보"라고 보내면 봇이 스레드를 만들고 할 일 후보를 보낸다. 그 스레드 안에서는 멘션 없이 "1 시작"처럼 이어서 보낸다.
6. **(선택) 한도에 걸리면 이어 쓸 구독 계정 추가**
   - 코딩 에이전트가 구독 사용량 한도에 걸리면, Hermes가 같은 에이전트를 추가 계정으로 바꿔 같은 작업 폴더에서 이어 돌린다. 추가 계정이 없으면 한도에서 멈추고 알린다.
   - 홈 폴더에 `.codex-2`(Claude Code는 `.claude-2`)처럼 기본 폴더 이름 뒤에 `-`를 붙인 폴더로 로그인만 하면 된다. 다시 설치하거나 Hermes를 다시 켤 필요는 없다. 로그인 정보는 그 폴더 안에만 저장되고 기본 계정은 그대로 남는다.
     - Codex: `$env:CODEX_HOME="$HOME\.codex-2"; codex login`
     - Claude Code: `$env:CLAUDE_CONFIG_DIR="$HOME\.claude-2"; claude` 를 실행한 뒤 화면에서 `/login`
     - 로그인한 뒤 PowerShell 창을 닫는다(환경 변수는 그 창에만 걸린다).
   - 계정이 여럿이면 `.codex-3`처럼 더 만든다. 폴더 이름 순서대로 쓴다. 로그인이 만료된 계정은 건너뛰고 알린다.
   - 다음 계정은 멈춘 대화를 불러와 그 대화에 이어서 일한다. 불러오지 못하면 작업 폴더 상태(바뀐 파일, 커밋)를 보고 남은 일부터 새로 시작한다.
   - 기본 계정으로 먼저 돌리고, 한도에 걸릴 때만 추가 계정으로 넘긴다. 다음 코딩 단계는 다시 기본 계정부터 시작한다.

## 7. push 직전 검사 설치와 첫 실행

1. **훅 설치**
   - 팀 저장소 루트에서 `python $env:HARNESS_HOME\harness\pre_push_check.py --install`을 실행한다.
   - 이후 git push 직전에 비밀값 점검, 하네스 검사, 에이전트 규칙 확인, 바뀐 폴더의 테스트(Docker)를 돌리고, 하나라도 실패하면 push를 막는다.
2. **설치 확인**
   - `python $env:HARNESS_HOME\harness\pre_push_check.py --check-installed`가 종료 코드 0이면 설치된 것이다.
3. **첫 실행으로 검사 이미지 준비**
   - Docker Desktop을 켠 뒤 `git fetch origin`, 이어서 `python $env:HARNESS_HOME\precheck.py`를 실행한다.
   - 처음에는 검사 이미지를 만드느라 10분 안팎 걸린다.
   - 그 뒤에는 바뀐 폴더에 따라 걸린다. 상점 웹만 바꾸면 약 40초, 세 묶음이 모두 돌면 약 3분이다.

## 8. 세션 시작 훅 신뢰

1. **훅이 하는 일**
   - 에이전트 세션을 시작하면 내 PC의 규칙이 dev 최신판과 같은지 자동으로 확인한다.
   - 훅 파일은 팀 저장소에 들어 있다: `.claude/settings.json`(Claude Code), `.codex/hooks.json`(Codex).
   - 훅은 `HARNESS_HOME`(2장 3번)이 가리키는 하네스 저장소의 스크립트를 부른다.
2. **처음 한 번 승인**
   - 저장소 루트에서 `claude` 또는 `codex`를 처음 실행하면 이 훅을 믿을지 묻는다.
   - 파일 내용을 확인했으면 승인한다. 승인하지 않으면 훅이 돌지 않는다.

## 9. 설치 점검 명령 실행

1. **점검 실행**
   - 팀 저장소 루트에서 `python $env:HARNESS_HOME\harness\setup_check.py`를 실행한다.
2. **결과 읽기**
   - 항목마다 [통과], [실패], [확인 못 함] 중 하나와 고치는 방법이 나온다.
   - 실패가 하나라도 있으면 종료 코드 1이다. 고친 뒤 다시 실행해 실패가 0이 될 때까지 반복한다.
   - 점검 명령은 비밀값이 있는지만 보고 값은 출력하지 않는다.
3. **[확인 못 함]은 직접 확인**
   - 세션 훅 신뢰 승인(8장), Hermes의 ChatGPT 로그인(`hermes auth status openai-codex`), Discord 봇 연결(`hermes gateway status`)은 공식 문서에 자동 판정 기준이 없어 직접 본다.

## 10. 대화 기록 수집(동의한 팀원만)

**대화 기록 수집에 동의하기 전에는 이 장의 어떤 단계도 하지 않는다.** 켜지 않아도 다른 기능은 모두 그대로 돈다.

켜면 이 PC에서 팀 저장소(같은 저장소의 작업 트리와 다른 위치에 받은 사본 포함)와 Hermes 작업 폴더에서 나눈 Claude Code·Codex 대화(한도 때 이어 쓰는 추가 구독 계정 폴더의 대화 포함)와, Hermes(Discord 봇)와 Discord에서 나눈 대화를 하루 한 번 모아, 비밀값을 가린 뒤 팀 공유 폴더에 올린다. Hermes가 스스로 고친 스킬 파일의 수정 전후 차이도 함께 올린다. PM PC가 이 대화로 팀 맥락 문서 변경안(PR)을 만든다. 무엇을 모으고 무엇을 가리는지는 켜는 명령이 먼저 보여 준다.

1. **Nextcloud 동기화 프로그램 설치(Windows)**
   - https://nextcloud.com/install/#install-clients 에서 Windows용 데스크톱 프로그램을 받아 설치한다.
   - 팀 공유 폴더 주소는 PM에게 받는다. 프로그램을 처음 켜면 그 주소를 넣고, 브라우저에서 내 Nextcloud 계정으로 로그인해 연결을 허용한다.
   - 동기화할 폴더 선택 화면에서 팀이 쓰는 공유 폴더를 고른다. 로컬 폴더 위치는 기본값(예: `C:\Users\<내 이름>\Nextcloud`)을 써도 된다.
2. **보관 폴더 경로 확인**
   - 동기화가 끝나면 탐색기에서 공유 폴더 안의 대화 기록 보관 폴더(예: `<Nextcloud 폴더>\share\ai-chat-logs`)가 보이는지 확인한다. 폴더 이름은 PM에게 확인한다.
   - PowerShell에서 `Test-Path "<보관 폴더 경로>"`가 `True`를 출력하면 된다.
3. **켜기(동의한 뒤)**
   - 설정 한 줄: 보관 폴더 경로. 명령 하나: `python $env:HARNESS_HOME\harness\team_context\cli.py enable --archive-dir "<보관 폴더 경로>"`
   - 명령이 모으는 것, 가리는 것, 올리는 곳, 끄는 법을 보여 준다. 읽고 동의하면 `동의`를 입력한다.
   - 팀원 이름과 모을 폴더는 6장의 태스크 흐름 설정(GitHub 계정, 팀 저장소 폴더, Hermes 작업 폴더)에서 가져온다. 6장을 하지 않았으면 `--member <GitHub 계정> --repo <팀 저장소 폴더>`를 붙인다.
   - 켜면 작업 스케줄러에 `team-context-collect`가 등록돼 매일 18시에 모은다. 시각을 바꾸려면 `--at 20:00`을 붙인다.
   - 바로 한 번 모아 보려면 `python $env:HARNESS_HOME\harness\team_context\cli.py collect`를 실행한다.
4. **상태 확인**
   - `python $env:HARNESS_HOME\harness\team_context\cli.py status` 또는 9장 점검의 "대화 기록 수집" 줄에서 켜짐·꺼짐, 보관 폴더, 마지막 모은 시각을 본다.
5. **끄기**
   - `python $env:HARNESS_HOME\harness\team_context\cli.py disable`을 실행하면 작업 스케줄러에서 지우고 더는 모으지 않는다.
   - 이미 올린 파일은 지우지 않는다. 지우려면 보관 폴더 안의 내 폴더를 직접 지운다.
