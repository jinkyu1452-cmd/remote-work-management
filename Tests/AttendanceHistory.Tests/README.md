# 실제 근태 이력 소비 검사

PR96 `4550610`의 `GET /api/v1/attendance/records` 계약을 소비한다.

```powershell
dotnet run --project Tests/AttendanceHistory.Tests/AttendanceHistory.Tests.csproj -c Release
```

실제 WinForms와 합성 HTTP를 사용한다. 직원 self/관리자 all, 원 필터를 고정한 다음 페이지,
다른 직원 데이터·중복 UUID·비정상 상태/커서 거절, 403, 늦은 응답의 접속 종료,
결근/퇴근 누락·UTC→KST·null 퇴근 표시, 실제 표/로그아웃 지움을 검사한다.
공유 서버 로그인·DB 쓰기·실물 지문 검사는 하지 않는다.

기존 연차 회귀: `Tests/Leave.Ui.Tests/Leave.Ui.Tests.csproj`.
