// Sends requests in the background, and remembers how each one went. It's C# because PowerShell
// can't wait for several requests at once. Windows PowerShell only knows C# 5.

using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.WebSockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace DocuVaultDrills
{
    public class Sample
    {
        public DateTime Start;
        public string Source;  // "load" or "probe"
        public string Name;
        public int Round;
        public int Status;  // 0: no answer
        public double Ms;
        public string Detail;  // never tokens, URLs or contents
    }

    public class Reply
    {
        public int Status;
        public string Body = "";
        public string Cache = "";
        public int RetryAfter = 5;
        public string Error = "";
    }

    public class Person
    {
        public string Token;
        public string DocumentId;
    }

    public class Upload
    {
        public string Id;
        public DateTime Time;
    }

    public class SocketEvent
    {
        public DateTime Time;
        public string Text;
    }

    public class Client
    {
        static readonly string[] Words = {
            "lighthouse", "mountain", "silver", "harbor", "garden", "violin", "meadow", "copper"
        };

        readonly HttpClient http;
        readonly string baseUrl;
        readonly CancellationTokenSource stop = new CancellationTokenSource();
        int inFlight;

        public readonly ConcurrentQueue<Sample> Samples = new ConcurrentQueue<Sample>();
        public readonly ConcurrentQueue<Upload> Uploads = new ConcurrentQueue<Upload>();
        public readonly ConcurrentQueue<SocketEvent> SocketEvents = new ConcurrentQueue<SocketEvent>();
        public Person[] People = new Person[0];

        public Client(string baseUrl, int timeoutSeconds)
        {
            // By default, Windows PowerShell only allows two connections to a server.
            ServicePointManager.DefaultConnectionLimit = 500;
            ServicePointManager.Expect100Continue = false;
            this.baseUrl = baseUrl;
            http = new HttpClient(new HttpClientHandler { UseProxy = false });
            http.Timeout = TimeSpan.FromSeconds(timeoutSeconds);
        }

        public int InFlight { get { return inFlight; } }

        // --- Waiting for one request ---

        public Reply Post(string path, string contentType, string body)
        {
            var content = new StringContent(body, Encoding.UTF8, contentType);
            return Task.Run(() => Execute("POST", Api(path), null, content)).Result;
        }

        public Reply Get(string path, string token)
        {
            return Task.Run(() => Execute("GET", Api(path), token, null)).Result;
        }

        public Reply UploadText(string token, string name, string text)
        {
            return Task.Run(() => Execute("POST", Api("/documents"), token, MakeFile(name, text))).Result;
        }

        // --- Background load ---

        public void StartLoad(double perSecond)
        {
            var token = stop.Token;
            Task.Run(async () =>
            {
                // Follows the clock, so that a slow computer or app doesn't make it send less.
                var watch = Stopwatch.StartNew();
                for (int n = 0; !token.IsCancellationRequested; n++)
                {
                    if (inFlight < 300) SendLoad(n);
                    else Add("load", "not_sent", 0, DateTime.Now, 0, 0, "too many unanswered");
                    double wait = (n + 1) / perSecond * 1000 - watch.ElapsedMilliseconds;
                    if (wait > 0) await Task.Delay((int)wait).ConfigureAwait(false);
                }
            });
        }

        void SendLoad(int n)
        {
            // Not n % People.Length: the same people would always do the searching.
            var person = People[n / 3 % People.Length];
            if (n % 3 == 0) Fire(() => Search("load", n, person));
            else if (n % 3 == 1) Fire(() => List("load", n, person));
            else Fire(() => Download("load", n, person, false));
        }

        public void StopLoad()
        {
            stop.Cancel();
        }

        public void WaitForAnswers(int seconds)
        {
            var watch = Stopwatch.StartNew();
            while (inFlight > 0 && watch.Elapsed.TotalSeconds < seconds) Thread.Sleep(100);
        }

        // --- Probes: one request to each endpoint, at the same time ---

        public void Probe(int round)
        {
            var person = People[round % People.Length];
            Fire(() => Simple("probe", "health", round, "/health"));
            Fire(() => Simple("probe", "ready", round, "/health/ready"));
            Fire(() => Search("probe", round, person));
            Fire(() => List("probe", round, person));
            Fire(() => Download("probe", round, person, true));
            Fire(() => ProbeUpload(round, person));
        }

        async Task Simple(string source, string name, int round, string path)
        {
            await Measure(source, name, round, () => Execute("GET", Api(path), null, null), reply =>
            {
                var status = Find(reply.Body, "\"status\":\\s*\"(\\w+)\"");
                var circuit = Find(reply.Body, "\"circuit\":\\s*\"(\\w+)\"");
                return circuit == "" ? status : status + ", circuit " + circuit;
            }).ConfigureAwait(false);
        }

        Task Search(string source, int n, Person person)
        {
            var path = "/search?q=" + Words[n % Words.Length];
            return Measure(source, "search", n,
                () => Execute("GET", Api(path), person.Token, null), reply => reply.Cache);
        }

        Task List(string source, int n, Person person)
        {
            return Measure(source, "list", n,
                () => Execute("GET", Api("/documents"), person.Token, null), reply => "");
        }

        async Task Download(string source, int n, Person person, bool alsoFile)
        {
            var path = "/documents/" + person.DocumentId + "/download";
            var link = await Measure(source, "download_link", n,
                () => Execute("GET", Api(path), person.Token, null), reply => "").ConfigureAwait(false);
            if (!alsoFile) return;
            var url = Find(link.Body, "\"url\":\\s*\"([^\"]+)\"").Replace("\\u0026", "&").Replace("\\/", "/");
            if (link.Status != 200 || url == "")
            {
                Add(source, "download_file", n, DateTime.Now, 0, 0, "no link");
                return;
            }
            await Measure(source, "download_file", n,
                () => Execute("GET", url, null, null), reply => "").ConfigureAwait(false);
        }

        async Task ProbeUpload(int round, Person person)
        {
            var reply = await Measure("probe", "upload", round,
                () => Execute("POST", Api("/documents"), person.Token,
                    MakeFile("probe-" + round + ".txt", "A probe about harbor and silver.")),
                r => "").ConfigureAwait(false);
            if (reply.Status == 201)
                Uploads.Enqueue(new Upload { Id = Find(reply.Body, "\"id\":\\s*\"([0-9a-f-]{36})\""), Time = DateTime.Now });
        }

        // --- WebSockets ---

        // Stays connected until the load stops, and connects again whenever that breaks.
        public void StartSocket(int number)
        {
            var person = People[number % People.Length];
            Task.Run(() => RunSocket(number, person, stop.Token));
        }

        async Task RunSocket(int number, Person person, CancellationToken token)
        {
            var url = new Uri(Regex.Replace(baseUrl, "^http", "ws") + "/api/ws/notifications");
            string lastError = null;
            while (!token.IsCancellationRequested)
            {
                var text = "";
                using (var socket = new ClientWebSocket())
                {
                    try
                    {
                        await socket.ConnectAsync(url, token).ConfigureAwait(false);
                        var auth = Encoding.UTF8.GetBytes("{\"type\":\"auth\",\"token\":\"" + person.Token + "\"}");
                        await socket.SendAsync(new ArraySegment<byte>(auth), WebSocketMessageType.Text, true, token).ConfigureAwait(false);
                        var buffer = new ArraySegment<byte>(new byte[4096]);
                        var isFirst = true;
                        while (true)
                        {
                            var result = await socket.ReceiveAsync(buffer, token).ConfigureAwait(false);
                            if (result.MessageType == WebSocketMessageType.Close)
                            {
                                text = "closed with code " + (int)(result.CloseStatus ?? 0);
                                break;
                            }
                            if (isFirst) AddSocketEvent(number, "connected");
                            isFirst = false;
                            lastError = null;
                        }
                    }
                    catch (Exception)
                    {
                        // Either a broken connection, or a close code that this computer refuses.
                        if (token.IsCancellationRequested) return;
                        text = socket.CloseStatus.HasValue
                            ? "closed with code " + (int)socket.CloseStatus.Value
                            : "connection failed or lost";
                    }
                }
                if (text != lastError) AddSocketEvent(number, text);
                lastError = text;
                try { await Task.Delay(1000, token).ConfigureAwait(false); }
                catch (OperationCanceledException) { return; }
            }
        }

        void AddSocketEvent(int number, string text)
        {
            SocketEvents.Enqueue(new SocketEvent { Time = DateTime.Now, Text = "WebSocket " + number + ": " + text });
        }

        // --- Helpers ---

        string Api(string path)
        {
            return baseUrl + "/api" + path;
        }

        static string Find(string text, string pattern)
        {
            var match = Regex.Match(text, pattern);
            return match.Success ? match.Groups[1].Value : "";
        }

        static HttpContent MakeFile(string name, string text)
        {
            var file = new ByteArrayContent(Encoding.UTF8.GetBytes(text));
            file.Headers.ContentType = new MediaTypeHeaderValue("text/plain");
            var form = new MultipartFormDataContent();
            form.Add(file, "\"file\"", "\"" + name + "\"");
            return form;
        }

        void Fire(Func<Task> action)
        {
            Interlocked.Increment(ref inFlight);
            Task.Run(async () =>
            {
                try { await action().ConfigureAwait(false); }
                finally { Interlocked.Decrement(ref inFlight); }
            });
        }

        async Task<Reply> Measure(string source, string name, int round, Func<Task<Reply>> send, Func<Reply, string> describe)
        {
            var start = DateTime.Now;
            var watch = Stopwatch.StartNew();
            var reply = await send().ConfigureAwait(false);
            var ms = watch.Elapsed.TotalMilliseconds;
            Add(source, name, round, start, reply.Status, ms, reply.Status == 0 ? reply.Error : describe(reply));
            return reply;
        }

        void Add(string source, string name, int round, DateTime start, int status, double ms, string detail)
        {
            Samples.Enqueue(new Sample
            {
                Source = source, Name = name, Round = round, Start = start, Status = status, Ms = ms, Detail = detail
            });
        }

        async Task<Reply> Execute(string method, string url, string token, HttpContent content)
        {
            var reply = new Reply();
            try
            {
                using (var request = new HttpRequestMessage(new HttpMethod(method), url))
                {
                    if (token != null) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                    request.Content = content;
                    using (var response = await http.SendAsync(request).ConfigureAwait(false))
                    {
                        reply.Body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                        reply.Status = (int)response.StatusCode;
                        System.Collections.Generic.IEnumerable<string> values;
                        if (response.Headers.TryGetValues("X-Cache", out values)) reply.Cache = string.Join("", values);
                        if (response.Headers.RetryAfter != null && response.Headers.RetryAfter.Delta.HasValue)
                            reply.RetryAfter = (int)response.Headers.RetryAfter.Delta.Value.TotalSeconds;
                    }
                }
            }
            catch (OperationCanceledException) { reply.Error = "timeout"; }
            // Not the message, which may contain the URL.
            catch (Exception) { reply.Error = "no connection"; }
            return reply;
        }
    }
}
