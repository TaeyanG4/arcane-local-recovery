# 설치와 실행

## 준비물

- Windows 10/11, Python 3.12. 공식 Windows Python에는 화면설정용 Tkinter가 포함됩니다.
- Rust stable의 x64 MSVC 도구 체인과 Visual Studio Build Tools의 C++ 빌드 도구·Windows SDK. `cargo --version`이 동작해야 합니다. SQLite를 포함한 Rust 서버를 처음 빌드할 때 필요합니다.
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

실행기는 `Cargo.lock`에 고정된 의존성으로 Rust 서버의 release 빌드를 확인합니다. 첫 실행에는 의존성 다운로드와 컴파일 시간이 필요하며, 이후에는 변경된 부분만 다시 빌드합니다. 빌드가 실패하면 게임을 시작하지 않습니다. 실행·설정 도구에는 외부 Python 패키지가 필요하지 않습니다. 개발 검사를 할 때만 `requirements-dev.txt`를 설치합니다.

준비 도구는 원본을 `inspection/extracted/Program_Executable_Files/`에 보존하고, 게임 자산과 수정된 실행 복사본을 `runtime/`에 만듭니다. 직접 지정한 원본 폴더는 수정하지 않습니다. 실행 파일 패치는 바이트와 해시를 확인하며, 기존 실행 복사본이 달라지면 교체 전 백업합니다. 최초 준비 때 설정의 기억된 계정은 실행 복사본에서 `local`로 바꿉니다. 이후에는 기존 `runtime/Arcane.cfg`의 단축키·환경설정을 보존합니다.

외부 DLL은 자동 다운로드하지 않습니다. 릴리스의 DLL을 직접 준비하고 `--wrapper`로 지정하세요. 개발 당시 사용한 버전은 7.1.0.0입니다.

## 기존 설치 업데이트

1. 게임과 기존 실행기를 정상 종료합니다.
2. 저장소의 최신 소스를 받습니다. Git으로 설치했다면 로컬 변경을 보존한 상태에서 갱신합니다.
3. 최초 설치 때와 같은 원본/DLL 경로로 준비 명령을 다시 실행합니다.
4. `Start_Arcane.cmd`로 시작하고 `Bank: ON`을 확인합니다.

```powershell
.\.venv\Scripts\python.exe tools\prepare_runtime.py --source "C:\Games\ArcaneOriginal" --wrapper "C:\Downloads\cnc-ddraw\ddraw.dll"
.\Start_Arcane.cmd
```

Git 갱신만으로 실행 중인 서버나 기존 `runtime/ArcaneLocal.exe`가 자동 교체되지는 않습니다. 이 개발 작업 공간에 별도로 준비한 로컬 업데이트 묶음은 다음 기본 실행 때 적용됩니다. 새 캐릭터를 만들 필요는 없습니다. 기존 설정을 보존하며 저장 이관 전에 검증된 백업을 만듭니다.

## 접속과 종료

1. `Start_Arcane.cmd`를 실행합니다. `.venv`가 있으면 그 Python을 사용합니다.
2. Rust 빌드·백업이 끝난 뒤 실행 창의 `local-world-v23-rust`, `Kelly / Jamie native purchase: ON`, `Olga native sale: ON`, `James native loot sale: ON`을 확인합니다.
3. `local` / `local`로 로그인해 캐릭터를 만들거나 선택합니다.
4. 게임을 먼저 종료하고 Rust 서버 종료가 끝나면 실행 창을 닫습니다. 실행기는 종료 요청을 보내 모든 연결과 저장 잠금을 정리합니다. 서버가 먼저 중단되면 해당 실행기가 시작한 게임도 종료하고 오류를 남깁니다.

서버는 `127.0.0.1:6100` 전용입니다. 외부 공개 서버나 여러 사용자 계정 서비스로 설정하지 않았습니다.

## 화면과 저장

`화면설정.cmd`에서 800×600, 1024×768, 1280×960, 1440×1080, 1600×1200 및 창 모드를 설정합니다. 내부 화면은 800×600이며 시야 확장이 아닌 4:3 확대입니다.

| 경로 | 용도 |
| --- | --- |
| `display-settings.json` | 개인 화면 설정 |
| `saves/arcane.sqlite3` | 캐릭터 저장. 기본 실행은 검증 백업 후 음식·감염·주문 효과·은행 물품을 포함한 schema31 사용 |
| `saves/backups/` | 실행·이관 전 저장 백업 |
| `logs/launcher.log` | 빌드 이후 실행·게임 종료·창 진단 |
| `logs/server-rust.log` | Rust 서버 시작 실패·세션 오류 |
| `logs/client-patches.json` | 마지막 준비 도구의 패치 기록 |

이 경로들은 Git 공개 대상에서 제외됩니다. 구버전 저장은 백업 검증 후 해당 실행본의 스키마로 이관합니다. schema8 이상은 이전 Python v21 비교 서버의 지원 범위 밖입니다. 과거 저장 백업을 덮어쓰면 그 이후 진행이 반영되지 않습니다.

## 문제가 생겼다면

- **Python을 찾지 못함:** Python 3.12를 설치하고 위 가상환경 명령을 다시 실행합니다.
- **Cargo를 찾지 못하거나 Rust 빌드 실패:** Rust stable/MSVC 도구 체인과 C++ 빌드 도구를 설치하고 새 터미널에서 `cargo --version`을 확인합니다. 기존 실행 파일이 남아 있어도 실패한 빌드를 건너뛰지 않습니다.
- **원본 해시가 다름:** 지원 배포판을 확인합니다. 검사를 제거하거나 임의 실행 파일에 패치를 적용하지 마세요.
- **WinError 193(올바른 Win32 응용 프로그램이 아님):** 2026-12-05 이전 판매 패치의 실행 파일 메모리 크기 표기 오류를 수정했습니다. 이 작업 공간의 runtime은 수정본으로 교체되어 `Start_Arcane.cmd`로 다시 실행할 수 있습니다. 다른 설치에서는 게임을 종료하고 수정된 준비 도구로 runtime을 다시 만드세요. 새 실행기는 Windows 형식 검사를 저장 이관보다 먼저 수행합니다. 형식 검사 통과와 실제 로그인·화면 표시 성공은 별개입니다.
- **포트 또는 저장이 사용 중:** 이전 게임과 실행 창을 정상 종료한 뒤 다시 시작합니다.
- **작은 제목 표시줄만 보임:** 실행기의 초기 창 크기 복구가 적용되어 있습니다. 화면 설정 후 재실행하고 증상을 기록합니다.
- **새 코드가 반영되지 않음:** 실행 중인 서버는 자동 갱신되지 않습니다. 게임과 실행 창을 종료하고 재실행합니다.
- **이동 불가:** `where`로 위치를 기록하고 `tp back` 또는 `home`을 사용합니다. 특정 지형·경계 재현 순서를 함께 남기세요.

추가 안내: [플레이](playing.md) · [현재 범위](status.md).

제임스 전리품 판매를 되돌리려면 게임을 종료한 상태에서 `python tools/prepare_runtime.py --loot-shop-off`로 준비하고 `python -m arcane.launch_local --loot-shop-off`로 실행합니다. 이전 화살 지원 이미지로 복귀하며 저장 스키마와 전리품은 유지됩니다.

셀리안 주변 사냥만 되돌리려면 게임을 종료하고 `python tools/prepare_runtime.py --regional-off`로 준비한 뒤 `python -m arcane.launch_local --regional-off`로 실행합니다. 이전 제임스 판매 이미지로 돌아가며 새 지역 생물과 가죽 판매는 꺼집니다. 이미 저장한 가죽·시체·성장과 schema13은 보존하고 저장을 하위 버전으로 되돌리지 않습니다. 기본 준비/실행으로 다시 활성화할 수 있습니다.

궁수 화살과 OLD 캠페인 지원을 되돌리려면 게임을 종료한 상태에서 `python tools/prepare_runtime.py --arrows-off`로 준비하고 `python -m arcane.launch_local --arrows-off`로 실행합니다. 파이어볼·몬스터 추격은 유지합니다. 이 옵션은 저장을 과거 스키마로 되돌리지 않습니다. 이관된 저장은 이전 Python 비교 서버에서 실행하지 마세요. 네 도시 탐험과 최신 장비 기능은 기본 새 이미지에서 사용하세요.

투사체 취소 효과까지 되돌리려면 게임을 종료한 상태에서 `python tools/prepare_runtime.py --projectiles-off`로 준비하고 `python -m arcane.launch_local --projectiles-off`로 실행합니다. 이동 중 위치 보고·몬스터 추격·HP/MP 구매는 유지합니다. 서버가 취소한 불덩이의 시각효과가 잠시 남을 수 있습니다.

이동 중 위치 보고와 새 몬스터 추격 전투를 되돌리려면 게임을 종료한 상태에서 `python tools/prepare_runtime.py --positions-off`로 준비하고 `python -m arcane.launch_local --positions-off`로 실행합니다. 기존 최종 도착 보고·정적 전투와 HP/MP 구매·판매는 유지합니다.

MP 물약 판매를 끄려면 게임을 종료한 상태에서 `python tools/prepare_runtime.py --mp-shop-off`로 실행 복사본을 준비하고 `python -m arcane.launch_local --mp-shop-off`로 실행합니다. HP 구매·올가 판매·파이어볼은 유지합니다. 새 MP 물약이 저장되어 있어도 Rust 서버가 계속 읽고 사용할 수 있습니다.

판매 기능까지 되돌리려면 준비·실행 양쪽에 `--sell-off`를 사용합니다. 다른 원본/DLL 경로를 사용했다면 준비 명령에 같은 `--source`/`--wrapper`를 지정하세요. 준비 옵션과 실행 옵션이 다르면 해시 검사에서 시작을 거절합니다. 실제 저장을 과거 백업으로 덮어쓸 필요는 없습니다.
