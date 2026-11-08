# H-A-13 — 최소 native NPC 안내 메뉴의 1단계 설계

상태: **1단계 구현 가능, H-A-13 전체는 OPEN.** 2026-11-07T23:22:52Z. Reviewer: `subagent:astra_design@2026-11-07T20:11:38.422Z`.

이번 단계는 **NPC 클릭 → 원본 메뉴의 안내 선택 → 읽기 전용 안내와 닫기**다. 원본 메뉴에서 기존 임무·거래 service를 실행하는 전체 목표를 완료로 닫지 않는다. 실제 선택 mutation callback, native shop과 금화/HUD는 아래 후속 gate다. 생산·회귀 구현은 MainSol이 맡고, 원본과 실제 save/GUI는 보존한다.

## 1. 결정과 근거

서버의 pending 취소만으로 이미 송신된 `2b`를 회수할 수 없다. 따라서 **작은 runtime 수신 guard + 엄격한 연결별 상태 + 지연 실행에 제한된 읽기 전용 본문**을 함께 채택한다. 일반 키에 세대 토큰을 붙이거나 임의 opcode를 만들어 해결하지 않는다.

검토한 연구 스냅샷은 다음과 같다.

| 자료 | SHA-256 |
| --- | --- |
| `docs/sol-npc-protocol-research.md` | `b24f83ab1aea0437bf67266d4916ed09f3bbba45d59babf53258d68246734fe0` |
| `inspection/sol-npc-protocol-research/dialog_fixture.py` v1.2.0 | `df4318fd33f26c8e783a31f3c09a9046e1690e8cbc6dc5c81c315536fcdf2978` |
| 보존 Main.exe | `ec18c52895e2726bd4619ed3ced517f9d8813d6615d6007fe2b51100902c3f6a` |

Astra는 v1.2.0의 CP949 + dispatcher + input + lifecycle + co-batch를 재실행했다. 실제 row 생성·안/밖 hit·선택·suppression61·Exit383·sweep·재열기가 통과했으며, **닫힌 뒤 late AddKey가 counter0/row1을 만드는 반례**도 재현됐다. GDI metric·Win32·outbound socket은 격리 경계다.

| 원본 사실 | 설계에 주는 제약 |
| --- | --- |
| `226 = DWORD opcode, BYTE0, CString key` | NPC·세대·거래 의도가 없다. 본문 cache miss이며 mutation callback이 아니다. |
| `383 = DWORD opcode` | 연결의 현재 대화만 닫는다. 자체로 세대 ACK나 row 회수 증명이 아니다. |
| `2a`는 table을 지우고 고정 `#init` fetch 뒤 player counter 증가 | 빈2a를 취소로 보내지 않는다. 중복2a로 counter를 더 올리지 않는다. |
| row 표시 문자열과 요청 key가 같다 | 세대 토큰을 key에 붙이면 사용자에게 보인다. `#init`은 고정 비교다. |
| `448bb7`은 조회 결과 null 검사 없이 body pointer 저장 | 미등록 키를 원본 handler로 넘기지 않는다. |
| `485090`은 row 제거 표시, `48ac70`은 실제 sweep | 서버383 수신만으로 sweep 완료를 주장하지 않는다. 새2a 전에 원본 sweep을 보장한다. |
| `2a+#init2b`를 같은 world batch로 처리 가능 | 초기 body를 함께 공급하고, 뒤따르는 중복 `#init226`은61만 응답한다. |

## 2. 사용자 흐름과 고정 메뉴

등록된 자신의 NPC에 대한 빈 손·평화 mode action2만 native 메뉴를 연다. 기존 검사인 ready/no pending/no held, 인자1개/type5, NPC wire ID·owner·map, committed 거리≤192를 유지한다. `!talk`는 기존 메시지 안내 경로를 유지한다. 명령으로 메뉴를 억지로 열기 위해 client의 현재 대상 필드를 서버 응답에서 덮어쓰지 않는다.

| NPC | visible key 1 | visible key 2 | 선택 후 안내 |
| --- | --- | --- | --- |
| 수련 조교 | `모험 안내` | `닫기` | 전투·포션·기존 임무 명령과 현재 확인 가능한 진행 상태 |
| 켈리 | `포션 거래 안내` | `닫기` | 기존 `!talk 켈리`, `!shop 켈리`와 견적 확인 방식 |
| 올가 | `재료 판매 안내` | `닫기` | 기존 `!talk 올가`, `!sell 닭고기`와 전체 묶음 판매 방식 |

각 table은 **정확히 네 key**: `#init, #close, 해당 안내 key, 닫기`다. `#close`는 서버 종료용으로 등록만 하고 AddKey하지 않는다. 문자열·순서·본문은 고정 템플릿이다. 사용자 이름·채팅·외부 입력을 script source로 삽입하지 않는다.

- `#init` 본문: `void main(){AddKey("모험 안내");AddKey("닫기");}` 같은 두 AddKey뿐이다. NPC별 고정 안내 key로 교체한다.
- 두 visible key의 응답 본문: **`void main(){Exit();}`만** 사용한다.
- 안내 문구는 기존 검증된 `3c` 메시지로 보낸다. 금화·quest·item은 읽기만 한다. 선택 후 닫히며 다시 클릭하면 새 table로 연다.
- `#close` 본문도 Exit 단독이다. `Say/Talk/DoBuy/DoSell`, 임무 변경, 금화 증감, 아이템 지급은 이 단계 script에 없다.

초기 batch 순서는 **NPC2a → NPC#init2b → 61**이다. 선택 응답은 **선택key2b(Exit) → 필요한3c 안내 → 61**이다. 각 순서를 한 번의 완성된 world batch로 작성한다. `2a`가 발생시키는 init fetch는 co-batch에서도 없어지지 않는다.

## 3. 연결별 서버 상태

기존 경제 `interaction`과 구분되는 작은 native 상태를 둔다. 값은 `CLOSED / OPEN / CLOSING`, owner, npc key/wire ID, map, 내부 epoch, 고정 allowlist, init-supplied, 이미 응답한 key, expiry다. epoch는 서버 내부 작업 검증용이지 wire에 없는 세대를 알아냈다는 뜻이 아니다. DB schema나 영구 대화 상태를 추가하지 않는다.

| 입력/상황 | 처리 |
| --- | --- |
| CLOSED에서 유효 action2 | 검증 후 OPEN과 init-supplied를 설정하고 초기 batch 송신. send 실패는 연결 종료. |
| OPEN에서 같은/다른 NPC action2 | 중복2a를 보내지 않는다. 기존 메뉴를 닫고 다시 선택하도록 안내한다. |
| OPEN의 `#init226` | 이미 co-batch로 공급했으므로 61만 보낸다. init을 재실행하지 않는다. |
| OPEN의 첫 visible-key226 | owner/map/거리/만료와 allowlist를 재검사하고 CLOSING으로 전이한 뒤 Exit/안내/61 batch를 보낸다. |
| CLOSING/CLOSED의226, 중복·미등록 key | 2b를 만들지 않는다. 61로 suppression을 해제하고 필요시 짧은 안내만 보낸다. |
| `#close226` | visible 선택으로 인정하지 않는다. 서버 종료 본문은 서버가 직접 공급한다. |
| 정상 크기4의383 | 현재 native 상태와 관련 quote/context를 닫는다. CLOSED의 반복383은 no-op. |
| 만료/거리 이탈/타겟 소실 | 열린 경우 등록된 #close의 Exit/61을 먼저 보내고 CLOSING. 새 native open은383 또는 연결 재시작 이후만 허용. |
| CLOSING ACK가 오지 않음 | 짧은 명시적 deadline(예:5초) 뒤 연결 종료로 상태를 초기화한다. 타이머 경과를 ACK로 간주하지 않는다. |

226은 opcode·BYTE0·엄격한 CP949 CString과 **정확한 끝**을 검증한다. embedded NUL·추가 trailing bytes·빈/과도한 key·비허용 flag는 거절한다. 고정 key는 최대64 CP949 bytes, 목록4개, body는 NUL 포함1024bytes 이내로 제한한다. 383에 trailing payload가 있으면 닫기 요청으로 인정하지 않는다.

socket에 쓰는 batch는 같은 연결의 순서대로 직렬화한다. 비동기 body worker/지연 response queue는 이번 단계에 만들지 않는다. 쓰기 직전 내부 epoch와 상태를 다시 확인한다. 서버가 읽은383 전에 쓴2b의 도착은 **client guard**가 막으며, 아직 쓰지 않은 응답은 취소한다.

이 제한 아래에서 이전 세대에 이미 쓴2b는 같은 TCP 송신 방향의 새2a보다 앞선다. 새2a와 init2b를 한 batch로 보내고, 이미 채워진 entry의 중복 body를 거절하므로 `#init` 세대 토큰 없이 최소 흐름을 다룰 수 있다. 임의로 병렬화한 지연 worker나 재진입하는 Talk message pump까지 같은 논리로 안전하다고 확대하지 않는다.

## 4. 기존 명령·여행과 공존

native 메뉴에서 경제 mutation을 바로 실행하지 않는다. OPEN/CLOSING에서 명령 기반 quest/buy/sell/reward 등 mutation이 오면 native close를 먼저 완료하고 기존 명령 재시도를 안내한다. 이미 발행된 경제 quote를 새 native open이나 close 뒤 계속 유효하게 두지 않는다. 읽기 명령과 일반 저장은 경제 상태를 바꾸지 않는다.

`!home`, 여행, 패배 복구는 기존 복구 기능을 유지한다. **#close Exit/61을 map-load·population 또는 같은-map position 앞에 보내는 순서**를 구현하고 실제 reader/TCP에서 검증한다. native 상태를 폐기한 뒤 도착한383은 no-op이어야 한다. 새 native open은 기존 여행 READY 전에는 불가하다. close를 무시하고 UI를 둔 채 map만 바꾸거나, home을 무기한 ACK 대기로 막지 않는다.

여행/귀환 전에 원본 Exit가383을 보내고 그 뒤 READY가 송신되는 client 순서를 fixture에서 검증한다. 그 순서가 성립하지 않으면 close handshake를 먼저 끝내고 여행을 한 번 수행하는 명시적 pending intent로 바꾼다. 의도를 중복 실행하거나 실패 후 경제/지도 revision을 임의로 늘리지 않는다. 이는 구현 수용 시험이며 아직 생산 연결을 실행했다는 뜻은 아니다.

## 5. 최소 runtime guard

원본 파일을 수정하지 않고, 다음 runtime client version에 기존 v7 입력 보정과 별개의 검증된 patch로 넣는다. 핵심 조건은 아래와 같으며, 구현이 더 단순한 동일 의미의 바이트 구조를 선택할 수 있다.

### 2a open wrapper

원본 dispatcher의 call `0x437737 → 0x448aa0` 앞에서 다음을 확인한다.

1. local player 존재, player `+0x3fa8 == 0`.
2. target NPC 존재, target `+0x48 == player+0x3cb0`.
3. 원본 UI sweep `0x48ac70(0x583138)`을 실행한 뒤 원본2a handler로 진입한다.
4. 실패하면 원본2a를 실행하지 않는다. dispatcher가 CString list를 정상 정리한다.

원본 action2 helper `0x47a8b0`을 `0x47a920`까지 별도 실행했다. local ID·class6·NPC HPffff 조건에서 실제 `0x47bc70`이 player `+0x3cb0`을 NPC ID로 설정했다. 이 필드는 fixture에서만 임의로 필요한 가정을 만든 것이 아니다. 다만 클릭 앞단부터 실제 network까지의 통합 검증은 별도로 필요하다.

### 2b body wrapper와 소유권

원본 dispatcher의 call `0x437790 → 0x448b80` 앞에서 local player, target NPC, counter **정확히1**, 현재 target ID, 등록 key를 검사한다. `0x413080` 조회가 null이면 거절한다. entry `+4`에 이미 body가 있으면 **덮어쓰거나 재실행하지 않고 거절**한다. 허용한 새 body만 원본 handler에 전달한다.

단순 early return으로 끝내면 안 된다.

- reader `0x4524d2`는 body를 `operator new(0x4ece6a)`로 할당한다.
- event destructor `0x452370`은 CString을 정리하지만 body를 해제하지 않는다.
- 채택된 body는 script entry의 `+4`가 소유하며, table clear `0x412d68`이 `operator delete(0x4ece93)`로 해제한다.
- **거절한 body는 wrapper가 한 번 해제하고 event+0xc를0으로 만든다.** 채택 body를 wrapper에서 해제하면 안 된다.
- 원본 `0x437781: 85 f6 74 10`은 target 미등록 시 handler를 건너뛴다. 이 경로도 body를 버려 누수하므로, 새 wrapper가 **null target도 받아 거절·해제하도록** 그 분기를 경유시킨다. reader와 event destructor는 정상 진행해야 한다.

2a 자체는 body allocation을 소유하지 않으므로 동일 cleanup을 복사하지 않는다. guard는 기존 register/calling convention/stack 정리와 뒤쪽 event 소비를 보존한다. `player+3fa8`나 target ID를 억지로 고쳐 허용하지 않는다.

### 빌드와 rollback

patch builder는 원본 Main.exe fingerprint, 수용 v7의 기존 보정 범위, 세 call/branch 부위 expected bytes, 사용할 code padding이0인지 모두 확인하고 불일치 시 중단한다. in-memory proof의 wrapper는66B와137B다. 예제 cave는 `0x50dc00/0x50dd00`; 현재 v7 input code는 `0x50d900..0x50dab7`이며 겹치지 않았다. **실제 PE offset/실행 section/padding과 다른 patch의 점유는 생산 builder가 다시 검증**한다.

launcher는 새 guard fingerprint 확인 후에만 native 메뉴 server option을 켠다. 별도 server 직접 실행의 기본은 기존 command 안내이며, guard 없는 v7로 native 메뉴를 열도록 조용히 fallback하지 않는다. rollback은 마지막 수용 client v7과 native 메뉴 option OFF를 함께 복구하는 명시적 경로다. 새 EXE hash, patch manifest, 복구 ZIP, 기존 입력·이동·identity 회귀를 남긴다.

## 6. 독립 실행 결과와 구현 수용 시험

Astra는 원본 dispatcher call을 실제 x86 wrapper로 연결하고, 원본 handler/interpreter/row 생성/sweep을 실행했다. 파일 patch나 Python guard 대역을 생산 적용한 것은 아니다. 부록의 코드가 임시 Unicorn 메모리만 변경한다.

**통과:** CP949 두 row, duplicate init 불변, unknown key 안전 거절, 다른 NPC 및 registry에 없는 NPC 거절, duplicate2a counter/row 불변, 선택 Exit와383, 닫힌 뒤 init/selection/unknown late body 불변, 명시적 외부 sweep 없이 새open wrapper가 이전 두 row를 회수, #close 종료, counter2 거절. **수신 body13개 = wrapper 거절9개 + 원본 table 채택4개**, 각 allocation이 delete 호출 경계를 정확히 한 번 통과했다. 실제 Windows allocator는 격리 대역이며 이 결과는 ownership/call 경계 증거다.

MainSol의 수용 시험은 다음을 포함한다.

1. 실제 새 runtime bytes를 로드한 native fixture로 정상 원본 dispatcher/input selection까지 연결한다. 세 NPC·두 visible key, CP949 exact wire, 안/밖 hit, event61, closing·reopen·target 변경을 확인한다.
2. duplicate2a, duplicate#init, cached/repeated selection, closed late2b, wrong/unknown NPC, 없는 key, counter0/2, player 없음의 guard와 archive 완전 소비·정확한 delete를 검증한다. 채택 body는 table clear/reopen에서 해제한다.
3. 임시 실제 TCP 서버에서 action2→초기 batch→자동init226→61→visible226→Exit/3c/61→383→reopen을 실행한다. 닫힘/거리/만료/동시 요청·close 뒤 stale request, first/partial/post-send 실패와 재접속을 검증한다.
4. 실제 임시 DB의 items/gold/quest/receipt/HP/XP/kills를 보존한다. native body 요청으로 mutation이나 새 receipt가 생기면 실패다.
5. home/travel/defeat, pending READY, equipment held, 기존 command 경제 흐름을 회귀한다. code patch mismatch는 실행 전 실패하고 native OFF +v7 rollback은 기존 동작으로 돌아간다.
6. 원본 GUI 실행 없이 할 수 있는 범위를 표시하고, 실제 글꼴·클릭·도착·메뉴 위치·닫기 이후 조작은 사용자 확인으로 남긴다.

## 7. H-A-13의 남은 gate

**이번 문서는 1단계 설계 수용이지 native NPC 전체 완료가 아니다.**

- **실제 선택 mutation callback:** cached script 실행은226을 다시 보내지 않으므로226에 quest 수락/반납/reward/매매를 붙이지 않는다. 원본의 검증 가능한 별도 요청을 찾거나, 원본보존·바이트검증된 최소 runtime 선택 bridge를 설계한다. owner/NPC/현재 메뉴와 의도 ID·one-use token을 포함하고 기존 CharacterStore service·revision·receipt 원자성을 재사용한다. 이 wire가 연구·구현되기 전에는 menu mutation을 열지 않는다.
- **native shop:** `32c→46` 목록, `DoBuy/DoSell` 화면·stock lookup, `221/222` 요청, 실제 성공/실패 응답과 잔액·cursor·item 상태를 연속 검증한다. event46 stock refresh가 선택 중 old pointer를 남기는 문제를 정리해야 한다. 고유 stock ID·one-use offer·whole-stack sale 정책은 기존 설계를 유지한다.
- **금화/HUD:** server scalar wallet을 원본 금화 item·미확인 player 필드에 복제하지 않는다. 원본 표시·갱신 경로가 확인된 다음 기존 authoritative gold를 한 번만 연결한다.
- **대사와 지도 배치:** Say/Talk message pump와 실제 NPC field-tail 배치는 별도 근거로 확장한다. placeholder를 원본 배치로 바꾸려면 field-tail record·정의·좌표를 대조한다. 읽기 전용 메뉴 도입이 이 후속 작업을 완료시키지 않는다.

## 부록: 독립 메모리 재현

아래 Python을 프로젝트 루트에서 메모리로 실행한다. fixture SHA가 위 값인지 먼저 확인한다. 원본 EXE/생산 소스/실제 DB를 쓰지 않는다. 연구 fixture의 GDI·Win32 의미 구현을 재사용하며, wrapper는 실제 x86 바이트로 실행한다.

```python
import sys,struct,hashlib
from pathlib import Path
src=Path('inspection/sol-npc-protocol-research/dialog_fixture.py').read_text(encoding='utf-8')
sys.argv=['probe','--native-row','--cp949-key','--dispatcher','--input','--script-exit']
exec(src[:src.index('key_bytes=')])
from unicorn.x86_const import UC_X86_REG_EBP
class A:
 def __init__(self,base):self.base=base;self.b=bytearray();self.labels={};self.fx=[]
 def emit(self,h):self.b.extend(bytes.fromhex(h))
 def label(self,s):self.labels[s]=self.base+len(self.b)
 def branch(self,h,target):self.emit(h);self.fx.append((len(self.b),target));self.b.extend(bytes(4))
 def done(self):
  for off,d in self.fx:struct.pack_into('<i',self.b,off,(self.labels[d] if isinstance(d,str) else d)-(self.base+off+4))
  return bytes(self.b)
def callpatch(site,dest):
 assert c.uc.mem_read(site,1)==b'\xe8'
 c.uc.mem_write(site,b'\xe8'+struct.pack('<i',dest-site-5))
a=A(0x50dc00)
# Two wrapper arguments remain event,NPC; retain ECX on accepted tail-call.
a.emit('51 a1 c0 cc 58 00 85 c0');a.branch('0f 84','reject')
a.emit('83 b8 a8 3f 00 00 00');a.branch('0f 85','reject')
a.emit('8b 54 24 0c 8b 52 48 39 90 b0 3c 00 00');a.branch('0f 85','reject')
a.emit('b9 38 31 58 00');a.branch('e8',0x48ac70)
a.emit('59');a.branch('e9',0x448aa0)
a.label('reject');a.emit('59 c2 08 00')
open_code=a.done();assert not any(c.uc.mem_read(a.base,len(open_code)))
c.uc.mem_write(a.base,open_code);callpatch(0x437737,a.base)
a=A(0x50dd00)
a.emit('53 56 57 51 8b 74 24 14 8b 7c 24 18 8b 1d c0 cc 58 00 85 db')
a.branch('0f 84','reject')
a.emit('85 ff');a.branch('0f 84','reject')
a.emit('83 bb a8 3f 00 00 01');a.branch('0f 85','reject')
a.emit('8b 47 48 39 83 b0 3c 00 00');a.branch('0f 85','reject')
a.emit('8d 8f 7c 3f 00 00 ff 76 08');a.branch('e8',0x413080)
a.emit('85 c0');a.branch('0f 84','reject')
a.emit('83 78 04 00');a.branch('0f 85','reject')
a.emit('59 5f 5e 5b');a.branch('e9',0x448b80)
a.label('reject');a.emit('8b 46 0c 85 c0');a.branch('0f 84','done')
a.emit('50');a.label('release');a.branch('e8',0x4ece93);a.emit('83 c4 04 c7 46 0c 00 00 00 00')
a.label('done');a.emit('59 5f 5e 5b c2 08 00')
body_code=a.done();assert not any(c.uc.mem_read(a.base,len(body_code)))
c.uc.mem_write(a.base,body_code);callpatch(0x437790,a.base)
assert bytes(c.uc.mem_read(0x437781,4))==bytes.fromhex('85 f6 74 10')
c.uc.mem_write(0x437781,b'\x90'*4) # Route unknown-target event to rejecting wrapper for body ownership.
released=[];allocated=[];table_frees=[]
c.uc.hook_add(UC_HOOK_CODE,lambda u,ad,s,d:table_frees.append(c.get(u.reg_read(UC_X86_REG_ESP))),begin=0x412d68,end=0x412d68)
c.uc.hook_add(UC_HOOK_CODE,lambda u,ad,s,d:released.append(c.get(u.reg_read(UC_X86_REG_ESP))),begin=a.labels['release'],end=a.labels['release'])
c.uc.hook_add(UC_HOOK_CODE,lambda u,ad,s,d:allocated.append(c.get(u.reg_read(UC_X86_REG_EBP)+12)),begin=0x4524df,end=0x4524df)
c.put(PLAYER+0x3cb0,50000001);c.put(0x533510,100000000)
KEY='모험 안내';key_bytes=KEY.encode('cp949')
keys=['#init','#close',KEY,'닫기']
def csx(s):
 r=s.encode('cp949');return bytes([len(r)])+r
list_payload=struct.pack('<H',len(keys))+b''.join(csx(x) for x in keys)
def body(key,source):
 b=source.encode('cp949')+b'\0'
 return csx(key)+struct.pack('<I',len(b))+bytes([3])+b
init='void main(){AddKey("모험 안내");AddKey("닫기");}'
def open_menu():dispatch_many([(0x2a,list_payload),(0x2b,body('#init',init)),(0x61,b'')])
def deliver(key,source):dispatch_payload(0x2b,body(key,source))
def snapshot():return(c.get(PLAYER+0x3fa8),c.get(UI+0x1c0),tuple(c.get(UI+0x30+i*4) for i in range(c.get(UI+0x1c0))))
exit_sends=[]
c.uc.hook_add(UC_HOOK_CODE,lambda u,ad,s,d:(exit_sends.append(1),c.ret(0)),begin=0x445db0,end=0x445db0)
open_menu()
assert snapshot()[:2]==(1,2) and seen==['#init'] and c.get(0x58173c)==0
p=c.get(NPC+0x3f84);init_entry=c.get(p);adopted=c.get(init_entry+4)
before=snapshot();deliver('#init',init)
assert snapshot()==before and c.get(init_entry+4)==adopted and released[-1]==allocated[-1] and adopted not in released
print('PASS original 2a/2b/61 two CP949 rows, duplicate init ignored and released once')
before=snapshot();deliver('미등록 과거 키','void main(){AddKey("모험 안내");}')
assert snapshot()==before and released[-1]==allocated[-1]
print('PASS unknown key safe before original null write, event consumed, body released')
# Other-target payload using another registered NPC with its own original copied layout.
OTHER=NPC+0x10000;c.uc.mem_write(OTHER,bytes(c.uc.mem_read(NPC,0x4a20)));c.put(OTHER+0x48,50000002)
c.call(0x4c2b00,0x58dd1c,[OTHER])
wire=batch(100000000,[event(50000002,0x2b,body('#init',init))])[9:]
c.uc.mem_write(BUF,wire);c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(wire));c.call(0x437350,0x58cc88,[ARC,0x1203])
assert c.get(ARC+0x24)==BUF+len(wire) and snapshot()==before and released[-1]==allocated[-1]
print('PASS wrong NPC body ignored/released without affecting current rows')
wire=batch(100000000,[event(59999999,0x2b,body('#init',init))])[9:]
c.uc.mem_write(BUF,wire);c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(wire));c.call(0x437350,0x58cc88,[ARC,0x1203])
assert c.get(ARC+0x24)==BUF+len(wire) and snapshot()==before and released[-1]==allocated[-1]
print('PASS unregistered NPC body routes to reject/free rather than leaking in original dispatcher skip')
before=snapshot();open_menu();assert snapshot()==before and released[-1]==allocated[-1]
print('PASS duplicate open cannot increment counter or duplicate rows')
# Selection is original cache miss; subsequent body is Exit only.
assert c.call(0x413220,NPC+0x3f7c,[2,0,0,100000000,50000001])==0 and seen[-1]==KEY
deliver(KEY,'void main(){Exit();}')
assert c.get(PLAYER+0x3fa8)==0 and len(exit_sends)==1
assert all(c.uc.mem_read(c.get(UI+0x30+i*4)+0x41,1)==b'\1' for i in range(c.get(UI+0x1c0)))
before=snapshot()
for key in ('#init',KEY,'미등록 과거 키'):
 deliver(key,init);assert snapshot()==before and released[-1]==allocated[-1]
print('PASS closed late init/selection/unknown body cannot resurrect rows')
# Do not explicitly call sweep: proposed open wrapper executes original sweep.
open_menu();assert snapshot()[:2]==(1,2) and c.get(0x58173c)==0
print('PASS reopen performs original row sweep before 2a; old two removed rows replaced by two')
deliver('#close','void main(){Exit();}')
assert c.get(PLAYER+0x3fa8)==0 and len(exit_sends)==2
# Force state counter=2 to show it rejects rather than rendering more.
c.put(PLAYER+0x3fa8,2);before=snapshot();deliver('#init',init);assert snapshot()==before and released[-1]==allocated[-1]
assert len(released)==len(set(released))
print('PASS close-control key and invalid counter guard; rejected bodies',len(released),'all unique')
c.call(0x412d50,NPC+0x3f7c)
all_frees=released+[p for p in table_frees if p]
assert len(allocated)==len(set(allocated)) and set(allocated)==set(all_frees) and len(all_frees)==len(set(all_frees))
print('PASS all',len(allocated),'received body allocations have exactly one native delete boundary; accepted bodies only freed by script table')
print('SHA source',hashlib.sha256(src.encode()).hexdigest(),'wrapper sizes',len(open_code),len(body_code))
```

