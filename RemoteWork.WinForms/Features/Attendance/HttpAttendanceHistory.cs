using System.Globalization;
using RemoteWork.WinForms.Infrastructure;

namespace RemoteWork.WinForms.Features.Attendance;

public sealed record AttendanceHistoryRow(Guid WorkSessionRef, int UserId, string DisplayName,
    string Department, DateOnly WorkDate, string State, string? ReasonCode,
    DateTimeOffset StartedAt, DateTimeOffset? NoonAt, DateTimeOffset? EndedAt, DateTimeOffset? RecordedAt)
{
    public string Status => State switch
    {
        "open" => "근무 중", "closed" => "퇴근 완료",
        "absent" => "결근 · 퇴근 누락", _ => "기록 확인 필요"
    };
    public static string Time(DateTimeOffset? value) => value is { } stamp
        ? stamp.ToOffset(TimeSpan.FromHours(9)).ToString("HH:mm", CultureInfo.InvariantCulture) : "―";
}

public sealed record AttendanceHistoryPage(AttendanceHistoryRow[] Records, string Scope, int? UserId,
    DateOnly FromDate, DateOnly ToDate, DateTimeOffset ServerTime, Guid? NextCursor);

public sealed record AttendanceHistoryResult(IReadOnlyList<AttendanceHistoryRow> Records, DateOnly FromDate, DateOnly ToDate);

/// <summary>Read-only PR96 consumer. Uses the captured login on every page; never repairs attendance.</summary>
public sealed class HttpAttendanceHistory(ApiClient.Session session)
{
    public async Task<AttendanceHistoryResult> ReadAsync(CancellationToken ct = default)
    {
        bool administrator = session.User.Role == "admin";
        string scope = administrator ? "all" : "self";
        var rows = new List<AttendanceHistoryRow>();
        var ids = new HashSet<Guid>();
        var cursors = new HashSet<Guid>();
        Guid? cursor = null;
        DateOnly? from = null, to = null;
        for (int pageNumber = 0; pageNumber < 100; pageNumber++)
        {
            session.ThrowIfChanged(); ct.ThrowIfCancellationRequested();
            string path = $"attendance/records?scope={scope}&limit=100";
            if (from is { } first && to is { } last)
                path += $"&from_date={first:yyyy-MM-dd}&to_date={last:yyyy-MM-dd}";
            if (cursor is { } after) path += "&cursor=" + after.ToString("D");
            var page = await session.GetAsync<AttendanceHistoryPage>(path, ct);
            session.ThrowIfChanged(); ct.ThrowIfCancellationRequested();
            if (page.Records is null || page.Records.Length > 100 || page.Scope != scope
                || page.UserId != (administrator ? (int?)null : session.User.Id)
                || page.FromDate == default || page.ToDate < page.FromDate
                || page.ToDate.DayNumber - page.FromDate.DayNumber > 365
                || page.ServerTime == default || page.ServerTime.Offset != TimeSpan.Zero
                || from is { } expectedFrom && (page.FromDate != expectedFrom || page.ToDate != to))
                throw Invalid();
            from = page.FromDate; to = page.ToDate;
            foreach (var row in page.Records)
            {
                if (row is null || row.WorkSessionRef == Guid.Empty || !ids.Add(row.WorkSessionRef)
                    || row.UserId <= 0 || !administrator && row.UserId != session.User.Id
                    || string.IsNullOrWhiteSpace(row.DisplayName) || row.Department is null
                    || row.WorkDate < from || row.WorkDate > to
                    || row.StartedAt == default || row.StartedAt.Offset != TimeSpan.Zero
                    || new[] { row.NoonAt, row.EndedAt, row.RecordedAt }.Any(x => x is { Offset: var offset } && offset != TimeSpan.Zero)
                    || row.EndedAt is { } end && end < row.StartedAt
                    || row.State is not ("open" or "closed" or "absent" or "review_required")
                    || row.State == "closed" != (row.EndedAt is not null)
                    || row.State == "absent" && (row.ReasonCode != "missed_clock_out" || row.RecordedAt is null)
                    || row.State != "absent" && (row.ReasonCode is not null || row.RecordedAt is not null))
                    throw Invalid();
                rows.Add(row);
            }
            if (page.NextCursor is null) return new(rows, from.Value, to!.Value);
            if (page.Records.Length == 0 || page.NextCursor != page.Records[^1].WorkSessionRef
                || !cursors.Add(page.NextCursor.Value)) throw Invalid();
            cursor = page.NextCursor;
        }
        throw new InvalidDataException("근태 기록이 많습니다. 조회 범위를 줄이는 기능이 필요합니다. 일부 기록을 전체로 표시하지 않습니다.");
    }

    private static InvalidDataException Invalid() => new("근태 기록 응답을 확인해 주세요.");
}
