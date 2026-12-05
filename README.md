# Card Benefit (신한카드 Discount Plan+)

HA Companion의 **마지막 알림(last_notification) 센서**로 카드 승인 SMS를 읽어,
신한카드 Discount Plan+ 혜택 규칙에 따라 **영역별로 얼마나 더 쓸 수 있는지**를
보여주는 Home Assistant 커스텀 통합입니다.

## 동작

```
휴대폰 SMS → Companion last_notification 센서
  → 상태/속성 변경 감지 (async_track_state_change_event)
  → 카드 탐지 문구 + 카드 식별 + 중복 알림 필터
  → SMS 템플릿 파싱 (금액·일시·가맹점·종류)
  → 취소 매칭 → 실적/할인 제외 판정 → 규칙 엔진 재계산
  → 센서 갱신 + 이벤트 발행
```

**증분 누적이 아니라 재계산**입니다. 공식 혜택은 "영역별 이용 순서대로 적용",
"취소 시 한도·횟수 복원", "매월 1일 Plan Day 첫 거래 2배"처럼 순서에 의존하기
때문에 원장을 승인시각순으로 정렬해 기간별로 다시 계산합니다(월 수백 건이라
비용은 무시할 수 있습니다).

## 요구 사항

- Home Assistant **2025.1 이상** (Config Subentry 사용)
- HA Companion(Android) + 알림 접근 권한
- Companion 앱에서 **메시지 앱을 알림 allow-list에 추가**
  (예: `com.samsung.android.messaging`, `com.google.android.apps.messaging`)

## 설치

1. HACS → Integrations → 우측 상단 → Custom repositories
2. `https://github.com/wooooooooooook/ha-card-benefit`, Category **Integration**
3. 설치 후 Home Assistant 재시작

## 설정

### 1) 통합 추가

설정 → 기기 및 서비스 → 통합 추가 → **Card Benefit**

| 항목 | 설명 |
|---|---|
| 마지막 알림 센서 | `sensor.<기기>_last_notification` |
| 메시지 앱 패키지 | 이 패키지 알림만 처리 (쉼표 구분) |
| 영역별 상세 센서 | 영역별 남은 사용가능 금액 센서 추가 여부 |

### 2) 카드 추가 (카드마다 subentry)

통합 페이지 → **카드 추가**

> 허브 entry만 추가하면 센서는 생기지 않습니다. 카드마다 **카드 추가**로
> subentry를 만들어야 센서가 생성됩니다. **카드 추가** 버튼이 보이지 않으면
> HACS에서 0.1.1 이상으로 업데이트한 뒤 Home Assistant를 새로고침하세요.

| 항목 | 예 |
|---|---|
| 카드 이름 | 신한카드 Discount Plan+ |
| 슬러그 | `shinhan_0330` (entity_id 접두사, ASCII) |
| 카드사/상품명 | 신한카드 / Discount Plan+ |
| 카드 식별 | `0330`, `1*3*`, `the Green` |
| 탐지 문구 | `신한` (모두 포함해야 인식) |
| 제외 문구 | `http, https, 국제발신` (스미싱 차단) |
| SMS 템플릿 | 신한카드 (국내 승인/취소) |
| 샘플 SMS | 실제 문자를 붙여 파싱 검증 |
| 결제일 | 25 |
| 한도 리셋 | 달력월(1일~말일) 또는 결제일 주기 |
| 후불교통 | 모바일(전월) / 실물(전전월) / 없음 |
| Plan Day | 켜면 매월 1일 2배 |

### 3) 한도·영역·제외 규칙 (JSON)

카드 추가 마지막 단계에서 프리셋 JSON을 그대로 수정할 수 있습니다. 카드사가
혜택을 바꿔도 코드 수정 없이 UI에서 고칠 수 있습니다.

- `tiers`: 전월 이용금액 구간별 서비스 한도 + 월 최대 혜택 한도
- `services`: 서비스(Time/Daily/Monthly/Movie)와 그 안의 영역(카페/음식점/편의점/…)
- `exclusions`: **실적 제외**와 **할인 제외**를 분리한 규칙
- `category_overrides`: 가맹점 키워드 사전 덮어쓰기

신한 프리셋은 공식 표를 그대로 담고 있습니다.

| 전월이용 | Time | Daily | Monthly | 리워드 | 영화 | 합계 |
|---|---|---|---|---|---|---|
| 40–80만 | 5천 | 1.5만 | 5천 | – | 5천 | 3만 |
| 80–120만 | 1만 | 2.5만 | 1만 | – | 5천 | 5만 |
| 120–150만 | 1.5만 | 3.5만 | 1.5만 | 3천 | 5천 | 7만 |
| 150–180만 | 1.5만 | 3.5만 | 1.5만 | 3천 | 5천 | 7.3만 |
| 180만+ | 2만 | 5만 | 2만 | 5천 | 5천 | 10만 |

**실적 제외**(전월 이용금액): 현금서비스·카드론, 연회비·수수료·이자, 기프트/선불카드,
국세·지방세·환경개선부담금, 4대보험, 등록금·학원비, 아파트관리비·도시가스·전기·수도·TV수신료,
상품권/선불전자지급수단, 포인트·캐시 구매, 취소금액, 철도.

**할인 제외**: 위 전체에 무이자할부(부분 포함), 포인트 사용분, 타 프로모션 할인 거래.

> 공과금(관리비·가스·전기·수도·TV)은 **실적에서는 빠지지만 Monthly 공과금 할인은
> 적용**되므로, 이 통합은 `exclude_qualifying`과 `exclude_discount`를 별도로 가집니다.

## 거래 태그·카테고리 패널

설치 후 사이드바에 **카드 혜택** 패널이 생깁니다.

**거래** 탭에서는 카드를 고르고 거래 행을 선택해 채널·무이자/포인트/
프로모션 태그와 카테고리를 바꿀 수 있습니다. 카테고리를 바꾸면 그 거래에만
적용되어 `주식회사 카`처럼 자동 분류가 어려운 가맹점을 거래 단위로 바로잡을
수 있습니다. 이전 거래의 분류를 바꾸면 그 거래가 다른 영역·서비스로
재분류되어 사용 한도도 다시 계산되므로, 잘못 분류된 거래의 보정은 숫자
입력보다 이 방법을 먼저 쓰세요. 저장하면 규칙 엔진이 다시 계산합니다.
기존 `tag_transaction` 서비스는 태그를 추가만 하므로, 이전 거래의 태그를
바꾸려면 이 패널을 쓰세요.

**규칙** 탭에서는 고급 JSON을 직접 쓰지 않고 폼으로 편집합니다.
왼쪽 **설정 순서**에서 ① 카드 인식 → ② 전월 실적/한도 → ③ 서비스/영역 →
④ 제외 규칙 → ⑤ 카테고리 보정 순서로 이동하며, 서비스 안의 영역은
들여쓰기와 `서비스`/`영역` 배지로 구분됩니다.

- 카드 인식에 쓰는 템플릿, 사용자 정규식, 탐지/제외 문구
  (사용자 정규식에는 `(?P<amount>…)`와 `(?P<merchant>…)` 이름 그룹 필요)
- 전월 실적 구간별 최소 실적·월 최대 혜택·리워드와 서비스별 월 한도
- Time/Daily/Monthly/Movie 영역의 적립률, 고정 할인, 1회 상한, 최소 결제,
  일/월 횟수, 시간대, 카테고리·채널·요일, 제외 문구, 우선순위
- 전월 실적/혜택 할인에서 제외할 문구·거래 종류·태그·카테고리
- 가맹점 카테고리 보정

규칙 탭에서 저장하면 카드 subentry의 `tiers`·`services`·`exclusions`·
`category_overrides`가 갱신되고 규칙 엔진이 즉시 다시 계산합니다. 설정
흐름의 **고급** 단계는 같은 데이터를 JSON으로 직접 넣을 때만 쓰세요.

## 센서

카드마다 device가 생기고 다음 센서가 붙습니다.

- `이번 달 받은 혜택` — 받은 할인 합 (월 단위 `total` + `last_reset`)
- `이번 달 혜택 한도` / `이번 달 남은 혜택`
- `이번 달 혜택 소진율` — 한도 소진율 %
- `전월 실적` — 전월 실적(+`tier`, `qualified`, `assumed`, `reward`)
- `마지막 거래` — 마지막 가맹점(+금액/일시 속성)
- `파싱 실패 알림` — 파싱 실패 수(+`last_error`, 템플릿 튜닝용)
- `타임플랜 남은 한도 (최대 10% 적립)` — Time/Daily/Monthly/Movie
  남은 한도 (+`used`, `limit`, `spendable`, `areas` 속성으로 영역별 상세)
- `타임플랜 카페 10% 적립 남은 금액` — "이 영역에 얼마나 더 쓸 수 있나"
  (+`remaining_daily`, `remaining_monthly`, `per_txn_cap`, `used`, `discount`)
- `누락 알림 입력` (text) — Companion 알림이 누락됐을 때 문자를
  붙여넣으면 그 카드의 사용내역으로 파싱합니다. 파싱 실패 시
  엔티티에 오류가 표시되고 거래는 저장되지 않습니다.
- `타임/데일리/먼슬리 수동 보정 한도` (number) — 자동 감지된 거래와
  별도로 **추가 반영할 사용액**을 입력합니다. 자동 감지분은 이 숫자에
  포함되지 않아 처음에는 0이고, 서비스 남은 한도 센서의 `used`가 실제
  총 사용액입니다. 숫자 엔티티의 `used`·`detected_used` 속성으로도
  확인할 수 있습니다.

**"얼마나 더 쓸 수 있나"** 는 남은 한도(금액)와 `spendable`(정률 환산, 예: 카페
잔여 3,000원 → 3만원)을 함께 제공합니다.

## 서비스(액션)

| 서비스 | 설명 |
|---|---|
| `card_benefit.parse_message` | SMS 직접 입력(중복 알림 누락 보완), 응답 반환 |
| `card_benefit.tag_transaction` | 채널/무이자/포인트/프로모션 태그 보정 |
| `card_benefit.remove_transaction` | 잘못 파싱된 거래 삭제 |
| `card_benefit.adjust_spend` | 후불교통·도입 이전 사용분 실적 보정 |
| `card_benefit.quote` | 결제 예정 금액의 예상 할인·남은 금액 조회 |
| `card_benefit.test_template` | 저장 없이 템플릿/샘플 검사 |

이벤트: `card_benefit_transaction`, `card_benefit_limit_reached`.

## 알려진 한계

- Companion `last_notification` 센서는 **문구가 완전히 같으면 상태를 갱신하지
  않습니다.** 같은 금액·가맹점 결제가 연속되면 누락될 수 있어 `parse_message`
  서비스로 보완하세요.
- SMS만으로 **오프라인/앱내/자동납부/스마트오더**, 무이자할부, 포인트 사용,
  타 프로모션 여부를 100% 알 수 없습니다. `tag_transaction`으로 표시하세요.
- 후불교통(실물) 실적은 SMS에 없어 전전월 합산이 비게 됩니다.
  `adjust_spend`로 보정하거나 `transit_type`을 실제와 맞추세요.
- 해외 결제는 파싱만 하고 한도에서 제외합니다(자동 환율 미지원).
- iOS는 SMS를 읽을 수 없어 Companion 알림 센서를 쓸 수 없습니다.
- 카드사가 혜택을 바꾸면 프리셋 JSON을 수정해야 합니다.
- SMS의 날짜·시간은 카드 시간대인 **KST(Asia/Seoul)** 로 해석합니다.
  알림 시각이 UTC여도 거래 시각은 KST로 저장되며, 이전 버전에서 UTC로
  저장된 거래도 읽을 때 KST 벽시계 시각으로 보정합니다.
- 실적은 이 통합을 도입한 뒤의 거래만 집계됩니다. 전월 거래 정보가
  전혀 없으면(도입 첫 달) 최소 구간(신한 40만원) 실적을 채운 것으로
  가정하며, `Previous month spend` 센서의 `assumed` 속성으로 표시됩니다.
  그 달의 실제 사용분은 `adjust_spend`로 보정하세요.
- 가족카드는 같은 `group`으로 한도·실적을 공유하며, 그룹의 첫 카드 규칙을
  사용합니다.

## 테스트

HA 테스트 플러그인은 POSIX 전용 모듈(`fcntl`, `resource`)을 쓰기 때문에
Linux/WSL에서 실행합니다(HA 실행은 하지 않음).

```bash
cd <프로젝트>
uv venv --python 3.13 ~/card-benefit-venv
uv pip install --python ~/card-benefit-venv/bin/python \
  --override <(printf 'lru-dict==1.4.1\n') -r requirements_test.txt
~/card-benefit-venv/bin/python -m pytest
```

`lru-dict` 1.4.1 override는 HA 2026.2가 고정한 1.3.0이 Windows용 휠이
없어 빌드에 실패하기 때문입니다(소스 빌드 도구가 없는 환경에서도 동작).

파서(실제 신한 샘플 2건·오타·취소·해외·스미싱), 기간 경계, 규칙 엔진(순서·
Plan Day·일/월 횟수·1회 상한·한도 소진·취소 복원·실적 제외), storage,
config flow(entry·카드 subentry·options)를 검사합니다.
