using System.Net;
using System.Reflection;
using System.Text;
using System.Text.Json;
using RemoteWork.WinForms.Features.Attendance;
using RemoteWork.WinForms.Infrastructure;
using RemoteWork.WinForms.Ui;

static class Program
{
    static int checks;
    static readonly DateOnly Day = new(2026,10,26);
    static readonly DateTimeOffset Stamp = new(2026,10,26,1,0,0,TimeSpan.Zero);
    static AttendanceHistoryRow Row(int user = 5, string state = "absent") => new(Guid.NewGuid(),user,"합성 직원","시험팀",Day.AddDays(-1),state,
        state == "absent" ? "missed_clock_out" : null,Stamp.AddDays(-1),null,state == "closed" ? Stamp.AddDays(-1).AddHours(8) : null,
        state == "absent" ? Stamp : null);
    static HttpResponseMessage Ok(object data) => new(HttpStatusCode.OK) { Content = new StringContent(JsonSerializer.Serialize(new {ok=true,data},ApiClient.Json),Encoding.UTF8,"application/json") };
    static AttendanceHistoryPage Page(bool admin, AttendanceHistoryRow[] rows, Guid? cursor = null) => new(rows,admin?"all":"self",admin?null:5,Day.AddDays(-30),Day,Stamp,cursor);
    static void Check(bool condition,string name) { if(!condition)throw new Exception(name);checks++; }
    static void Wait(Task task) { while(!task.IsCompleted) { Application.DoEvents();Thread.Sleep(1); } task.GetAwaiter().GetResult(); }
    static T Field<T>(object o,string n) => (T)o.GetType().GetField(n,BindingFlags.NonPublic|BindingFlags.Instance)!.GetValue(o)!;
    static ApiClient Login(Handler h) { var api=new ApiClient("http://127.0.0.1:51234",h);Wait(api.LoginAsync("synthetic","synthetic-password"));return api; }
    [STAThread] static int Main()
    {
        ApplicationConfiguration.Initialize();
        Control.CheckForIllegalCrossThreadCalls=true;
        try {
            var a=Row();var b=Row(state:"closed");int page=0;
            var h=new Handler(r=> {
                Check(r.Method==HttpMethod.Get && r.Headers.Authorization?.Scheme=="Bearer","authenticated GET only");
                Check(r.RequestUri!.Query.Contains("scope=self"),"employee self scope");
                if(page++==0)return Task.FromResult(Ok(Page(false,[a],a.WorkSessionRef)));
                Check(r.RequestUri.Query.Contains("cursor="+a.WorkSessionRef) && r.RequestUri.Query.Contains("from_date=2026-09-26"),"fixed filter and next cursor");
                return Task.FromResult(Ok(Page(false,[b])));
            });
            using(var api=Login(h)) {
                var task=new HttpAttendanceHistory(api.CaptureSession()).ReadAsync();Wait(task);
                Check(task.Result.Records.Count==2,"all pages returned");
                Check(a.Status=="결근 · 퇴근 누락" && AttendanceHistoryRow.Time(a.EndedAt)=="―","absence preserves null clock-out");
                Check(AttendanceHistoryRow.Time(a.StartedAt)=="10:00","UTC displayed as KST");
            }
            using(var api=Login(new Handler(r=>{Check(r.RequestUri!.Query.Contains("scope=all"),"administrator all scope");return Task.FromResult(Ok(Page(true,[Row(99)])));},true))) {
                var t=new HttpAttendanceHistory(api.CaptureSession()).ReadAsync();Wait(t);Check(t.Result.Records.Single().UserId==99,"administrator sees actual other user");
            }
            Reject(Page(false,[Row(99)]),"cross-user row refused");
            Reject(Page(false,[a with {EndedAt=Stamp}]),"absence with fabricated end refused");
            Reject(Page(false,[a with {ReasonCode=null}]),"missing absence reason refused");
            Reject(Page(false,[a,a]),"duplicate work session refused");
            Reject(Page(false,[a],Guid.NewGuid()),"invalid next cursor refused");
            using(var api=Login(new Handler(_=>Task.FromResult(new HttpResponseMessage(HttpStatusCode.Forbidden){Content=new StringContent("{\"ok\":false,\"error\":{\"code\":\"IDENTITY_NOT_ALLOWED\",\"message\":\"denied\"}}",Encoding.UTF8,"application/json")})))) {
                try {Wait(new HttpAttendanceHistory(api.CaptureSession()).ReadAsync());throw new Exception("expected 403");}catch(ApiException e){Check(e.StatusCode==403,"current role revocation respected");}
            }
            var late=new TaskCompletionSource<HttpResponseMessage>();
            using(var api=Login(new Handler(_=>late.Task))) {
                var t=new HttpAttendanceHistory(api.CaptureSession()).ReadAsync();api.ClearIdentity();late.SetResult(Ok(Page(false,[a])));
                try{Wait(t);throw new Exception("late result accepted");}catch(OperationCanceledException){checks++;}
            }
            using(var api=Login(new Handler(_=>Task.FromResult(Ok(Page(false,[a]))))))
            using(var panel=new AttendanceControl(PreviewRole.Employee,api.CaptureSession(),null))
            using(var host=new Form {ShowInTaskbar=false,StartPosition=FormStartPosition.Manual,Location=new(-20000,-20000)}) {
                host.Controls.Add(panel);host.Show();
                var grid=Field<DataGridView>(panel,"gridAttendance");
                Check(grid.Rows.Count==0,"live page has no sample history");
                Wait(panel.RefreshAttendanceAsync());Check(grid.Rows.Count==1 && grid.Rows[0].Cells[5].Value!.ToString()==a.Status,"actual absence shown in existing form");
                api.ClearIdentity();Application.DoEvents();Check(grid.Rows.Count==0,"logout clears attendance rows");host.Close();
            }
            Console.WriteLine($"PASS: {checks} attendance history checks; synthetic HTTP only, no real account/database/sensor writes.");return 0;
        }catch(Exception e){Console.Error.WriteLine(e);return 1;}
    }
    static void Reject(AttendanceHistoryPage data,string name) {
        using var api=Login(new Handler(_=>Task.FromResult(Ok(data))));
        try{Wait(new HttpAttendanceHistory(api.CaptureSession()).ReadAsync());throw new Exception(name);}catch(InvalidDataException){checks++;}
    }
    sealed class Handler(Func<HttpRequestMessage,Task<HttpResponseMessage>> records,bool admin=false):HttpMessageHandler {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage r,CancellationToken ct) {
            if(r.RequestUri!.AbsolutePath.EndsWith("/auth/login")) return Task.FromResult(Ok(new LoginResult("synthetic-token","Bearer",Stamp.AddYears(10),new UserInfo(5,"synthetic","합성 직원","TEST","시험팀",admin?"admin":"employee",true))));
            return records(r);
        }
    }
}
