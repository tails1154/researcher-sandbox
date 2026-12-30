#!/usr/bin/env python3
"""Researcher sandbox harness and browser UI; standard library only."""
import argparse, json, os, re, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = "/home/agent"
COMPOSE = ["docker", "compose", "-f", str(Path(__file__).parent / "docker-compose.yml")]
BASE_URL = "http://127.0.0.1:5933/v1"
MAX_CONTEXT = 12000
LIVE_EVENTS, LIVE_LOCK = [], threading.Lock()

def docker(*args, check=True):
    return subprocess.run(COMPOSE + list(args), text=True, capture_output=True, check=check)

def docker_exec(*args, check=True):
    return subprocess.run(["docker", "exec", *args], text=True, capture_output=True, check=check)

def in_container(command):
    return docker("exec", "-u", "agent", "researcher-agent", "bash", "-lc", command, check=False)

def log(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)

def live_event(event, **data):
    item = {"id": time.time_ns(), "event": event, **data}
    with LIVE_LOCK:
        LIVE_EVENTS.append(item)
        del LIVE_EVENTS[:-1000]
    log(event, **data)

def safe_path(name):
    p = Path(ROOT) / name
    if p != Path(ROOT) and ROOT not in str(p.resolve(strict=False)).split(os.sep)[:3]:
        raise ValueError("path must remain under /home/agent")
    # lexical guard catches ../ before the container exists
    if Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("path must be relative to /home/agent")
    return p

def tool_shell(command, timeout=30):
    r = subprocess.run(COMPOSE + ["exec", "-u", "agent", "researcher-agent", "bash", "-lc", command], text=True, capture_output=True, timeout=max(1, min(int(timeout), 300)))
    return {"returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

def tool_file(kind, path, content=""):
    p = safe_path(path)
    if kind == "create":
        if p.exists(): raise FileExistsError(path)
        in_container("mkdir -p " + str(p.parent) + " && touch " + str(p))
        return "created " + path
    if kind == "write":
        # stdin avoids shell interpolation and works for arbitrary text.
        payload = content.encode()
        proc = subprocess.run(COMPOSE + ["exec", "-T", "-u", "agent", "-i", "researcher-agent", "python3", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.stdin.read());", str(p)], input=payload, capture_output=True)
        if proc.returncode: raise RuntimeError(proc.stderr.decode())
        return "wrote " + path
    if kind == "patch":
        old, new = content.split("\n---REPLACE---\n", 1)
        text = in_container("cat " + str(p)).stdout
        if old not in text: raise ValueError("patch target not found")
        return tool_file("write", path, text.replace(old, new, 1))
    if kind == "delete":
        if not p.exists(): return "already absent " + path
        in_container("mv " + str(p) + " /home/agent/.trash/" + p.name)
        return "moved to .trash " + path

def web_search(q):
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q)
    req = urllib.request.Request(url, headers={"User-Agent": "Researcher/1.0"})
    return urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")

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
        subprocess.run(COMPOSE + ["exec", "-T", "-u", "agent", "-i", "researcher-agent", "python3", "-c", "import pathlib,sys; pathlib.Path('/home/agent/tool-log.jsonl').open('a').write(sys.stdin.read())"], input=payload.encode(), capture_output=True, check=False)
    except Exception:
        pass

def call_llama(messages):
    body = json.dumps({"model":"local","messages":messages,"tools":TOOLS,"tool_choice":"auto","temperature":0.7}).encode()
    req = urllib.request.Request(BASE_URL.rstrip("/")+"/chat/completions", body, {"Content-Type":"application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=180).read())

def run_session(max_steps=24, on_event=log, initial_prompt=""):
    journal = ""
    try: journal = in_container("cat /home/agent/journal.md").stdout
    except Exception as e: journal = "(journal unavailable: %s)" % e
    messages = [{"role":"system","content":SYSTEM}, {"role":"user","content":f"Begin a new session. Here is your journal:\n{journal[-6000:]}\nYou have {max_steps} tool steps. Explore freely and reserve the last 3 steps to journal.\nOptional note from Researcher: {initial_prompt}"}]
    seen = {}
    for step in range(max_steps):
        if len(json.dumps(messages)) > MAX_CONTEXT:
            messages = messages[:1] + [{"role":"system","content":"Older context was summarized. Continue from the journal and current state."}] + messages[-6:]
        res = call_llama(messages); msg = res["choices"][0]["message"]; messages.append(msg)
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or msg.get("thinking") or ""
        on_event("assistant", step=step+1, content=msg.get("content", ""), reasoning=reasoning, remaining=max_steps-step-1)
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

HTML = '''<!doctype html><meta name="viewport" content="width=device-width"><title>Researcher sandbox</title><style>body{font:16px system-ui;max-width:1000px;margin:2em auto;background:#f4f4f4}#log{white-space:pre-wrap;background:#111;color:#eee;padding:1em;min-height:60vh;overflow:auto}.reasoning{color:#9cdcfe}.tool{color:#dcdcaa}.assistant{color:#d4d4d4}textarea{width:100%;height:4em}button{padding:.7em 1em}</style><h1>Researcher</h1><p>Local autonomous sandbox · <span id="status">idle</span></p><div id="log"></div><textarea id="q" placeholder="Send an optional thought to Researcher"></textarea><button onclick="go()">Start / continue</button><script>let cursor=0;function add(x){let d=document.createElement('div');d.className=x.event;if(x.event==='assistant'){if(x.reasoning){let r=document.createElement('div');r.className='reasoning';r.textContent='[reasoning]\n'+x.reasoning;d.append(r)}if(x.content){let c=document.createElement('div');c.textContent=x.content;d.append(c)}d.textContent=d.textContent||'[assistant step '+x.step+']'}else{d.textContent='['+x.event+'] '+(x.tool||x.message||JSON.stringify(x.result||x))}document.getElementById('log').append(d);d.scrollIntoView(false)}async function poll(){let r=await fetch('/events?since='+cursor);let xs=await r.json();for(let x of xs){cursor=Math.max(cursor,x.id);add(x)}document.getElementById('status').textContent=xs.length?'running':'waiting';setTimeout(poll,400)}async function go(){let q=document.getElementById('q').value;add({event:'researcher',content:q});await fetch('/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prompt:q})})}poll();</script>'''
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/events"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            since = int(query.get("since", [0])[0])
            with LIVE_LOCK: events = [x for x in LIVE_EVENTS if x["id"] > since]
            out = json.dumps(events, ensure_ascii=False).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(out); return
        self.send_response(200); self.send_header("Content-Type","text/html"); self.end_headers(); self.wfile.write(HTML.encode())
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
    if a.autostart or a.test: docker("up","-d","--build")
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
