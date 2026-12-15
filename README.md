# 원격근무 업무처리 시스템

관리자와 직원의 업무 배정·수락·진행·결과 제출·검토, 공지·채팅, 근태 정보를 하나의 처리 흐름으로 연결한 5인 팀 프로젝트입니다. 웹과 Windows 데스크톱 화면이 공통 서버·DB를 사용합니다.

| 구분 | 내용 |
| --- | --- |
| 기간 | 2026.10.16 ~ 10.28 |
| 내 역할 | **Flask 공통 서버·MySQL DB·로그인/회원/권한·팀 기능 서버 연동** |
| 기술 | Python, Flask, SQLAlchemy, MySQL, C# .NET 8 WinForms, REST/HTTP |
| 시연 | [시연영상 보기·다운로드](https://github.com/jinkyu1452-cmd/remote-work-management/releases/download/demo-v1/demo.mp4) |
| 발표 | [발표자료](https://github.com/jinkyu1452-cmd/remote-work-management/releases/download/demo-v1/presentation.pptx) |
| 팀 원본 | [Esp3ra/2026-Moble-2nd-Team-Project](https://github.com/Esp3ra/2026-Moble-2nd-Team-Project) |

## 내가 구현한 부분

| 담당 | 코드·내용 |
| --- | --- |
| Flask 공통 서버 | [RemoteWork.Server/run.py](RemoteWork.Server/run.py), [앱 구성](RemoteWork.Server/remotework/__init__.py) — 웹·데스크톱이 사용할 공통 서버 기반 |
| MySQL DB 설계·연동 | [db.py](RemoteWork.Server/remotework/db.py), [models.py](RemoteWork.Server/remotework/models.py), [migrations](RemoteWork.Server/migrations/) |
| 로그인·회원·권한 | [auth.py](RemoteWork.Server/remotework/auth.py), [api.py](RemoteWork.Server/remotework/api.py) — 인증된 사용자와 권한에 따른 요청 처리 |
| 팀 기능 연동 지원 | 팀원별 업무·결과물·공지·채팅·장치 기능이 공통 서버와 DB에 연결되도록 지원 |
| 공통 통신 | 웹·데스크톱 클라이언트가 Flask 서버와 통신하는 기반 구현 |

담당 근거는 [발표자료 역할 분담표](docs/role-assignment.jpeg)입니다. 업무 처리 화면, 결과물 제출, 채팅·공지, 근태 장치 등 다른 팀원 기능도 전체 소스에 포함되어 있으며 이를 개인 단독 성과로 표시하지 않습니다.

## 구조

`WinForms / 웹 화면 → Flask 공통 서버 → SQLAlchemy → MySQL`

장치 관련 코드는 `Devices`와 `Tools`에 포함됩니다. 공통 API·인증·DB를 제공하고 팀원 기능의 연결을 지원한 점에 초점을 두었습니다.

## 실행 방법

1. Python 환경에서 `RemoteWork.Server/requirements.txt`를 설치합니다.
2. 로컬 시연은 서버 폴더에서 `python run.py --demo`로 시작합니다. 이 모드는 별도 SQLite를 사용합니다.
3. MySQL을 사용하는 팀 구성은 [기존 README](README.original.md)와 [설정 안내](docs/SETUP.md)를 따라 환경변수·DB·마이그레이션을 준비합니다. `.env.example`은 예시이며 실제 `.env`는 공개하지 않습니다.
4. Windows에서 .NET 8/Visual Studio로 [RemoteWork.sln](RemoteWork.sln)을 열고 WinForms 클라이언트의 서버 주소를 설정합니다.
5. 라즈베리파이·아두이노는 각 장치 안내를 따라 별도로 준비합니다.

## 확인 범위

원본 제출본의 공통 서버·클라이언트·장치 소스와 기존 시험 코드를 보존했습니다. 실제 DB·사용자 데이터·키·개인 설정은 제외했고, 사설 IP는 로컬 예시로 바꿨습니다. 이번 포트폴리오 정리에서 공유 MySQL·지문 장치·여러 PC 통합 시연을 다시 수행한 것은 아닙니다.

## 다른 프로젝트

[C# 굿즈샵 키오스크](https://github.com/jinkyu1452-cmd/csharp-goods-kiosk) · [AI 이미지 편집 프로그램](https://github.com/jinkyu1452-cmd/ai-image-editor) · [PIRATE DEFENSE — 실시간 협동 디펜스](https://github.com/jinkyu1452-cmd/pirate-defense) · [라즈베리파이 무인 주차 정산·차단기 제어](https://github.com/jinkyu1452-cmd/raspberrypi-parking-system) · [웨이퍼 모형 검사·분류 자동화 라인](https://github.com/jinkyu1452-cmd/wafer-inspection-automation)

[소스·기여 안내](SOURCE_NOTICE.md)
