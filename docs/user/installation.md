# 설치와 실행

## 준비물

- Windows 10/11, Python 3.12. 공식 Windows Python에는 화면설정용 Tkinter가 포함됩니다.
- 넷파워 2001년 12월호판에 대응하는 설치·추출 완료 원본 클라이언트.
- [cnc-ddraw v7.1.0.0](https://github.com/FunkyFr3sh/cnc-ddraw/releases/tag/v7.1.0.0)의 `ddraw.dll`.

ZIP 또는 ISO 자체를 `--source`에 넘기지는 않습니다. 먼저 본인의 매체에서 클라이언트를 설치하거나 추출하고, **Main.exe가 있는 폴더**를 지정하세요. 설치 프로그램의 이름이나 배포판이 같아도 내부 실행 파일이 다르면 지원하지 않습니다.

지원 원본 `Main.exe`의 SHA-256:

```text
ec18c52895e2726bd4619ed3ced517f9d8813d6615d6007fe2b51100902c3f6a
```

필수 파일·폴더: `Main.exe`, `Arcane.cfg`, `Arcane.res`, `client/`, `field/`, `font/`, `Music/`, `sound/`, `sprite/`, `tile/`. `PInfo.dat`, `pInfo.bak`이 있으면 함께 복사합니다.

## 처음 준비하기

저장소를 내려받은 폴더의 PowerShell에서 실행합니다. 경로는 실제 원본과 DLL 위치로 바꾸세요.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe tools\prepare_runtime.py --source "C:\Games\ArcaneOriginal" --wrapper "C:\Downloads\cnc-ddraw\ddraw.dll" --check
.\.venv\Scripts\python.exe tools\prepare_runtime.py --source "C:\Games\ArcaneOriginal" --wrapper "C:\Downloads\cnc-ddraw\ddraw.dll"
.\Start_Arcane.cmd
```

게임 실행에는 외부 Python 패키지가 필요하지 않습니다. 개발 검사를 할 때만 `requirements-dev.txt`를 설치합니다.

준비 도구는 원본을 `inspection/extracted/Program_Executable_Files/`에 보존하고, 게임 자산과 수정된 실행 복사본을 `runtime/`에 만듭니다. 직접 지정한 원본 폴더는 수정하지 않습니다. 실행 파일 패치는 바이트와 해시를 확인하며, 기존 실행 복사본이 달라지면 교체 전 백업합니다. 설정의 기억된 계정은 실행 복사본에서 `local`로 바꿉니다.

외부 DLL은 자동 다운로드하지 않습니다. 릴리스의 DLL을 직접 준비하고 `--wrapper`로 지정하세요. 개발 당시 사용한 버전은 7.1.0.0입니다.

## 접속과 종료

1. `Start_Arcane.cmd`를 실행합니다. `.venv`가 있으면 그 Python을 사용합니다.
2. 실행 창의 `local-world-v20`과 `Kelly native purchase: ON`을 확인합니다.
3. `local` / `local`로 로그인해 캐릭터를 만들거나 선택합니다.
4. 게임을 먼저 종료하고 저장 처리가 끝나면 실행 창을 닫습니다.

서버는 `127.0.0.1:6100` 전용입니다. 외부 공개 서버나 여러 사용자 계정 서비스로 설정하지 않았습니다.

## 화면과 저장

`화면설정.cmd`에서 800×600, 1024×768, 1280×960, 1440×1080, 1600×1200 및 창 모드를 설정합니다. 내부 화면은 800×600이며 시야 확장이 아닌 4:3 확대입니다.

| 경로 | 용도 |
| --- | --- |
| `display-settings.json` | 개인 화면 설정 |
| `saves/arcane.sqlite3` | 캐릭터 저장, 현재 schema7 |
| `saves/backups/` | 실행·이관 전 저장 백업 |
| `logs/server-probe.log` | 서버·실행 진단 |
| `logs/client-patches.json` | 마지막 준비 도구의 패치 기록 |

이 경로들은 Git 공개 대상에서 제외됩니다. 기존 schema1~6은 백업 검증 후 이관합니다. schema7을 사용한 뒤 서버 코드만 구버전으로 되돌리지 마세요. 과거 저장 백업을 덮어쓰면 그 이후 진행이 반영되지 않습니다.

## 문제가 생겼다면

- **Python을 찾지 못함:** Python 3.12를 설치하고 위 가상환경 명령을 다시 실행합니다.
- **원본 해시가 다름:** 지원 배포판을 확인합니다. 검사를 제거하거나 임의 실행 파일에 패치를 적용하지 마세요.
- **포트 또는 저장이 사용 중:** 이전 게임과 실행 창을 정상 종료한 뒤 다시 시작합니다.
- **작은 제목 표시줄만 보임:** 실행기의 초기 창 크기 복구가 적용되어 있습니다. 화면 설정 후 재실행하고 증상을 기록합니다.
- **새 코드가 반영되지 않음:** 실행 중인 서버는 자동 갱신되지 않습니다. 게임과 실행 창을 종료하고 재실행합니다.
- **이동 불가:** `where`로 위치를 기록하고 `tp back` 또는 `home`을 사용합니다. 특정 지형·경계 재현 순서를 함께 남기세요.

추가 안내: [플레이](playing.md) · [현재 범위](status.md).
