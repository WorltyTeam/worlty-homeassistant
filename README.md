<p align="center">
  <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/products/worlty-hub-hero.png" alt="Worlty 월티 허브" width="640">
</p>

<p align="center">월티에 연결된 조명·냉난방·환기 기기를 Home Assistant에서도 사용하세요.</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/badges/version.svg" alt="버전 2.0.15">
  <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/badges/home-assistant.svg" alt="Home Assistant 2026.9.2 이상">
</p>

[버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/main/CHANGELOG.md)

| 클래식 패드 | 월티 허브 |
| :---: | :---: |
| <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/products/classic-pad.jpg" alt="클래식 패드 제품 사진" width="240"> | <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/products/worlty-hub.png" alt="월티 허브 제품 사진" width="240"> |
| 월티 앱의 액세스 토큰으로 연결합니다. | 월티 앱에서 연결 요청을 승인합니다. |
| [클래식 패드 연결 안내](#클래식-패드-연결) | [월티 허브 연결 안내](#월티-허브-연결) |

Worlty 하나로 두 제품을 모두 연결할 수 있습니다.

<a id="설치"></a>

## ① 설치하기

Home Assistant **2026.9.2 이상**이 필요합니다. Home Assistant와 월티 제품을 같은 네트워크에 연결하고, 월티 앱에서 제품이 온라인인지 확인해 주세요.

1. 아래 버튼을 누르세요. 처음 사용하는 경우 평소 접속하는 **Home Assistant 주소**를 입력하고 연동할 Home Assistant를 여세요.

   [![Marketplace 또는 HACS에서 Worlty 열기](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=WorltyTeam&repository=worlty-homeassistant&category=integration)

2. **WorltyTeam/worlty-homeassistant**가 표시되면 **추가**를 누르세요. GitHub 연결을 요청하면 화면 안내에 따라 인증하세요.
3. **Worlty** 페이지에서 **설치** 또는 **다운로드**를 누르고 최신 버전을 선택하세요. 월티 허브를 IP 주소만으로 연결하려면 **Worlty 2.0.13 이상**이 필요합니다.
4. 설치가 끝나면 Home Assistant를 재시작하세요. 다시 접속한 뒤 아래에서 사용하는 제품의 연결 방법을 따라 주세요.

<details>
<summary>설치 버튼이 열리지 않을 때</summary>

아래 저장소 주소를 복사한 뒤 Home Assistant 버전에 맞게 추가하세요.

```text
https://github.com/WorltyTeam/worlty-homeassistant
```

- **Home Assistant 2026.11 이상** — **설정 > Marketplace > 링크에서 추가**를 열고 **GitHub 링크**에 주소를 붙여 넣은 뒤 **추가**를 누르세요.
- **Home Assistant 2026.9.2~2026.10** — [HACS](https://www.hacs.xyz/docs/use/)를 열고 오른쪽 위 **⋮ > 사용자 지정 저장소**를 선택하세요. 주소를 붙여 넣고 유형을 `통합구성요소(Integration)`로 선택한 뒤 **추가**를 누르세요.

추가한 **Worlty**를 열어 설치하고 Home Assistant를 재시작하세요.

</details>

<details>
<summary>파일을 직접 복사해 설치할 때</summary>

1. [최신 릴리즈](https://github.com/WorltyTeam/worlty-homeassistant/releases/latest)에서 `Source code (zip)`을 내려받아 압축을 푸세요.
2. 압축을 푼 폴더 안의 `custom_components/worlty_core` 폴더를 Home Assistant 설정 폴더의 `custom_components` 아래에 복사하세요. `custom_components` 폴더가 없으면 만들어 주세요.
3. `configuration.yaml`이 있는 폴더를 기준으로 `custom_components/worlty_core/manifest.json` 파일이 있는지 확인한 뒤 Home Assistant를 재시작하세요.

</details>

## 연결

- **월티 허브**가 Home Assistant에 이미 보여도 월티 앱에서 먼저 연결을 시작하세요.
- **클래식 패드**를 사용한다면 [클래식 패드 연결](#클래식-패드-연결)로 이동하세요. Home Assistant의 **설정 > 기기 및 서비스 > 통합 구성 요소**에서 패드를 찾을 수 있습니다. 패드가 보이지 않으면 **통합 구성 요소 추가**에서 **Worlty**를 검색하세요.

### 월티 허브 연결

#### ② 월티 앱에서 연결 시작하기

1. 월티 앱에서 **메뉴 > 기기와 서비스 연결 > Home Assistant**를 여세요.
2. 연결할 허브를 선택하세요.
3. **새 연결**에서 **연결하기**를 누르세요.

**연결 요청 대기**가 표시되면 남은 시간 안에 ③ 단계를 진행하세요.

| 연결하기 | 연결 요청 대기 |
| :---: | :---: |
| <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/app-start.png" alt="새 연결에서 연결하기 버튼 선택" width="310"> | <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/app-waiting.png" alt="연결 요청 대기 상태에서 남은 시간과 로컬 연결 주소 확인" width="310"> |

#### ③ Home Assistant에서 기기 추가하기

1. **설정 > 기기 및 서비스 > 통합 구성 요소**를 여세요.
2. **발견된 통합 구성 요소**에서 같은 이름의 허브를 찾으세요.
3. 해당 허브의 **추가**를 누르세요.
4. **월티 허브 연결** 창에서 **확인**을 누르세요.

| 자동으로 발견된 허브 | 연결 요청 보내기 |
| :---: | :---: |
| <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/discovered.png" alt="발견된 통합 구성 요소에 나타난 월티 허브와 추가 버튼" width="348"> | <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/confirm-discovered.png" alt="자동으로 발견된 월티 허브의 연결 요청을 보내는 확인 버튼" width="520"> |

<details>
<summary>허브가 보이지 않을 때 · 목록에서 선택하거나 IP 주소로 연결하기</summary>

1. 아래 버튼을 누르세요. 또는 **통합 구성 요소 추가**에서 **Worlty**를 검색하세요.

   [![Home Assistant에 Worlty 추가하기](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=worlty_core)

2. **월티 허브 연결**을 선택하세요.

   | Worlty 검색 | 월티 허브 연결 선택 |
   | :---: | :---: |
   | <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/find-worlty.png" alt="브랜드 선택 화면에서 Worlty를 검색한 결과" width="420"> | <img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/choose-product.png" alt="월티 허브 연결과 클래식 패드 연결 중 사용하는 제품 선택" width="420"> |

**목록에 허브가 있으면**

1. **월티 허브 선택** 목록에서 연결할 허브를 고르세요.
2. **확인**을 누른 뒤 ④ 단계로 이동하세요.

**IP 주소로 연결하려면**

목록에 허브가 없거나 월티 앱에서 복사한 `.local` 주소로 연결되지 않으면 **주소 직접 입력**을 선택하세요. 검색된 허브가 없으면 주소 입력 화면이 바로 열립니다.

1. 공유기 관리 화면의 **연결된 기기** 목록에서 월티 허브의 현재 IP 주소를 확인하세요.
2. **월티 허브 주소**에 IP 주소만 입력하세요. 아래 화면의 `192.168.1.50`은 예시입니다. 포트를 바꾸지 않았다면 **상세 연결 설정**은 그대로 두세요.

<img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/hub-ip.png" alt="월티 허브 주소 입력란에 예시 IP 주소 192.168.1.50을 입력한 화면과 오른쪽 아래 확인 버튼" width="560">

IP 주소를 입력한 뒤 **확인**을 누르세요. 이어서 ④ 단계에서 연결을 승인하세요.

</details>

#### ④ 월티 앱에서 승인하기

1. 월티 앱으로 돌아가 방금 보낸 연결 요청이 맞는지 확인하세요.
2. **연결 허용**을 누르세요.

<img src="https://raw.githubusercontent.com/WorltyTeam/worlty-homeassistant/v2.0.15/assets/guide/app-approve.png" alt="요청자 ID와 허용 권한을 확인한 뒤 연결 허용 버튼 선택" width="340">

#### ⑤ 연결 완료 확인하기

1. Home Assistant에서 **설정 > 기기 및 서비스 > Worlty**를 여세요.
2. 허브에 연결된 기기와 현재 상태가 보이는지 확인하세요.

<details>
<summary>연결한 기기 사용하기 · 자동 재연결</summary>

- **조명·냉난방·환기** 기기를 켜고 끄거나 밝기, 온도, 풍량을 조절할 수 있습니다. 기기에 따라 커튼을 열고 닫거나 센서 상태도 확인할 수 있습니다.
- **인터폰**은 기기에 따라 **열기예약**, **자동열기**, **거절** 스위치가 표시됩니다.
- 허브와 연결이 끊기면 Home Assistant가 자동으로 다시 연결을 시도합니다. 마지막 상태가 최대 60초 동안 보일 수 있습니다. 연결이 복구되고 현재 상태를 확인한 뒤에 다시 제어할 수 있습니다.

</details>

### 클래식 패드 연결

1. 월티 앱에서 연결할 클래식 패드의 **액세스 토큰**을 복사하세요.
2. Home Assistant에서 검색된 패드를 선택하세요. 직접 추가할 때는 **Worlty > 클래식 패드 연결**을 누르세요.
3. 토큰을 붙여 넣고 연결을 완료하세요. 주소와 포트 입력란이 보이면 월티 앱에서 확인한 값을 입력해 주세요.

클래식 패드가 여러 대라면 각 패드의 토큰으로 한 대씩 연결하세요.

<details>
<summary>클래식 패드의 상세 설정 표시하기</summary>

연결한 클래식 패드의 **구성**을 열어 표시 모드를 선택하세요.

- **기본**: 기기 제어·센서와 루틴·타이머·자동 켜기/끄기 스위치
- **고급**: 기본 항목과 시간·온도·보정값 등의 상세 설정

자동화에서 상세 설정을 사용하고 있다면 **고급** 모드를 선택해 주세요. 필터 잔여 시간과 타이머의 반복 간격·작동 시간 등은 월티 앱에서 변경하세요.

</details>

<details>
<summary>예전 월티 통합구성요소에서 옮기기</summary>

예전 `worlty` 통합구성요소를 사용 중인 경우에만 아래 절차가 필요합니다. 현재 Worlty를 사용 중이라면 업데이트 후 다시 등록하지 않아도 됩니다.

1. Home Assistant 설정을 백업하고 기존 월티 통합구성요소를 비활성화합니다.
2. 새 **Worlty** 통합구성요소에서 기기를 다시 연결합니다.
3. 자동화·대시보드의 엔티티를 새 항목으로 바꾸고, 이름·영역·라벨을 옮깁니다.
4. 정상 동작을 확인한 뒤 기존 통합구성요소를 삭제합니다.

</details>

<details>
<summary>월티 허브 업데이트 미리보기 · 아직 배포되지 않은 기능</summary>

- **연결이 끊겼을 때** 마지막 상태를 최대 60초간 표시합니다. 이때는 제어할 수 없습니다. 60초가 지나도 연결되지 않으면 **사용 불가**로 바뀌며, 다시 연결되면 허브에서 받은 값으로 갱신합니다.
- **기기를 교체했을 때** 제어가 차단되면 Worlty의 허브 설정에서 **교체한 기기 확인**을 여세요. 실제로 교체한 기기만 선택하면 기존 자동화에서 다시 제어할 수 있습니다.
- **조명**에서 지원하는 색온도 단계, 색온도 프리셋, 조명 모드를 조절할 수 있습니다. 표시 언어를 바꿔도 자동화가 같은 선택값을 인식하도록 하려면 **개발자 도구 > 상태**에서 `worlty_reported_value` 속성을 확인하세요. 이 값을 자동화 조건에 사용하세요.
- **환기**에서 지원하는 풍량이 20%·60%·100%라면 30%를 선택할 때 60%로 맞춥니다. 기존 자동화의 `auto`나 `eco`가 동작하지 않으면 **자동 운전**(`auto_mode`)·**자동 풍량**(`auto_speed`) 또는 **절전 운전**(`eco_mode`)·**절전 풍량**(`eco_speed`) 중 원하는 항목을 다시 선택하세요.

</details>

## 문제 해결

| 증상 | 확인할 내용 |
| --- | --- |
| 설치 후 Worlty가 검색되지 않아요. | Home Assistant를 재시작한 뒤 브라우저를 새로고침하고 **통합 구성 요소 추가**에서 `Worlty`를 검색하세요. |
| 허브 IP를 입력해도 응답 시간이 초과돼요. | 공유기에서 허브 IP가 바뀌었는지 확인하세요. 게스트 Wi-Fi나 기기 간 통신 차단 설정을 사용 중이라면 Home Assistant에서 허브에 연결할 수 있는지 확인하세요. |
| 클래식 패드의 토큰 오류가 나요. | 연결할 패드가 맞는지 확인하고, 월티 앱에서 해당 패드의 토큰을 다시 복사해 주세요. |
| 월티 앱에 승인 요청이 보이지 않아요. | 앱에서 같은 허브를 선택했는지 확인하세요. 대기 시간이 지났다면 앱에서 **새 연결 > 연결하기**를 다시 누른 뒤 Home Assistant에서 **다시 시도**를 누르세요. |
| 앱에서 이미 허용했는데 Home Assistant에 승인 상태 확인이 떠요. | 안내받은 연결 복구 번호가 있다면 **연결 복구 번호 입력**을 선택하세요. |
| Home Assistant의 기존 연결 정보를 찾을 수 없다고 나와요. | 기존 Worlty 항목을 유지하고, 월티 허브 연결이 들어 있는 Home Assistant 백업을 복원한 뒤 다시 시도하세요. |
| 연결했던 기기가 응답하지 않아요. | 먼저 월티 앱에서 제품이 온라인인지 확인하고, Home Assistant와 같은 네트워크에 연결되어 있는지 확인해 주세요. |

문제가 계속되면 [문제 제보](https://github.com/WorltyTeam/worlty-homeassistant/issues/new/choose)로 알려 주세요.
로그나 화면을 첨부할 때는 액세스 토큰 등 인증 정보와 개인정보를 지워 주세요.
