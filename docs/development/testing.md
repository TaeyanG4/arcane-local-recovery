# 검증 안내

기준: 2026-12-06 공개 스냅샷. 자동 검사, 원본 x86 격리 실행, 실제 게임 화면 확인을 구분합니다.

## 원본 자산 없이 검사

Windows와 Python3.12, Rust stable/MSVC 및 C++ 빌드 도구를 준비합니다.

```powershell
python -m pip install -r requirements-dev.txt
python tools/run_tests.py --suite core
python tools/run_tests.py --suite rust
cargo fmt --manifest-path arcane/rust/Cargo.toml --check
cargo clippy --locked --manifest-path arcane/rust/Cargo.toml --all-targets -- -D warnings
python tools/check_publication.py
```

core는 저장·화면 설정·모의 창/실행기·공개 경계를 검사합니다. rust는 Cargo.lock에 따른 Rust 검사와 Python 비교를 실행합니다. 일부 검사는 원본 자산이 없으면 건너뛰지만, 아직 누락 자산을 오류로 처리하는 검사도 있어 자산 없는 환경에서 전체 rust suite의 성공을 보장하지 않습니다. 공개 시 추가 검사는 중단했으며 이 경계는 후속 작업으로 남깁니다.

## 원본 자산이 있는 검사

[설치 안내](../user/installation.md)에 따라 지원 원본과 runtime을 준비한 뒤 실행합니다.

```powershell
python tools/run_tests.py --suite full
python tools/run_tests.py --module test_axes
python tools/run_tests.py --module test_map_overlay
```

임시 SQLite에서 백업·이관·소유권·중복 지급·SQL 실패 롤백을, loopback TCP에서 실제 서버의 요청·응답·재접속을 검사합니다. Unicorn은 원본 writer/reader·dispatcher·아이템·모션 코드를 실행합니다. 지도는 화면 창을 만들지 않는 GDI 검사도 사용합니다. 실제 캐릭터 저장은 검사 대상으로 쓰지 않습니다.

## 공개 기준 소스의 최근 검증

| 변경 | 확인한 근거 |
| --- | --- |
| 도끼6종 | 남녀 각각 원본 장착·공격 입력·sprite 모션, 성장132경계; 관련 고유 회귀54개, Rust25개, release TCP2개 통과 |
| 던전 지도 표시 | 원본48포탈·좌표 대조, 지도 열기/크기/전환/닫기와 창 없는 GDI, 관련 회귀21개 및 지도·실행 지문17개 통과 |
| 재접속 시체 | 사망 프레임 수정 전 실패 재현 후 관련35회귀와 release TCP 재접속/재시작 통과 |
| 초반 진행 | 별도 테스트 캐릭터의 실제 첫 임무·사냥·회수·납품·장착·물약·재접속 확인 |

검사 그룹은 서로 겹칩니다. 합산한 수치를 전체 회귀 수로 제시하지 않습니다. 도끼 배치의54개는 최초52개 통과 후 검사 코드의 SQLite 연결 정리와 PP 응답 재생 누락을 고쳐 나머지2개를 다시 통과한 최종 고유 결과입니다. 전체 suite를 그 시점에 재실행한 것은 아닙니다. [도끼 근거와 정책](axe-family.md)

과거 v21 전체394개, 이후 전리품·도시 탐험 배치 전체775개 통과 기록은 해당 시점의 증거입니다. 현재 코드 전체에 대한 최신 완주 결과로 해석하지 않습니다.

최신 지도·도끼·거래창 X의 실제 GUI, 정상 고숙련도 육성, 던전 입구부터 보스·출구까지의 정상 완주와 장기 균형은 남아 있습니다. 소리·조작감·지형 보행을 자동 검사만으로 완료 처리하지 않습니다.

공개 checkout 재검사 결과와 제외 범위는 [공개 스냅샷 기록](release-20261206.md)에 기록합니다. 원본 유래 고정 JSON과 native 증명 파일은 Git 줄바꿈 변환을 제한합니다.
