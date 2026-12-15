using RemoteWork.WinForms.Infrastructure;

namespace RemoteWork.WinForms.Features.Attendance;

public partial class AttendanceControl
{
    private bool historyLoading;
    public Task PendingHistoryLoad { get; private set; } = Task.CompletedTask;
    public Task RefreshAttendanceAsync() => PendingHistoryLoad = LoadAttendanceAsync();

    private async Task LoadAttendanceAsync()
    {
        if (!LeaveLive || LeaveOnly || historyLoading) return;
        historyLoading = true;
        gridAttendance.Rows.Clear();
        lblAttendanceTitle.Text = "출퇴근 기록 조회 중…";
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(leaveLifetime.Token, leaveSession!.Cancellation);
        try
        {
            var history = await new HttpAttendanceHistory(leaveSession).ReadAsync(linked.Token);
            if (!LeaveLive || linked.IsCancellationRequested) return;
            bool admin = leaveSession.User.Role == "admin";
            foreach (var row in history.Records)
            {
                int index = gridAttendance.Rows.Add(row.DisplayName, row.Department,
                    row.WorkDate.ToString("yyyy.MM.dd"), AttendanceHistoryRow.Time(row.StartedAt),
                    AttendanceHistoryRow.Time(row.EndedAt), row.Status, "원격");
                gridAttendance.Rows[index].Tag = row;
                gridAttendance.Rows[index].Cells[columnAttendanceStatus.Index].ToolTipText = row.Status;
            }
            columnAttendanceEmployee.Visible = columnAttendanceDepartment.Visible = admin;
            lblAttendanceTitle.Text = $"{(admin ? "직원 출퇴근 기록" : "내 출퇴근 기록")} · {history.FromDate:MM.dd}~{history.ToDate:MM.dd} · {history.Records.Count}건";
        }
        catch (OperationCanceledException) when (linked.IsCancellationRequested || !LeaveLive) { }
        catch (Exception ex) when (ex is ApiException or HttpRequestException or InvalidDataException or OperationCanceledException)
        {
            if (!LeaveLive || linked.IsCancellationRequested) return;
            gridAttendance.Rows.Clear();
            lblAttendanceTitle.Text = ex is ApiException { StatusCode: 403 }
                ? "출퇴근 조회 권한 확인 필요 · 다시 로그인해 주세요."
                : "출퇴근 기록 조회 실패 · 서버 연결과 근태 기능을 확인해 주세요.";
        }
        finally { historyLoading = false; }
    }
}
