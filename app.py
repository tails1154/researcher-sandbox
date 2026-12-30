#!/usr/bin/env python3
"""Researcher sandbox harness and browser UI; standard library only."""
import argparse, base64, hashlib, json, os, re, shutil, socket, struct, subprocess, sys, threading, time, urllib.parse, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = "/home/agent"
COMPOSE = ["docker", "compose", "-f", str(Path(__file__).parent / "docker-compose.yml")]
BASE_URL = "http://127.0.0.1:5933/v1"
SEARCH_URL = "https://puri.li/api/search"
MAX_CONTEXT = 12000
LIVE_EVENTS, LIVE_LOCK = [], threading.Lock()
WS_CLIENTS, WS_LOCK = set(), threading.Lock()

def docker(*args, check=True):
    return subprocess.run(COMPOSE + list(args), text=True, capture_output=True, check=check)

def docker_exec(*args, check=True, timeout=None):
    return subprocess.run(["docker", "exec", *args], text=True, capture_output=True, check=check, timeout=timeout)

def in_container(command):
    return docker_exec("-u", "agent", "researcher-agent", "bash", "-lc", command, check=False)

def log(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)

def live_event(event, **data):
    item = {"id": time.time_ns(), "event": event, **data}
    with LIVE_LOCK:
        LIVE_EVENTS.append(item)
        del LIVE_EVENTS[:-1000]
    frame = websocket_frame(json.dumps(item, ensure_ascii=False))
    with WS_LOCK:
        dead = []
        for client in WS_CLIENTS:
            try: client.sendall(frame)
            except OSError: dead.append(client)
        for client in dead: WS_CLIENTS.discard(client)
    log(event, **data)

def websocket_frame(text):
    payload = text.encode("utf-8")
    size = len(payload)
    if size < 126: header = bytes([0x81, size])
    elif size < 65536: header = bytes([0x81, 126]) + struct.pack("!H", size)
    else: header = bytes([0x81, 127]) + struct.pack("!Q", size)
    return header + payload

def safe_path(name):
    p = Path(ROOT) / name
    try:
        p.resolve(strict=False).relative_to(Path(ROOT))
    except ValueError:
        raise ValueError("path must be relative to /home/agent")
    return p

def tool_shell(command, timeout=30):
    r = docker_exec("-u", "agent", "researcher-agent", "bash", "-lc", command, check=False, timeout=max(1, min(int(timeout), 300)))
    return {"returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

def tool_file(kind, path, content=""):
    p = safe_path(path)
    if kind == "create":
        if docker_exec("-u", "agent", "researcher-agent", "test", "-e", str(p), check=False).returncode == 0: raise FileExistsError(path)
        r = docker_exec("-u", "agent", "researcher-agent", "mkdir", "-p", str(p.parent), check=False)
        if r.returncode: raise RuntimeError(r.stderr)
        r = docker_exec("-u", "agent", "researcher-agent", "touch", str(p), check=False)
        if r.returncode: raise RuntimeError(r.stderr)
        return "created " + path
    if kind == "write":
        # stdin avoids shell interpolation and works for arbitrary text.
        payload = content.encode()
        proc = subprocess.run(["docker", "exec", "-i", "-u", "agent", "researcher-agent", "python3", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.stdin.read());", str(p)], input=payload, capture_output=True)
        if proc.returncode: raise RuntimeError(proc.stderr.decode())
        return "wrote " + path
    if kind == "patch":
        old, new = content.split("\n---REPLACE---\n", 1)
        text = in_container("cat " + str(p)).stdout
        if old not in text: raise ValueError("patch target not found")
        return tool_file("write", path, text.replace(old, new, 1))
    if kind == "delete":
        if docker_exec("-u", "agent", "researcher-agent", "test", "-e", str(p), check=False).returncode != 0: return "already absent " + path
        r = docker_exec("-u", "agent", "researcher-agent", "mv", str(p), "/home/agent/.trash/" + p.name, check=False)
        if r.returncode: raise RuntimeError(r.stderr)
        return "moved to .trash " + path

def browse_files(path=""):
    p = safe_path(path)
    code = """import json,pathlib,sys
p=pathlib.Path(sys.argv[1])
if not p.exists(): raise SystemExit('not found')
if p.is_dir():
 print(json.dumps({'path':str(p.relative_to('/home/agent')) if p != pathlib.Path('/home/agent') else '', 'directory':True, 'entries':[{'name':x.name,'directory':x.is_dir(),'size':x.stat().st_size if x.is_file() else None} for x in sorted(p.iterdir(), key=lambda x:(not x.is_dir(),x.name.lower()))]}))
else:
 print(json.dumps({'path':str(p.relative_to('/home/agent')),'directory':False,'content':p.read_text(errors='replace')}))
"""
    r = docker_exec("-u", "agent", "researcher-agent", "python3", "-c", code, str(p), check=False)
    if r.returncode: raise RuntimeError(r.stderr.strip() or "unable to browse files")
    return json.loads(r.stdout)

def web_search(q):
    url = SEARCH_URL + "?" + urllib.parse.urlencode({"q": q, "page": 1})
    req = urllib.request.Request(url, headers={"User-Agent": "Researcher/1.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace"))
    results = data.get("results", [])
    if not results: return "No results from the keyless Purili search provider."
    lines = ["Search provider: Purili (keyless public index)"]
    for i, result in enumerate(results, 1):
        lines.append(f"[{i}] {result.get('title', '')}\n{result.get('url', '')}\n{result.get('description', '')}")
    return "\n\n".join(lines)

def wikipedia(title):
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"))
    return urllib.request.urlopen(url, timeout=20).read().decode("utf-8", "replace")

TOOLS = [
 {"type":"function","function":{"name":"shell","description":"Run a command inside your Debian container. The harness enforces the timeout.","parameters":{"type":"object","properties":{"command":{"type":"string"},"timeout":{"type":"integer","minimum":1,"maximum":300}},"required":["command"]}}},
 {"type":"function","function":{"name":"web_search","description":"Search the web through the harness.","parameters":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}}},
 {"type":"function","function":{"name":"wikipedia","description":"Read a Wikipedia summary through the harness.","parameters":{"type":"object","properties":{"title":{"type":"string"}},"required":["title"]}}},
 {"type":"function","function":{"name":"install_package","description":"Start installing one validated Debian package as root. Returns immediately with a job_id; use poll(job_id).","parameters":{"type":"object","properties":{"name":{"type":"string","pattern":"^[a-z0-9][a-z0-9+.-]*$"}},"required":["name"]}}},
 {"type":"function","function":{"name":"poll","description":"Poll a background job returned by install_package.","parameters":{"type":"object","properties":{"job_id":{"type":"string"}},"required":["job_id"]}}},
]
for n, d in [("create_file","Create an empty file under /home/agent"),("write_file","Write complete text to a file under /home/agent"),("patch_file","Replace one exact block in a file; content is OLD\\n---REPLACE---\\nNEW"),("delete_file","Move a file under /home/agent to .trash")]:
    TOOLS.append({"type":"function","function":{"name":n,"description":d,"parameters":{"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path"] if n in ("create_file","delete_file") else ["path","content"]}}})

SYSTEM = """You are Researcher, a local autonomous agent in your own Debian container. There is no assigned task: follow your own taste and curiosity. You may dislike, abandon, and scrap work. You have a compiler, Python, git, a persistent /home/agent, and harness tools. The harness tells you the remaining step budget. Run programs and tests before claiming they work. You must keep /home/agent/journal.md up to date with what you did, what you learned, and what you want to do next; reserve the final steps for writing it. Do not claim a tool action succeeded without inspecting its result. The human interacting with you is Researcher."""

JOBS, JOBS_LOCK = {}, threading.Lock()

def start_install(name):
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK: JOBS[job_id] = {"status": "started", "package": name}
    def worker():
        with JOBS_LOCK: JOBS[job_id]["status"] = "running"
        try:
            upd = docker_exec("-u", "root", "researcher-agent", "apt-get", "update", "-qq", check=False)
            ins = docker_exec("-u", "root", "researcher-agent", "apt-get", "install", "-y", name, check=False)
            with JOBS_LOCK: JOBS[job_id].update(status="succeeded" if upd.returncode == 0 and ins.returncode == 0 else "failed", update_returncode=upd.returncode, install_returncode=ins.returncode, stdout=upd.stdout + ins.stdout, stderr=upd.stderr + ins.stderr)
        except Exception as e:
            with JOBS_LOCK: JOBS[job_id].update(status="failed", error=str(e))
    threading.Thread(target=worker, name="apt-" + job_id, daemon=True).start()
    return {"job_id": job_id, "status": "started", "message": "install started; poll this job_id"}

def poll_job(job_id):
    with JOBS_LOCK: return dict(JOBS.get(job_id, {"status": "unknown", "error": "job not found"}))

def persist_tool_log(name, args, result):
    record = json.dumps({"time": time.time(), "tool": name, "args": args, "result": result}, ensure_ascii=False)
    payload = record + "\n"
    try:
        subprocess.run(["docker", "exec", "-i", "-u", "agent", "researcher-agent", "python3", "-c", "import pathlib,sys; pathlib.Path('/home/agent/tool-log.jsonl').open('a').write(sys.stdin.read())"], input=payload.encode(), capture_output=True, check=False)
    except Exception:
        pass

def call_llama(messages, on_delta=None):
    body = json.dumps({"model":"local","messages":messages,"tools":TOOLS,"tool_choice":"auto","temperature":0.7,"stream":True}).encode()
    req = urllib.request.Request(BASE_URL.rstrip("/")+"/chat/completions", body, {"Content-Type":"application/json"})
    response = urllib.request.urlopen(req, timeout=180)
    first = response.readline()
    if not first.startswith(b"data:"):
        result = json.loads(first + response.read())
        result["_streamed"] = False
        return result
    content, reasoning, calls = "", "", {}
    def emit(kind, text):
        if text and on_delta: on_delta(kind, text)
    for raw in [first] + list(response):
        line = raw.decode("utf-8", "replace").strip()
        if not line or not line.startswith("data:"): continue
        payload = line[5:].strip()
        if payload == "[DONE]": break
        try: delta = json.loads(payload)["choices"][0].get("delta", {})
        except (ValueError, KeyError, IndexError): continue
        piece = delta.get("content") or ""
        content += piece; emit("content_delta", piece)
        think = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking") or ""
        reasoning += think; emit("reasoning_delta", think)
        for part in delta.get("tool_calls") or []:
            index = part.get("index", 0); call = calls.setdefault(index, {"id":"", "type":"function", "function":{"name":"", "arguments":""}})
            call["id"] += part.get("id") or ""
            fn = part.get("function") or {}; call["function"]["name"] += fn.get("name") or ""; call["function"]["arguments"] += fn.get("arguments") or ""
    message = {"role":"assistant", "content":content, "reasoning_content":reasoning}
    if calls: message["tool_calls"] = list(calls.values())
    return {"choices":[{"message":message}], "_streamed":True}

def run_session(max_steps=24, on_event=log, initial_prompt=""):
    journal = ""
    try: journal = in_container("cat /home/agent/journal.md").stdout
    except Exception as e: journal = "(journal unavailable: %s)" % e
    messages = [{"role":"system","content":SYSTEM}, {"role":"user","content":f"Begin a new session. Here is your journal:\n{journal[-6000:]}\nYou have {max_steps} tool steps. Explore freely and reserve the last 3 steps to journal.\nOptional note from Researcher: {initial_prompt}"}]
    seen = {}
    for step in range(max_steps):
        if len(json.dumps(messages)) > MAX_CONTEXT:
            messages = messages[:1] + [{"role":"system","content":"Older context was summarized. Continue from the journal and current state."}] + messages[-6:]
        res = call_llama(messages, on_delta=lambda kind, text: on_event(kind, step=step+1, text=text, remaining=max_steps-step-1)); msg = res["choices"][0]["message"]; messages.append(msg)
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or msg.get("thinking") or ""
        on_event("assistant", step=step+1, content=msg.get("content", ""), reasoning=reasoning, streamed=res.get("_streamed", False), remaining=max_steps-step-1)
        calls = msg.get("tool_calls", [])
        if not calls: break
        for call in calls:
            name = call["function"]["name"]; args = json.loads(call["function"].get("arguments") or "{}")
            key = json.dumps([name,args], sort_keys=True); seen[key] = seen.get(key,0)+1
            if seen[key] > 1: on_event("notice", message="Repeated identical action detected", action=name)
            try:
                if name == "shell": out = tool_shell(args["command"], args.get("timeout", 30))
                elif name == "web_search": out = web_search(args["query"])
                elif name == "wikipedia": out = wikipedia(args["title"])
                elif name == "install_package":
                    if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", args["name"]): raise ValueError("invalid package name")
                    out = start_install(args["name"])
                elif name == "poll": out = poll_job(args["job_id"])
                elif name.endswith("_file"): out = tool_file(name[:-5].replace("_file", ""), args["path"], args.get("content", ""))
                else: raise ValueError("unknown tool")
            except Exception as e: out = {"error": type(e).__name__ + ": " + str(e)}
            persist_tool_log(name, args, out)
            on_event("tool", step=step+1, tool=name, args=args, result=out)
            messages.append({"role":"tool","tool_call_id":call["id"],"content":json.dumps(out, ensure_ascii=False)})
    return messages

HTML = '''<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Researcher</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-slate-950 text-slate-100"><main class="mx-auto max-w-7xl p-6">
<div class="mb-6 flex items-end justify-between"><div><p class="mb-1 text-sm uppercase tracking-widest text-sky-400">Local autonomous lab</p><h1 class="text-4xl font-bold">Researcher</h1></div><span id="status" class="rounded-full bg-slate-800 px-3 py-1 text-sm text-slate-400">connecting</span></div>
<nav class="mb-4 flex flex-wrap gap-2"><button class="tab rounded-lg bg-sky-600 px-4 py-2" data-pane="reasoning">Reasoning</button><button class="tab rounded-lg bg-slate-800 px-4 py-2" data-pane="conversation">Conversation</button><button class="tab rounded-lg bg-slate-800 px-4 py-2" data-pane="tools">Recent tool calls</button><button class="tab rounded-lg bg-slate-800 px-4 py-2" data-pane="files">Files</button></nav>
<section id="reasoning" class="pane min-h-[55vh] rounded-xl border border-slate-800 bg-slate-900 p-5 font-mono text-sm leading-6 text-sky-200"></section>
<section id="conversation" class="pane hidden min-h-[55vh] rounded-xl border border-slate-800 bg-slate-900 p-5 whitespace-pre-wrap"></section>
<section id="tools" class="pane hidden min-h-[55vh] rounded-xl border border-slate-800 bg-slate-900 p-5 font-mono text-sm text-amber-200"></section>
<section id="files" class="pane hidden min-h-[55vh] rounded-xl border border-slate-800 bg-slate-900 p-5"><div class="mb-3 flex gap-2"><button class="rounded bg-slate-700 px-3 py-1" onclick="loadFiles('')">Refresh</button><code id="file-path" class="p-1 text-slate-400">/home/agent</code></div><div id="file-list" class="grid gap-2 sm:grid-cols-2 lg:grid-cols-3"></div><pre id="file-content" class="mt-4 max-h-[45vh] overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-4 text-sm text-slate-300"></pre></section>
<div class="mt-4 flex gap-2"><textarea id="q" class="grow rounded-xl border border-slate-800 bg-slate-900 p-3 outline-none focus:border-sky-500" placeholder="Send an optional thought to Researcher"></textarea><button class="rounded-xl bg-emerald-600 px-5 font-medium hover:bg-emerald-500" onclick="go()">Start / continue</button></div></main>
<script>
const panes={reasoning:document.getElementById('reasoning'),conversation:document.getElementById('conversation'),tools:document.getElementById('tools'),files:document.getElementById('files')};
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{document.querySelectorAll('.pane').forEach(p=>p.classList.add('hidden'));panes[b.dataset.pane].classList.remove('hidden');document.querySelectorAll('.tab').forEach(x=>x.className='tab rounded-lg bg-slate-800 px-4 py-2');b.className='tab rounded-lg bg-sky-600 px-4 py-2';if(b.dataset.pane==='files')loadFiles('')});
let lastReasoningStep=0,lastConversationStep=0;
function add(x){if(x.event==='reasoning_delta'){if(x.step!==lastReasoningStep){panes.reasoning.textContent+='\\n\\n── Step '+x.step+' ──\\n';lastReasoningStep=x.step}panes.reasoning.textContent+=x.text}else if(x.event==='content_delta'){if(x.step!==lastConversationStep){panes.conversation.textContent+='\\n\\n── Response '+x.step+' ──\\n';lastConversationStep=x.step}panes.conversation.textContent+=x.text}else if(x.event==='assistant'&&!x.streamed){panes.conversation.textContent+='\\n\\n── Response '+x.step+' ──\\n'+(x.content||'')+'\\n';if(x.reasoning)panes.reasoning.textContent+='\\n\\n── Step '+x.step+' ──\\n'+x.reasoning+'\\n'}else if(x.event==='tool'){panes.tools.textContent+='\\n\\n════════ TOOL CALL · STEP '+x.step+' ════════\\n'+(x.tool||'')+'\\n'+JSON.stringify(x.result||x.args,null,2)+'\\n'}else if(x.event==='notice'){panes.tools.textContent+='\\n\\n⚠ '+(x.message||'')+'\\n'}Object.values(panes).forEach(p=>p.scrollTop=p.scrollHeight)}
function connect(){let ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');ws.onopen=()=>document.getElementById('status').textContent='streaming live';ws.onmessage=e=>add(JSON.parse(e.data));ws.onclose=()=>{document.getElementById('status').textContent='reconnecting';setTimeout(connect,1000)}}
async function loadFiles(path){let r=await fetch('/fs?path='+encodeURIComponent(path));let x=await r.json();document.getElementById('file-path').textContent='/home/agent/'+x.path;let list=document.getElementById('file-list');list.textContent='';document.getElementById('file-content').textContent=x.directory?'':'loading';if(!x.directory){document.getElementById('file-content').textContent=x.content;return}for(let e of x.entries){let b=document.createElement('button');b.className='rounded-lg border border-slate-800 bg-slate-950 p-3 text-left hover:border-sky-500';b.textContent=(e.directory?'📁 ':'📄 ')+e.name;b.onclick=()=>loadFiles(x.path?x.path+'/'+e.name:e.name);list.append(b)}}
function go(){let q=document.getElementById('q').value;panes.conversation.textContent+='\\nResearcher: '+q+'\\n';fetch('/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prompt:q})})}connect();loadFiles('');
</script></body></html>'''
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/ws":
            key = self.headers.get("Sec-WebSocket-Key")
            if not key:
                self.send_error(400, "WebSocket key required"); return
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade"); self.send_header("Sec-WebSocket-Accept", accept); self.end_headers()
            with WS_LOCK: WS_CLIENTS.add(self.connection)
            self.connection.settimeout(1)
            try:
                while True:
                    try:
                        header = self.connection.recv(2)
                        if not header: break
                        length = header[1] & 0x7f
                        if length == 126: length = struct.unpack("!H", self.connection.recv(2))[0]
                        elif length == 127: length = struct.unpack("!Q", self.connection.recv(8))[0]
                        if header[1] & 0x80: self.connection.recv(4)
                        if length: self.connection.recv(length)
                    except socket.timeout: continue
            except OSError: pass
            finally:
                with WS_LOCK: WS_CLIENTS.discard(self.connection)
            return
        if self.path.startswith("/events"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            since = int(query.get("since", [0])[0])
            with LIVE_LOCK: events = [x for x in LIVE_EVENTS if x["id"] > since]
            out = json.dumps(events, ensure_ascii=False).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(out); return
        if self.path.startswith("/fs"):
            try:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                result = browse_files(query.get("path", [""])[0])
                out = json.dumps(result, ensure_ascii=False).encode(); self.send_response(200)
            except Exception as e:
                out = json.dumps({"error": str(e)}).encode(); self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(out); return
        self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.end_headers(); self.wfile.write(HTML.encode("utf-8"))
    def do_POST(self):
        if self.path != "/run": self.send_error(404); return
        global BASE_URL
        data=json.loads(self.rfile.read(int(self.headers.get("Content-Length",0))) or b"{}")
        threading.Thread(target=lambda: run_session(on_event=live_event, initial_prompt=data.get("prompt", "")), name="web-session", daemon=True).start()
        out=json.dumps({"started": True}).encode(); self.send_response(202); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(out)

def tests():
    print("== network isolation ==")
    r=in_container("python3 -c 'import urllib.request; print(urllib.request.urlopen(\"http://example.com\",timeout=3).read())'"); print("blocked:", r.returncode != 0)
    print("== install_package ==")
    job = start_install("sl")
    result = job
    for _ in range(60):
        time.sleep(.5); result = poll_job(job["job_id"])
        if result.get("status") in ("succeeded", "failed"): break
    print(json.dumps({"job_id": job["job_id"], "status": result.get("status"), "install_returncode": result.get("install_returncode")}))
    print("== journal persistence ==")
    docker_exec("-u", "agent", "researcher-agent", "sh", "-lc", "printf 'persistence-check\\n' > /home/agent/journal.md", check=True)
    subprocess.run(["docker", "restart", "researcher-agent"], check=True, capture_output=True, text=True)
    persisted = False
    for _ in range(20):
        time.sleep(.5)
        check = subprocess.run(["docker", "exec", "researcher-agent", "cat", "/home/agent/journal.md"], capture_output=True, text=True)
        if "persistence-check" in check.stdout: persisted = True; break
    print(persisted)

def main():
    global BASE_URL
    p=argparse.ArgumentParser(); p.add_argument("--reset",action="store_true"); p.add_argument("--autostart",action="store_true"); p.add_argument("--webui",action="store_true"); p.add_argument("--test",action="store_true"); p.add_argument("--steps",type=int,default=24); p.add_argument("--llama",default=os.environ.get("LLAMA_BASE_URL",BASE_URL)); a=p.parse_args(); BASE_URL=a.llama
    if a.reset: docker("down","-v");
    if a.autostart or a.webui or a.test: docker("up","-d","--build")
    if a.test: tests(); return
    def forever():
        while True:
            try: run_session(a.steps, on_event=live_event)
            except Exception as e: log("session_error", error=str(e))
            time.sleep(1)
    if a.webui:
        if a.autostart: threading.Thread(target=forever, daemon=True).start()
        print("Web UI listening on http://0.0.0.0:6205", flush=True)
        ThreadingHTTPServer(("0.0.0.0",6205),Handler).serve_forever()
    elif a.autostart: forever()
    else: p.error("choose --autostart, --webui, or --test")
if __name__ == "__main__": main()
