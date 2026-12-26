# 변경 내역

## v2.0.15 · 2026-12-29

- 월티 허브에 연결된 조명의 밝기 조절과 냉난방·환기 기기의 모드 전환을 개선했습니다.
- 허브와 연결이 잠시 끊기면 마지막 상태를 최대 60초 동안 표시합니다. 연결을 복구하고 현재 상태를 확인한 뒤 제어를 다시 시작합니다.
- 콘센트, 난방, 인터폰, 엘리베이터의 기본 이름을 간결하게 정리했습니다. 사용자가 지정한 이름과 기존 엔티티 ID는 유지됩니다.

업데이트한 뒤 Home Assistant를 재시작하세요. 기존 월티 허브는 다시 등록할 필요가 없습니다.

## v2.0.14 · 2026-12-22

월티 앱과 Home Assistant의 화면 8장을 설치·연결 안내에 추가했습니다. 자동으로 발견된 허브를 선택하는 방법부터 월티 앱에서 연결을 허용하는 단계까지 화면을 보며 따라 할 수 있습니다.

허브가 보이지 않거나 `.local` 주소로 연결되지 않을 때 공유기에서 IP 주소를 확인하고 직접 입력하는 방법도 정리했습니다.

[설치·연결 안내 보기](https://github.com/WorltyTeam/worlty-homeassistant/blob/v2.0.14/README.md#설치)

## v2.0.13 · 2026-12-22

월티 허브가 자동으로 검색되지 않아도 **IP 주소만 입력해 연결**할 수 있습니다. MAC 주소 입력란을 없앴습니다.

월티 앱에서 **HA 연결 등록**을 열고, Home Assistant에서 허브의 IP 주소를 입력한 뒤 앱에서 요청을 승인하세요.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기존 연결과 엔티티 ID, 설정은 유지됩니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme) · [버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.12 · 2026-11-29

- 통합구성요소를 수동으로 추가할 때 검색된 월티 허브를 목록에서 선택할 수 있습니다. 주소 직접 입력도 사용할 수 있습니다.
- 등록 연결이 끊겨도 같은 허브에서 다시 시도할 수 있고, 승인 결과를 받지 못하면 앱에서 상태를 확인한 뒤 이어갈 수 있습니다.
- 저장된 등록 정보와 엔티티 ID를 유지하면서 연결과 기기 상태 반영을 개선했습니다. 상태값이 바뀐 엔티티만 갱신해 불필요한 처리를 줄였습니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme) · [버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.11 · 2026-11-28

- 월티 허브를 DHCP로도 자동검색할 수 있습니다. 연결은 월티 앱에서 승인합니다.
- 수동 등록 화면에서 월티 허브의 IP 주소를 입력할 수 있습니다. Home Assistant가 허브를 찾지 못했다면 제품 고유번호 또는 `.local` 주소를 함께 입력하세요.
- 이미 등록한 허브의 IP가 바뀌면 같은 허브인지 확인하고 주소를 갱신합니다. 기존 엔티티 ID와 설정은 유지됩니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme) · [버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.10 · 2026-11-28

- 월티 허브의 기기 구성이 바뀌면 기존 엔티티 ID와 사용자 설정을 유지하면서 소속 기기를 갱신합니다.
- 월티 허브의 상태 수신이 일시적으로 중단될 때 자동으로 복구하도록 개선했습니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기존 기기 연결은 유지됩니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme) · [버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.9 · 2026-11-19

월티 허브 자동발견 중 연결이 갑자기 끊기면 같은 주소로 최대 두 번 다시 시도합니다. 첫 재시도는 1초 뒤, 다시 끊기면 2초 뒤에 진행합니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme) · [버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.8 · 2026-11-12

월티 허브의 인터폰 시간 설정 이름을 현관별로 구분했습니다.

- 문열림 대기 시간
- 자동 문열림 지속시간
- 호출 거절 시간

각 항목 앞에 **세대현관** 또는 **공동현관**이 표시됩니다.

직접 지정한 이름과 기존 연결·엔티티 ID·설정값은 유지됩니다. 업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)
[버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.7 · 2026-11-12

- 월티 허브의 세대현관·공동현관에서 모드별 스위치와 열기 대기·자동 열기·자동 거절 시간 설정을 사용할 수 있습니다.
- 클래식 패드와 월티 허브의 IP 주소가 바뀌었을 때 같은 기기인지 확인하고 연결 주소를 갱신하는 처리를 개선했습니다.
- 초기 연결과 일시적인 응답 지연 상황에서 연결을 복구하는 처리를 개선하고, 불필요한 재접속을 줄였습니다.
- 기기 상태 반영과 여러 기기 제어 처리를 개선하고, 연결 문제를 확인할 수 있는 진단 정보를 보강했습니다.

기존 연결과 엔티티 ID·이름·영역·라벨·설정은 유지됩니다. 업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

인터폰 기능을 사용하려면 해당 기능을 지원하는 월티 허브 펌웨어가 필요합니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)
[버전별 변경 내역](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/CHANGELOG.md)

## v2.0.6 · 2026-11-05

- Home Assistant 2026.11에서 냉난방·온수 기기의 온도와 공기질 센서 단위의 호환성을 개선했습니다. 기존 지원 버전도 계속 사용할 수 있습니다.
- 연결 오류나 취소가 발생했을 때 연결을 정리하고 복구하는 처리를 개선했습니다.

기존 연결과 엔티티 ID·이름·영역·라벨·설정은 유지됩니다. 업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.5 · 2026-11-05

- 월티 허브가 제공하는 공통 이름을 사용해 기기명과 기능명이 반복되는 표시를 개선했습니다.
- 이름이 잘못되거나 제공되지 않아도 기존 이름으로 표시하며 연결과 제어를 유지합니다.
- Marketplace의 스마트홈 허브 분류를 반영하고, 설치 안내를 Marketplace와 HACS에 맞춰 정리했습니다.

기본 표시 이름은 달라질 수 있으며, 일부 화면에서는 Home Assistant가 기기 이름을 함께 표시합니다. Home Assistant에서 직접 지정한 이름과 기존 엔티티 ID·영역·라벨·설정은 유지됩니다. 클래식 패드의 동작은 바뀌지 않았습니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.4 · 2026-10-26

월티 허브의 기기와 기능 이름을 알아보기 쉽게 정리했습니다.

- 기기명과 기능명을 Home Assistant 기본 방식으로 함께 표시합니다. 예: `거실 어웨어 온도`
- 월티 앱에서 지정한 이름과 기기·기능 번호를 그대로 표시합니다.
- 하위 기기 이름에 허브 이름이 반복되지 않도록 정리했습니다.

자동으로 표시되는 기본 이름은 달라질 수 있습니다. Home Assistant에서 직접 지정한 이름과 기존 연결·엔티티 ID·영역·라벨·저장 설정은 유지됩니다. 클래식 패드의 동작은 바뀌지 않았습니다.

업데이트한 뒤에는 Home Assistant를 재시작해 주세요. 기기를 다시 등록할 필요는 없습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.3 · 2026-10-26

월티 허브 검색 과정에서 불필요하게 기다릴 수 있는 구간을 줄였습니다.

기존 연결과 기기·엔티티 ID 및 저장 설정은 유지됩니다. 업데이트한 뒤에는 Home Assistant를 재시작해 주세요.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.2 · 2026-10-25

월티 허브의 기기 등록·조회 방식을 최신 Home Assistant 규격에 맞춰, 향후 버전에서 지원이 종료될 기능의 사용을 정리했습니다.

기존 연결과 기기·엔티티 ID, 이름·영역·라벨 및 저장 설정은 유지됩니다. 업데이트한 뒤에는 Home Assistant를 재시작해 주세요.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.1 · 2026-10-25

HACS에서 제품 이미지와 버전 배지가 정상으로 표시되도록 이미지 주소를 수정했습니다.

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant#readme)

## v2.0.0 · 2026-10-25

클래식 패드와 월티 허브에 연결된 기기를 Home Assistant에서도 제어하세요.

### 주요 내용

- 클래식 패드와 월티 허브를 **Worlty 통합구성요소 하나**로 연결할 수 있습니다.
- 자동 검색에서 연결할 제품의 이름을 확인할 수 있습니다.
- 클래식 패드는 **기본·고급 표시 모드**를 선택할 수 있습니다. 기본 모드에서도 기기 제어와 루틴·타이머·자동 켜기/끄기 스위치를 사용할 수 있습니다.
- 냉난방 프리셋의 상태 표시와 사용자 지정 허브 이름 반영을 개선했습니다.
- 연결 문제를 확인할 수 있도록 진단 정보를 보강했습니다.

### 지원 환경

Home Assistant **2026.9.2 이상**이 필요합니다.

### 설치 및 업데이트

[설치·연결 안내](https://github.com/WorltyTeam/worlty-homeassistant/blob/release/2.0.0/README.md)를 따라 주세요. 설치하거나 업데이트한 뒤에는 Home Assistant를 재시작해 주세요.

현재 Worlty를 업데이트할 때는 기기를 다시 등록할 필요가 없습니다. 예전 `worlty` 통합구성요소를 사용 중이라면 README의 이관 안내를 먼저 확인해 주세요.
