"""Claude Code 세션 모니터 — ~/.claude/projects 의 대화 기록(jsonl)을 읽어 보여줌.
실행: python claude_monitor.py  →  http://localhost:8787
이 파일이나 monitor.html 을 고치면 서버와 열려 있는 화면이 알아서 새 버전으로 바뀜.
"""
from collections import Counter, defaultdict
import json, os, re, subprocess, sys, threading, time, urllib.error, urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path.home() / ".claude" / "projects"
PORT = 8787
VERSION = "1.8.0"  # 릴리스할 때 CHANGELOG.md 와 함께 올림
DAILY = HERE / "daily.json"  # 날짜별 토큰 합계. Claude Code가 30일 지난 기록을 지워도 여기엔 남음
PREFS = HERE / "prefs.json"  # 별명·색·책상 자리·확인 상태·결재 내역 (모든 창이 같은 값을 봄)
CRED = Path.home() / ".claude" / ".credentials.json"
RATES = HERE / "rate_limits.json"  # Claude Code 상태줄이 넘겨준 5시간·주간 한도 (--statusline)
TAIL_BYTES = 512 * 1024  # 현재 상태는 꼬리만 읽음(파일이 수백 MB). 제목·토큰은 아래 scan()이 전체를 이어 읽음
APPS = {"claude-desktop": "데스크톱 앱", "claude-vscode": "VS Code", "cli": "터미널"}
KEYS = ("description", "file_path", "command", "pattern", "url", "path", "query", "prompt")
WEIGHT = (1, 1.25, 0.1, 5)  # 입력 · 캐시 쓰기 · 캐시 읽기 · 출력의 API 요금 비율. 한도도 대체로 이 비율로 닳음
USAGE = re.compile(rb'"id":"(msg_[^"]+)".*?"usage":\{"input_tokens":(\d+),"cache_creation_input_tokens":(\d+),"cache_read_input_tokens":(\d+),"output_tokens":(\d+)')
STAMP = re.compile(rb'"timestamp":"([^"]+)"')
BGSTART = re.compile(rb'"Command running in background with ID: (\w+)')
BGDONE = re.compile(rb'<task-id>(\w+)</task-id>')
BGSTOP = re.compile(rb'"name":"(?:TaskStop|KillShell|KillBash)","input":\{"(?:task_id|shell_id)":"(\w+)"')
WAITING = re.compile(r"기다리|끝나면|끝나는 대로|완료되면|마치면|되면 (?:바로|이어|계속|알려)|알림이 오면|wait(?:ing)? for|once .{0,60}(?:finish|complete|done)|when .{0,60}(?:finish|complete)", re.I)
PERM = re.compile(rb'"permissionMode":"([A-Za-z]+)"')
CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
MODEL = re.compile(rb'"model":"(claude-[^"]+)"')
START = str(int(time.time()))
_cache, _scan, _lock, _flock = {}, {}, threading.Lock(), defaultdict(threading.Lock)


# ── 저장값 ─────────────────────────────────────────────
def _load_prefs():
    try:
        d = json.loads(PREFS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    for k, v in (("names", {}), ("colors", {}), ("projects", {}), ("pnames", {}), ("slots", {}), ("pins", []), ("ack", {}), ("hist", []), ("gone", {})):
        d.setdefault(k, v)
    return d


prefs = _load_prefs()


def save_prefs():
    tmp = PREFS.with_suffix(".tmp")  # 쓰다 꺼져도 파일이 깨지지 않게 임시 파일에 쓰고 바꿔치기
    tmp.write_text(json.dumps(prefs, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PREFS)


# ── 대화 기록 읽기 ─────────────────────────────────────
def scan(f):
    with _flock[f]:  # 화면 요청과 날짜별 집계가 같은 파일을 동시에 읽지 않게
        return _scan_file(f)


def _scan_file(f):
    """파일을 처음부터 이어 읽으며(새로 붙은 줄만) 날짜별 토큰 [입력, 캐시쓰기, 캐시읽기, 출력]과 세션 제목을 모음."""
    size = f.stat().st_size
    st = _scan.get(f)
    if st is None or size < st["off"]:
        st = _scan[f] = {"off": 0, "days": {}, "seen": set(), "title": "", "ctitle": "", "cwds": Counter(), "perm": "", "bgt": {}, "parent": "",
                                "model": "", "compacts": 0, "cpre": {}, "recaps": [], "m5": {}}
    if size == st["off"]:
        return st
    with open(f, "rb") as fh:
        fh.seek(st["off"])
        while True:
            ln = fh.readline()
            if not ln.endswith(b"\n"):  # 아직 쓰는 중인 마지막 줄은 다음에
                break
            st["off"] += len(ln)
            if b"running in background with ID" in ln and (m := BGSTART.search(ln)) and (ts := STAMP.search(ln)):
                st["bgt"][m.group(1)] = datetime.fromisoformat(ts.group(1).decode().replace("Z", "+00:00")).timestamp()
            if b'"name":"Task' in ln or b'"name":"Kill' in ln:  # 직접 멈춘 작업
                for m in BGSTOP.finditer(ln):
                    st["bgt"].pop(m.group(1), None)
            if b"task-notification" in ln:  # 백그라운드 작업이 끝났다는 알림 → 대기 목록에서 뺌
                for m in BGDONE.finditer(ln):
                    st["bgt"].pop(m.group(1), None)
            if not st["parent"] and b'"derived-from"' in ln:  # 다른 세션이 띄운 세션이면 첫 줄에 부모 세션 id가 있음
                try:
                    src = json.loads(ln).get("sessions") or []
                    st["parent"] = next((x.get("id", "") for x in src if x.get("type") == "claude_code_session"), "")
                except (ValueError, AttributeError):
                    pass
            if b'"permissionMode":"' in ln and (m := PERM.search(ln)):  # 권한 모드는 가끔만 기록돼 꼬리에 없을 수 있음
                st["perm"] = m.group(1).decode()
            if b'"cwd":"' in ln and (c := CWD.search(ln)):
                st["cwds"][json.loads(b'"' + c.group(1) + b'"')] += 1
            if b'"compact_boundary"' in ln:  # 대화가 꽉 차서 앞부분을 요약함. 자동 요약 직전 크기 = 그 모델의 한계
                try:
                    meta = json.loads(ln).get("compactMetadata") or {}
                except ValueError:
                    meta = {}
                st["compacts"] += 1
                if meta.get("trigger") == "auto" and st["model"]:
                    st["cpre"][st["model"]] = max(st["cpre"].get(st["model"], 0), int(meta.get("preTokens") or 0))
            if b'wrap_up"' in ln and b'"recap"' in ln:  # 데스크톱 앱 세션이 일을 마치며 남긴 요약 → 업무 일지
                try:
                    e = json.loads(ln)
                    for b in (e.get("message") or {}).get("content") or []:
                        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name", "").endswith("wrap_up") and (b.get("input") or {}).get("recap"):
                            t = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
                            st["recaps"].append((t, str(b["input"]["recap"])[:500]))
                except (ValueError, KeyError, AttributeError, TypeError):
                    pass
            if b'"custom-title"' in ln or b'"ai-title"' in ln:
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                if e.get("type") == "custom-title":
                    st["ctitle"] = e.get("customTitle", "")
                elif e.get("type") == "ai-title":
                    st["title"] = e.get("aiTitle", "")
                continue
            if b'"usage"' not in ln or b'"type":"assistant"' not in ln:
                continue
            m, t = USAGE.search(ln), STAMP.search(ln)
            if not m or not t or m.group(1) in st["seen"]:
                continue
            st["seen"].add(m.group(1))
            if mm := MODEL.search(ln):
                st["model"] = mm.group(1).decode()
            when = datetime.fromisoformat(t.group(1).decode().replace("Z", "+00:00"))
            if (k := int(when.timestamp() // 300)) > time.time() // 300 - 121:  # 최근 10시간만(이번 · 지난 5시간 창) 5분 칸으로: 요금 비율로 가중한 사용량
                st["m5"][k] = st["m5"].get(k, 0) + sum(int(m.group(i + 2)) * w for i, w in enumerate(WEIGHT))
            day = when.astimezone().date().isoformat()
            d = st["days"].setdefault(day, [0, 0, 0, 0])
            for i in range(4):
                d[i] += int(m.group(i + 2))
    return st


def project(p, cwds, cur):
    """세션의 프로젝트 폴더 이름. 시작 폴더(기록 폴더 이름 = 그 경로를 '-'로 바꾼 것)를 찾고,
    세션이 주로 그 아래 하위 폴더 하나에서 일했다면 그 하위 폴더를 프로젝트로 봄 (예: Vive Coding → quest-town)."""
    enc = p.parent.name.lower()
    root = next((c for c in cwds if re.sub(r"[^A-Za-z0-9]", "-", c).lower() == enc), None)
    if not root:
        return (Path(cur).name if cur else p.parent.name), cur
    votes, base = Counter(), root.rstrip("\\/").lower() + os.sep
    for c, n in cwds.items():
        votes[c[len(base):].split(os.sep)[0] if c.lower().startswith(base) else ""] += n
    top = votes.most_common(1)[0][0]
    return top or Path(root).name, root


def summarize(inp):
    if not isinstance(inp, dict):
        return ""
    for k in KEYS:
        if isinstance(inp.get(k), str):
            return inp[k]
    return next((v for v in inp.values() if isinstance(v, str)), "")


def read_session(p, st):
    """끝부분만 읽어 지금 상태를 봄. 끝에 큰 기록(api-request-blob 등)만 있어 대화가 안 보이면 4배씩 더 읽음
    (안 그러면 그 직원이 목록에서 잠깐 사라졌다 나타남)."""
    size = TAIL_BYTES
    while True:
        s = _read_tail(p, st, size)
        if s["last"] is not None or size >= st.st_size or size >= 64 << 20:
            return s
        size *= 4


ACTION_KO = {"commit": "커밋", "create_pr": "PR 만들기", "merge": "머지", "fix_ci": "CI 고치기", "address_comments": "리뷰 반영",
             "resolve_conflicts": "충돌 해결", "verify": "확인하기", "archive": "보관", "new_session": "새 세션"}


def asked(name, inp, cur):
    """사장님께 묻는 선택지: 데스크톱 앱의 다음 단계 상자(wrap_up) 또는 질문 창(AskUserQuestion)."""
    n = name.split("__")[-1]
    if n == "wrap_up":
        acts = inp.get("actions") if isinstance(inp.get("actions"), list) else []
        opts = [str(a.get("label") or ACTION_KO.get(a.get("action"), a.get("action") or ""))[:40] for a in acts if isinstance(a, dict)]
        return {"src": "box", "q": str(inp["ask"])[:200], "opts": [o for o in opts if o]} if inp.get("ask") else None
    if n == "AskUserQuestion":
        qs = [q for q in inp.get("questions") or [] if isinstance(q, dict)]
        if qs:
            return {"src": "q", "q": str(qs[0].get("question", ""))[:200] + (f" 외 {len(qs) - 1}개" if len(qs) > 1 else ""),
                    "opts": [str(o.get("label", ""))[:40] for o in qs[0].get("options") or [] if isinstance(o, dict)]}
    return cur


def _read_tail(p, st, size):
    with open(p, "rb") as f:
        f.seek(max(0, st.st_size - size))
        lines = f.read().decode("utf-8", "replace").splitlines()[1:]  # 첫 줄은 잘렸을 수 있음
    s = {"id": p.stem, "title": "", "prompt": "", "cwd": "", "branch": "", "app": "", "actions": [], "said": "", "last": None, "stamps": [], "tools": [], "perm": "", "bg": False, "ask": None,
         "model": "", "effort": "", "ctx": 0, "res": []}
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        t = e.get("type")
        if t == "last-prompt":
            s["prompt"] = e.get("lastPrompt", "")
        if t not in ("user", "assistant") or e.get("isSidechain"):
            continue
        s["cwd"], s["branch"] = e.get("cwd", s["cwd"]), e.get("gitBranch", s["branch"])
        s["app"] = APPS.get(e.get("entrypoint"), e.get("entrypoint") or "CLI")
        s["perm"] = e.get("permissionMode") or s["perm"]
        msg = e.get("message") or {}
        content = msg.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
        kinds = {b.get("type") for b in blocks if isinstance(b, dict)}
        if t == "assistant":
            if str(msg.get("model", "")).startswith("claude"):
                s["model"] = msg["model"]
            s["effort"] = e.get("effort") or s["effort"]
            if u := msg.get("usage"):  # 이번 요청에 들어간 대화 전체 크기
                s["ctx"] = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            for b in blocks:
                if b.get("type") == "tool_use":
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    s["ask"] = asked(b.get("name", ""), inp, s["ask"])
                    nm = b.get("name", "").split("__")[-1]
                    if nm in DELEGATE or (inp.get("run_in_background") and nm not in ("Bash", "PowerShell")):
                        s["bg"] = True  # 이번 턴에 다른 세션·하위 에이전트에 일을 맡김 (백그라운드 명령은 아래 bgt로 따로 판단)
                    s["actions"].append({"tool": b.get("name", ""), "what": summarize(b.get("input"))[:200], "ts": e.get("timestamp")})
                    s["stamps"].append(e.get("timestamp"))
                elif b.get("type") == "text" and b.get("text", "").strip():
                    s["said"] = b["text"].strip()[:1500]
            s["last"] = "tool" if "tool_use" in kinds else ("done" if msg.get("stop_reason") == "end_turn" else "think")
            s["tools"] = [b.get("name", "") for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
        elif "tool_result" in kinds:
            s["last"] = "think"
            s["res"] += [bool(b.get("is_error")) for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            if s["ask"] and s["ask"]["src"] == "q":  # 질문 창에 답함
                s["ask"] = None
        elif kinds & {"text", "image"}:
            s["last"], s["bg"], s["ask"] = "think", False, None  # 사용자(또는 맡긴 일의 결과 알림)가 방금 말함 → 새 턴
    s["actions"], s["stamps"], s["res"] = s["actions"][-10:][::-1], s["stamps"][-400:], s["res"][-6:]
    return s


NOASK = {"Read", "Grep", "Glob", "LS", "TodoWrite", "Task", "Agent", "WebSearch", "ToolSearch", "Skill", "TaskOutput",
         "TaskStop", "Monitor", "NotebookRead", "ReadMcpResourceTool", "ListMcpResourcesTool"}  # 승인 창이 안 뜨는 도구
ASK = {"AskUserQuestion", "ExitPlanMode"}  # 항상 사장 답을 기다리는 도구 (질문, 계획 승인)
EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
DELEGATE = {"SendMessage", "start_session", "send_message", "Monitor", "ScheduleWakeup"}  # 일을 맡기고 결과를 기다리는 도구


def may_ask(tools, perm):
    """지금 도는 도구가 승인 창을 띄웠을 수 있나. 자동/전체허용 모드거나 승인 없는 도구면 그냥 오래 걸리는 작업."""
    if perm in ("bypassPermissions", "auto", "dontAsk"):
        return False
    return any(t not in NOASK and not (perm == "acceptEdits" and t in EDITS) for t in tools)


def status(last, age, tools=(), perm="", bg=False):
    if last == "done" and bg and age < 3 * 3600:  # 다른 세션·백그라운드에 맡긴 일 결과를 기다리는 중 (쉬는 게 아님)
        return "run", "맡긴 일 기다리는 중"
    if last == "tool" and ASK & set(tools):
        return "block", "질문·계획 승인 대기"
    if last == "done":  # 끝낸 직원은 사장이 확인할 때까지 손 들고 기다림 (시간 지나도 휴게실로 안 감)
        return "wait", "답변 완료 · 입력 대기"
    if age > 1800:
        return "idle", "쉬는 중"
    if last == "tool" and age > 45:
        if may_ask(tools, perm):
            return "block", "승인 대기 중일 수 있음"
        return "run", "긴 작업 중"
    return "run", "작업 중"


def parent_folder(folder, root, pid, byid=None):
    """부모 세션이 띄운 세션은, 자기 프로젝트가 상위 폴더 그 자체(특정 프로젝트 아님)일 때 부모의 프로젝트로."""
    if not pid or not root or folder != Path(root).name:
        return folder
    if byid and pid in byid:
        pf, pr = byid[pid]["folder"], byid[pid]["root"]
    elif f := next(ROOT.glob(f"*/{pid}.jsonl"), None):
        pf, pr = project(f, scan(f)["cwds"], None)
    else:
        return folder
    return pf if pr == root else folder


def compact_at(s):
    """이 세션이 자동 요약될 대화 크기(추정). 세션마다 한도(약 37만 / 100만+)가 달라서
    그 세션이 요약된 적 있으면 그 값, 없으면 같은 모델 세션들이 요약된 크기 중 지금보다 큰 쪽의 낮은 값. 모르면 0."""
    p = next(ROOT.glob(f"*/{s['id']}.jsonl"), None)
    own = _scan[p]["cpre"].get(s["model"], 0) if p in _scan else 0
    if own > s["ctx"]:
        return own
    vals = sorted(x["cpre"][s["model"]] for x in list(_scan.values()) if x["cpre"].get(s["model"], 0) > s["ctx"])
    return vals[len(vals) // 4] if vals else 0


def worklog(days):
    """업무 일지: 최근 며칠 동안 세션들이 일을 마치며 남긴 요약, 최신순."""
    now, out = time.time(), []
    for p in ROOT.glob("*/*.jsonl"):
        if now - p.stat().st_mtime > days * 86400:
            continue
        st = scan(p)
        recs = [r for r in st["recaps"] if now - r[0] < days * 86400]
        if not recs:
            continue
        folder, root = project(p, st["cwds"], None)
        folder = parent_folder(folder, root, st["parent"] if st["parent"] != p.stem else "")
        out += [{"t": t, "id": p.stem, "folder": folder, "title": st["ctitle"] or st["title"], "text": x} for t, x in recs]
    return sorted(out, key=lambda r: -r["t"])[:400]


def sessions(hours):
    now, out, today = time.time(), [], datetime.now().date().isoformat()
    for p in ROOT.glob("*/*.jsonl"):
        st = p.stat()
        if now - st.st_mtime > hours * 3600:
            continue
        key = (st.st_mtime, st.st_size)
        if _cache.get(p, (None,))[0] != key:
            _cache[p] = (key, read_session(p, st))
        s = dict(_cache[p][1])
        if s["last"] is None:
            continue
        main = scan(p)
        parts = [main] + [scan(f) for f in p.parent.glob(p.stem + "/subagents/*.jsonl")]
        s["usage"] = [sum(x["days"].get(today, [0] * 4)[i] for x in parts) for i in range(4)]
        k5 = int(now // 300)
        for x in parts:  # 지난 칸은 버림
            for k in [k for k in list(x["m5"]) if k <= k5 - 121]:  # list(): 다른 요청이 동시에 칸을 더해도 안전
                x["m5"].pop(k, None)
        s["use5"] = [round(sum(x["m5"].get(k, 0) for x in parts)) for k in range(k5 - 119, k5 + 1)]  # 최근 10시간, 5분 칸 120개 (마지막 칸 = 지금)
        s["title"] = main["ctitle"] or main["title"]
        s["perm"] = s["perm"] or main["perm"]
        # 백그라운드 작업이 아직 안 끝났고 + 마지막 답이 "끝나면 이어 갈게요"류일 때만 기다리는 중으로 봄
        # (개발 서버처럼 계속 켜 두는 작업은 끝 알림이 영영 안 오므로 작업만 보고 판단하면 안 됨)
        s["bg"] = s["bg"] or (any(now - ts < 6 * 3600 for ts in main["bgt"].values()) and bool(WAITING.search(s["said"][-400:])))
        s["folder"], s["root"] = project(p, main["cwds"], s["cwd"])
        s["parent"] = main["parent"] if main["parent"] != s["id"] else ""  # 이어 쓴(요약 후 계속) 세션은 자기 자신을 가리킴
        s["age"], s["mtime"] = now - st.st_mtime, st.st_mtime
        s["bg"] = s["bg"] and not s["ask"]  # 선택지를 내고 끝냈으면 맡긴 일이 아니라 사장 답을 기다리는 중
        s["state"], s["label"] = status(s["last"], s["age"], s["tools"], s["perm"], s["bg"])
        s["compacts"] = main["compacts"]
        fails = sum(s.pop("res"))
        s["stuck"] = ("" if s["state"] not in ("run", "block") else f"도구가 계속 실패해요 · 최근 6번 중 {fails}번" if fails >= 3
                      else f"{int(s['age'] // 60)}분째 소식이 없어요" if s["state"] == "run" and s["last"] == "tool" and s["age"] > 900 and not s["bg"] else "")
        out.append(s)
    # 부모 세션이 띄운 세션은, 자기 프로젝트가 상위 폴더 그 자체(특정 프로젝트 아님)일 때 부모의 프로젝트 책상에 앉힘
    # 예: [YT-RB](quest-town)가 띄운 "녹화 합성 업로드"가 Vive Coding 폴더에서 시작해도 YT-RB 팀으로
    byid = {s["id"]: s for s in out}
    for s in out:
        s["folder"] = parent_folder(s["folder"], s["root"], s["parent"], byid)
        s["cmax"] = compact_at(s)
    with _lock:
        changed = False
        # 퇴근시킨 직원: 화면에서 뺌. 그 세션을 다시 쓰면(기록 파일이 바뀌면) 저절로 다시 출근. 기록 파일은 안 건드림
        gone = prefs["gone"]
        for s in out:
            g = gone.get(s["id"])
            if g is not None and s["mtime"] > g + 1:
                del gone[s["id"]]
                changed = True
        for k in [k for k, g in gone.items() if now - g > 60 * 86400]:  # 오래된 기록은 정리
            del gone[k]
            changed = True
        out = [s for s in out if s["id"] not in gone]
        ids = {s["id"] for s in out}
        # 확인 누른 직원: 새 활동(기록 파일 변경)이 생기거나 보고 상태가 끝나면 원래대로
        for s in out:
            a = prefs["ack"].get(s["id"])
            if a is None:
                continue
            if s["mtime"] > a + 1 or s["state"] not in ("wait", "block"):
                del prefs["ack"][s["id"]]
                changed = True
            else:
                s["state"], s["label"], s["acked"] = "idle", "확인 완료", True
        # 책상: 프로젝트마다 팀 책상 하나(slot), 그 안에서 직원마다 의자 하나(seat).
        # 한 번 정한 자리는 그 프로젝트/세션이 목록에서 빠질 때까지 유지
        slots, seats = prefs["slots"], prefs.setdefault("seats", {})
        folders = {s["folder"] for s in out} | set(prefs["pins"])  # 고정한 방은 직원이 없어도 자리 유지
        for t, live in ((slots, folders), (seats, ids)):
            for k in [k for k in t if k not in live]:
                del t[k]
                changed = True
        free = lambda used: next(i for i in range(len(used) + 1) if i not in used)
        for f in prefs["pins"]:
            if f not in slots:
                slots[f] = free(set(slots.values()))
                changed = True
        for s in sorted(out, key=lambda s: -s["age"]):
            f = s["folder"]
            if f not in slots:
                slots[f] = free(set(slots.values()))
                changed = True
            if seats.get(s["id"], [None])[0] != f:  # 새 직원이거나 프로젝트가 바뀐 직원
                seats[s["id"]] = [f, free({n for g, n in seats.values() if g == f})]
                changed = True
            s["slot"], s["seat"] = slots[f], seats[s["id"]][1]
        if changed:
            save_prefs()
    return sorted(out, key=lambda s: s["age"])


def change(op):
    """화면에서 보낸 변경: 별명·색(개인/프로젝트)·확인. 서버가 한 곳에서 고치니 창이 여러 개여도 서로 덮어쓰지 않음."""
    i = str(op.get("id", ""))
    with _lock:
        if op.get("op") == "name":
            v = str(op.get("value", "")).strip()[:40]
            prefs["names"].update({i: v}) if v else prefs["names"].pop(i, None)
        elif op.get("op") == "color":
            if op.get("part") in ("point", "hair") and re.fullmatch(r"#[0-9a-fA-F]{6}", str(op.get("value"))):
                prefs["colors"].setdefault(i, {})[op["part"]] = op["value"]
            else:
                prefs["colors"].pop(i, None)
        elif op.get("op") == "project":  # 프로젝트(폴더) 단위 유니폼 색
            f = str(op.get("folder", ""))[:200]
            if re.fullmatch(r"#[0-9a-fA-F]{6}", str(op.get("value"))):
                prefs["projects"][f] = op["value"]
            else:
                prefs["projects"].pop(f, None)
        elif op.get("op") == "pname":  # 프로젝트 표시 이름 (비우면 폴더 이름)
            f, v = str(op.get("folder", ""))[:200], str(op.get("value", "")).strip()[:40]
            prefs["pnames"].update({f: v}) if v else prefs["pnames"].pop(f, None)
        elif op.get("op") == "company":  # 회사 이름 · 인테리어 테마 · 끈 소품
            prefs["company"] = {"name": str(op.get("name", "")).strip()[:30],
                                "theme": str(op.get("theme", "")) if re.fullmatch(r"[a-z]{1,12}", str(op.get("theme", ""))) else "",
                                "off": [x for x in op.get("off") or [] if isinstance(x, str) and re.fullmatch(r"[a-z]{1,12}", x)][:20]}
        elif op.get("op") == "boss":  # 사장(나): 이름 · 옷 · 머리색 · 피부 · 선글라스 · 걷는 속도 · 벽 통과
            word = lambda v: v if isinstance(v, str) and re.fullmatch(r"[a-z]{1,12}", v) else ""
            hexc = lambda v: v if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else ""
            prefs["boss"] = {"name": str(op.get("name", "")).strip()[:12], "style": word(op.get("style")),
                             "hair": hexc(op.get("hair")), "skin": hexc(op.get("skin")), "sun": bool(op.get("sun")),
                             "speed": word(op.get("speed")), "ghost": bool(op.get("ghost", True)),
                             "outfit": word(op.get("outfit")), "top": hexc(op.get("top")), "acc": hexc(op.get("acc")),
                             "bot": hexc(op.get("bot")), "anywhere": bool(op.get("anywhere", True))}
        elif op.get("op") == "ack":
            p = next(ROOT.glob(f"*/{i}.jsonl"), None)
            if p is None:
                return False
            prefs["ack"][i] = p.stat().st_mtime
            prefs["hist"] = ([{"id": i, "name": str(op.get("name", ""))[:80], "what": str(op.get("what", ""))[:300], "t": time.time() * 1000}]
                             + prefs["hist"])[:30]
        elif op.get("op") == "hide":  # 쉬는 직원 퇴근 (화면에서만 숨김)
            for j in [str(x) for x in op.get("ids") or []][:200]:
                p = next(ROOT.glob(f"*/{j}.jsonl"), None) if re.fullmatch(r"[0-9a-fA-F-]{8,64}", j) else None
                if p is not None:
                    prefs["gone"][j] = p.stat().st_mtime
        elif op.get("op") == "seat":  # 같은 방 안에서 자리 옮기기. 그 자리에 누가 있으면 서로 바꿈
            seats, n, cur = prefs.setdefault("seats", {}), op.get("seat"), prefs.get("seats", {}).get(i)
            if not cur or not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < 200:
                return False
            for k, v in seats.items():
                if k != i and list(v) == [cur[0], n]:
                    seats[k] = [cur[0], cur[1]]
            seats[i] = [cur[0], n]
        elif op.get("op") == "room":  # 두 방의 자리(복도 위 · 아래 위치) 맞바꾸기
            slots, a, b = prefs["slots"], str(op.get("a", "")), str(op.get("b", ""))
            if a == b or a not in slots or b not in slots:
                return False
            slots[a], slots[b] = slots[b], slots[a]
        elif op.get("op") == "place":  # 방을 복도 위(짝수 자리) · 아래(홀수 자리) 줄 맨 끝으로 옮기기
            slots, f, p = prefs["slots"], str(op.get("folder", "")), {"top": 0, "bot": 1}.get(op.get("row"))
            if f not in slots or p is None:
                return False
            slots[f] = max((v for k, v in slots.items() if k != f and v % 2 == p), default=p - 2) + 2
        elif op.get("op") == "pin":  # 방 고정: 직원이 다 퇴근해도 빈 방으로 그 자리에 남겨 둠
            f, pins = str(op.get("folder", "")), prefs["pins"]
            if op.get("value") is True and f in prefs["slots"] and f not in pins:
                pins.append(f)
            elif op.get("value") is False and f in pins:
                pins.remove(f)
            else:
                return False
        elif op.get("op") == "unhide":  # 퇴근한 직원 다시 부르기
            prefs["gone"].clear()
        elif op.get("op") == "unack":
            prefs["ack"].pop(i, None)
        else:
            return False
        save_prefs()
    return True


# ── 요금제 한도 ─────────────────────────────────────────
LIMCACHE = HERE / "limits_cache.json"  # 한도 조회 상태(토큰 없음). 서버를 다시 켜도 기다리던 시간·마지막 값을 이어 감
try:
    _limits = json.loads(LIMCACHE.read_text(encoding="utf-8"))  # [다시 조회할 시각, 결과, 조회한 시각]
    assert isinstance(_limits, list) and len(_limits) == 3
except (OSError, ValueError, AssertionError):
    _limits = [0, None, 0]


def oauth_token():
    """Claude Code 로그인 토큰. Windows·Linux는 ~/.claude/.credentials.json, Mac은 키체인에 있음.
    파일·키체인 것이 최신(Claude Code가 갱신함). 환경변수 토큰은 서버를 켤 때 것이라 오래되면 만료됨 → 둘 다 없을 때만."""
    try:
        if CRED.exists():
            raw = CRED.read_text(encoding="utf-8")
        elif sys.platform == "darwin":
            raw = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                                 capture_output=True, text=True, timeout=10).stdout
        else:
            raw = ""
        return json.loads(raw)["claudeAiOauth"]["accessToken"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")


def save_rates(raw):
    """상태줄 명령(python claude_monitor.py --statusline): Claude Code가 응답마다 넘겨주는 한도를 파일로 남김.
    Pro·Max 구독일 때만, 세션의 첫 응답 뒤부터 들어옴. 아무것도 출력하지 않아 상태줄은 비어 있음."""
    rl = (json.loads(raw) or {}).get("rate_limits") or {}
    w = {k: {"utilization": v["used_percentage"], "resets_at": datetime.fromtimestamp(v["resets_at"], timezone.utc).isoformat()}
         for k, v in rl.items() if k in ("five_hour", "seven_day") and isinstance(v, dict)
         and v.get("used_percentage") is not None and v.get("resets_at")}
    if w:
        tmp = RATES.with_suffix(f".{os.getpid()}.tmp")  # 세션 여러 개가 동시에 써도 안 섞이게
        tmp.write_text(json.dumps(dict(w, at=time.time())), encoding="utf-8")
        os.replace(tmp, RATES)


def _save_limits():
    tmp = LIMCACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_limits, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, LIMCACHE)


def limits():
    """5시간·주간 한도(%). Claude Code 상태줄이 최근(10분 안)에 넘겨준 값이 있으면 그걸 씀 → API를 안 불러 429에 안 막힘.
    없으면 Claude Code 로그인 토큰으로 Anthropic 사용량 API를 조회(3분 캐시, 실패하면 5분+ 쉬고 429가 이어지면 1·2·4·8시간).
    토큰은 api.anthropic.com 으로만 보내고, 브라우저로는 절대 내보내지 않음."""
    try:
        sl = json.loads(RATES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sl = None
    if sl and time.time() - sl["at"] < 600:
        old = _limits[1] or {}
        if sl["at"] > old.get("ok_at", 0):
            out = {k: v for k, v in old.items() if k not in ("error", "stale", "err", "why")}
            out.update({k: sl[k] for k in ("five_hour", "seven_day") if k in sl})
            out["prev5"] = _prev5(old, out)
            out["ok_at"] = sl["at"]
            _calibrate(out, old)
            _limits[1] = out
            _save_limits()
        return _estimate(_limits[1])  # ponytail: 모델별 주간 한도(scoped)는 상태줄에 없어 마지막 API 값 그대로
    try:
        fresh_login = CRED.stat().st_mtime > _limits[2]  # 그 사이 Claude Code가 로그인 토큰을 갱신함
    except OSError:
        fresh_login = False
    failed = "error" in (_limits[1] or {}) or (_limits[1] or {}).get("stale")
    if time.time() < _limits[0] and not (fresh_login and failed):  # 막혀 있다가 로그인 토큰이 새로 생기면 바로 다시 조회
        return _left(_estimate(_limits[1]))
    wait = 0
    try:
        token = oauth_token()
        if not token:
            raise FileNotFoundError
        req = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
            "Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20", "User-Agent": "claude-monitor"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.load(r)
        out = {k: v for k, v in d.items() if isinstance(v, dict) and "utilization" in v}
        out["scoped"] = [{"name": ((x.get("scope") or {}).get("model") or {}).get("display_name") or "모델",
                          "utilization": x.get("percent_precise", x.get("percent")), "resets_at": x.get("resets_at")}
                         for x in d.get("limits") or [] if x.get("kind") == "weekly_scoped"]  # 모델별 주간 한도 (예: Fable)
    except FileNotFoundError:
        out = {"error": "로그인 정보 없음"}
    except urllib.error.HTTPError as e:
        try:  # 오류 이유(토큰은 안 들어 있음)
            why = json.loads(e.read()).get("error", {}).get("message", "")[:80]
        except Exception:
            why = ""
        wait = max(1, int(e.headers.get("retry-after") or 0)) if e.code == 429 else 0  # 429면 0이 아님
        out = {"error": "로그인 만료 · 터미널에서 claude를 한 번 켜면 갱신돼요" if e.code == 401
               else "조회가 잠깐 막힘 (429)" if e.code == 429 else f"조회 실패 ({e.code})", "why": why}
    except Exception:
        out = {"error": "조회 실패"}
    now = time.time()
    if "error" in out:
        # 429가 이어지면 1·2·4·8시간으로 점점 오래 쉼: 막힌 동안 다시 두드리면 막힘이 계속 늘어나는 듯함
        blocks = (_limits[1] or {}).get("blocks", 0) + 1 if wait else 0
        backoff = max(300, wait) * 2 ** min(max(blocks - 1, 0), 3)
        if _limits[1] and "error" not in _limits[1]:
            out = dict(_limits[1], stale=True, err=out["error"], why=out.get("why", ""))  # 실패하면 마지막 값을 계속 보여주되, 왜 막혔는지도 같이
        out["blocks"] = blocks
        _limits[:] = [now + backoff, out, now]
    else:
        out["prev5"] = _prev5(_limits[1] or {}, out)
        out["ok_at"] = now  # 마지막으로 제대로 받은 시각 → 화면에 "몇 시간 전 값"
        _calibrate(out, _limits[1] or {})
        _limits[:] = [now + 180, out, now]  # 3분마다 (한도 %는 천천히 변함)
    _save_limits()
    return _left(_estimate(out))


def _ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _m5(since):
    """since 이후 바뀐 모든 기록(서브에이전트 포함)의 5분 칸별 가중 토큰. 칸은 최근 10시간치만 남아 있음."""
    out = Counter()
    for p in [*ROOT.glob("*/*.jsonl"), *ROOT.glob("*/*/subagents/*.jsonl")]:
        try:
            if p.stat().st_mtime < since:
                continue
        except OSError:
            continue
        for k, v in list(scan(p)["m5"].items()):
            out[k] += v
    return out


def _used(m5, a, b):
    return sum(v for k, v in m5.items() if a <= k * 300 < b)


def _calibrate(out, old):
    """제대로 받은 5시간 % ÷ 그 창에서 이 컴퓨터가 쓴 토큰 = 토큰 하나가 한도를 몇 % 닳게 하나. 막혔을 때 어림에 씀.
    % 가 작으면 반올림 오차가 커서 5% 이상일 때만 새로 잼."""
    f = out.get("five_hour") or {}
    u, rs = f.get("utilization_precise", f.get("utilization")), _ts(f.get("resets_at"))
    w = _used(_m5(rs - 18000), rs - 18000, rs) if u and u >= 5 and rs else 0
    out["per_tok"] = u / w if w else old.get("per_tok")


def _estimate(d):
    """조회가 막혀 값이 묵었거나 그 사이 창이 초기화됐으면: 마지막 진짜 값 + 그 뒤 쓴 토큰 × per_tok 로 5시간 % 를 어림.
    새 창은 초기화 뒤 첫 사용 시각(정시로 내림)에 시작한다고 봄. 이 컴퓨터 밖(웹 채팅 등)에서 쓴 양은 빠져 실제보다 낮을 수 있음.
    ponytail: 칸이 10시간치뿐이라 10시간 넘게 막히면 그 앞의 사용량은 못 셈."""
    if not d or "error" in d or not d.get("per_tok") or not d.get("ok_at"):
        return d
    now, r, f = time.time(), d["per_tok"], d.get("five_hour") or {}
    rs = _ts(f.get("resets_at"))
    if not rs or (not d.get("stale") and rs > now):
        return d
    m5 = _m5(min(d["ok_at"], rs - 18000))
    u, t, prev = f.get("utilization_precise", f.get("utilization")) or 0, d["ok_at"], d.get("prev5")
    while rs <= now:  # 막혀 있는 동안 지나간 창들
        prev = {"utilization": min(100, u + r * _used(m5, t, rs)), "resets_at": _iso(rs), "est": True}
        nxt = min((k * 300 for k, v in m5.items() if k * 300 >= rs and v), default=None)
        if nxt is None:  # 초기화 뒤로 아직 안 씀
            return dict(d, five_hour={"utilization": 0, "resets_at": None, "est": True}, prev5=prev)
        t = nxt // 3600 * 3600
        rs, u = t + 18000, 0
    return dict(d, five_hour={"utilization": min(100, u + r * _used(m5, t, now)), "resets_at": _iso(rs), "est": True}, prev5=prev)


def _prev5(old, new):
    """5시간 창이 바뀌면 끝난 창의 마지막 % 를 남겨 둠 → 화면의 '지난 5시간 한도 N%'. 초기화 전 마지막 조회 값이라 최대 3분 늦음."""
    def at(x):
        return _ts((x.get("five_hour") or {}).get("resets_at"))
    a, b = at(old), at(new)
    if a and (b is None or abs(a - b) > 600):  # 초기화 시각이 바뀜 = 새 창
        return {"utilization": old["five_hour"].get("utilization"), "resets_at": old["five_hour"]["resets_at"]}
    return old.get("prev5")


def _left(out):
    """429면 '몇 분 뒤 다시'를 지금 기준으로 다시 셈 (저장된 문구에 분을 박아 두면 그대로 멈춰 있음)."""
    if out and str(out.get("error", "")).startswith("조회가 잠깐 막힘"):
        m = max(1, round((_limits[0] - time.time()) / 60))
        out = dict(out, error=f"조회가 잠깐 막힘 (429) · {f'{m}분' if m < 90 else f'{round(m / 60)}시간'} 뒤 다시")
    return out


def daily():
    """모든 기록의 날짜별 토큰 [입력, 캐시쓰기, 캐시읽기, 출력]과 프로젝트별 합계를 daily.json에 모아 둠.
    원본 기록이 지워져 다시 센 값이 작아진 날은 저장해 둔 값을 그대로 둠."""
    try:
        saved = json.loads(DAILY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    now = {}
    for p in ROOT.glob("*/*.jsonl"):
        main = scan(p)
        proj = project(p, main["cwds"], None)[0]
        for x in [main] + [scan(f) for f in p.parent.glob(p.stem + "/subagents/*.jsonl")]:
            for day, u in x["days"].items():
                d = now.setdefault(day, {"tok": [0] * 4, "proj": {}})
                d["tok"] = [a + b for a, b in zip(d["tok"], u)]
                d["proj"][proj] = d["proj"].get(proj, 0) + sum(u)
    for day, d in now.items():
        if sum(d["tok"]) >= sum(saved.get(day, {}).get("tok", [])):
            saved[day] = d
    tmp = DAILY.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(saved.items())), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, DAILY)
    return saved


def daily_loop():
    while True:
        try:
            daily()
        except Exception:
            pass
        time.sleep(300)


# ── 웹 서버 ─────────────────────────────────────────────
def version():  # 서버가 새로 켜졌거나 monitor.html 이 바뀌면 값이 달라짐 → 화면이 알아서 새로고침
    return f"{START}-{int((HERE / 'monitor.html').stat().st_mtime)}"


class H(BaseHTTPRequestHandler):
    def send(self, body, ctype="application/json", code=200):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # 응답 도중 브라우저가 새로고침·탭 닫기로 연결을 끊은 것: 무시해도 됨
            pass

    def do_GET(self):
        if self.path.startswith("/api/daily"):
            self.send(DAILY.read_bytes() if DAILY.exists() else b"{}")
        elif self.path.startswith("/api/log"):
            try:
                days = min(90.0, float(self.path.partition("d=")[2] or 7))
            except ValueError:
                days = 7
            self.send(json.dumps(worklog(days), ensure_ascii=False).encode())
        elif self.path.startswith("/api/limits"):
            self.send(json.dumps(limits(), ensure_ascii=False).encode())
        elif self.path.startswith("/api"):
            try:
                hours = float(self.path.partition("h=")[2] or 24)
            except ValueError:
                hours = 24
            data = sessions(hours)
            with _lock:
                body = {"v": version(), "ver": VERSION, "sessions": data, "names": prefs["names"], "colors": prefs["colors"], "projects": prefs["projects"], "pnames": prefs["pnames"], "hist": prefs["hist"], "company": prefs.get("company", {}), "boss": prefs.get("boss", {}), "gone": len(prefs["gone"]), "pins": {f: prefs["slots"][f] for f in prefs["pins"] if f in prefs["slots"]}}
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send(body)
        else:
            self.send((HERE / "monitor.html").read_bytes(), "text/html; charset=utf-8")

    def do_POST(self):
        # JSON 요청만 받음: 다른 웹사이트가 몰래 값을 바꾸는 것(CSRF)을 브라우저가 막아 줌
        if not self.path.startswith("/api/change") or "application/json" not in self.headers.get("Content-Type", ""):
            return self.send(b"{}", code=400)
        try:
            op = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 100_000)))
            ok = isinstance(op, dict) and change(op)
        except (ValueError, OSError):
            ok = False
        self.send(b'{"ok":true}' if ok else b'{"ok":false}', code=200 if ok else 400)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows에서 같은 포트에 서버 두 개가 조용히 겹쳐 뜨는 것 방지
    daemon_threads = True


def watch():
    """이 파일이 바뀌면 종료 코드 3으로 끝냄 → 감시 프로세스가 새 코드로 다시 켬."""
    me = Path(__file__).resolve()
    t0 = me.stat().st_mtime
    while True:
        time.sleep(2)
        try:
            if me.stat().st_mtime != t0:
                time.sleep(0.5)  # 저장이 끝나길 잠깐 기다림
                os._exit(3)
        except OSError:
            pass


def serve():
    try:
        srv = Server(("127.0.0.1", PORT), H)
    except OSError:
        print(f"이미 서버가 켜져 있어요 → http://localhost:{PORT}")
        sys.exit(0)
    print(f"Claude Company v{VERSION} · http://localhost:{PORT}  (이 창을 닫으면 꺼져요)")
    threading.Thread(target=watch, daemon=True).start()
    threading.Thread(target=daily_loop, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__" and sys.argv[1:] == ["--statusline"]:
    try:
        save_rates(sys.stdin.buffer.read())
    except Exception:
        pass  # 상태줄은 조용히: 실패해도 Claude Code 화면에 오류를 띄우지 않음
    sys.exit()
if __name__ == "__main__":
    if os.environ.get("CLAUDE_MONITOR_CHILD"):
        serve()
    else:  # 감시 프로세스: 코드가 바뀌어 서버가 3으로 끝나면 다시 켬
        env = {**os.environ, "CLAUDE_MONITOR_CHILD": "1"}
        try:
            while subprocess.call([sys.executable, __file__], env=env) == 3:
                print("코드가 바뀌어서 서버를 다시 켰어요")
        except KeyboardInterrupt:
            pass
