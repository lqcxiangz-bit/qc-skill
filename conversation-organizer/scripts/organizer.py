#!/usr/bin/env python3
"""
Cross-agent universal conversation organizer for:
  - Antigravity (live ConversationService API or offline pbtxt + SQLite)
  - Codex       (state_*.sqlite + session_index.jsonl + thread_history_*.sqlite)
  - WorkBuddy   (workbuddy.db + projects/*/*.jsonl)
  - Claude Code (projects/*/*.jsonl custom-title + optional sessions-index.json)

Zero third-party dependencies (Python 3.8+ standard library only).
Works on Windows, macOS, and Linux without any hardcoded machine paths.
"""

from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ALL_AGENTS = ["antigravity", "codex", "workbuddy", "claude-code"]
CONFIG_PATH = Path.home() / ".conversation-organizer.json"
FORMATTED_RE = re.compile(r"^【[^【】]{1,8}】.+")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def load_user_config() -> Dict[str, Any]:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_user_config(cfg: Dict[str, Any]) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_root_overrides(items: Optional[List[str]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in items or []:
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip().lower()
            if k in ALL_AGENTS and v.strip():
                out[k] = os.path.expanduser(v.strip())
    return out


def clean_text(text: str, limit: int = 220) -> str:
    s = re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()
    s = re.sub(r"\s{2,}", " ", s)
    if len(s) > limit:
        return s[:limit] + "..."
    return s


def strip_user_request_tags(text: str) -> str:
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", text, flags=re.S)
    return m.group(1) if m else text


def sample_prompts(msgs: List[str]) -> List[str]:
    total = len(msgs)
    if total == 0:
        return []
    indices: List[int] = []
    for i in range(min(3, total)):
        indices.append(i)
    if total > 6:
        mid = total // 2
        if mid not in indices:
            indices.append(mid)
    for i in range(max(0, total - 2), total):
        if i not in indices:
            indices.append(i)
    return [f"U[{i + 1}/{total}]: {clean_text(msgs[i], 220)}" for i in indices]


def iso_from_epoch(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, str):
        return val
    try:
        num = float(val)
        if num > 1e12:
            num = num / 1000.0
        return datetime.datetime.fromtimestamp(num, tz=datetime.timezone.utc).isoformat()
    except Exception:
        return str(val)


def copy_sqlite_for_ro(src: Path, tmp_dir: Path, name: str) -> Path:
    dst = tmp_dir / name
    shutil.copy2(src, dst)
    for ext in ("-wal", "-shm"):
        side = Path(str(src) + ext)
        if side.exists():
            shutil.copy2(side, Path(str(dst) + ext))
    return dst


def backup_files(paths: List[Path], agent: str, backup_root: Optional[Path] = None) -> Path:
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = backup_root or (Path.home() / ".conversation-organizer-backups")
    dest = base / f"{agent}_{ts}"
    dest.mkdir(parents=True, exist_ok=True)
    for p in paths:
        if p.exists():
            shutil.copy2(p, dest / p.name)
            for ext in ("-wal", "-shm"):
                side = Path(str(p) + ext)
                if side.exists():
                    shutil.copy2(side, dest / side.name)
    return dest


def get_running_processes() -> List[str]:
    system = platform.system().lower()
    names: List[str] = []
    try:
        if system == "windows":
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for line in out.splitlines():
                if line.startswith('"'):
                    proc = line.split('"', 2)[1]
                    names.append(proc.lower())
        else:
            out = subprocess.check_output(
                ["ps", "-eo", "comm="],
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for line in out.splitlines():
                if line.strip():
                    names.append(os.path.basename(line.strip()).lower())
    except Exception:
        pass
    return names


def is_agent_process_running(agent: str, procs: Optional[List[str]] = None) -> bool:
    procs = procs if procs is not None else get_running_processes()
    patterns = {
        "codex": ["codex.exe", "codex"],
        "workbuddy": ["workbuddy.exe", "workbuddy"],
        "antigravity": ["antigravity.exe", "antigravity", "language_server_windows_x64.exe"],
        "claude-code": ["claude.exe", "claude"],
    }.get(agent, [])
    for p in procs:
        for pat in patterns:
            if p == pat or p.startswith(pat + " "):
                return True
    return False


def get_platform_app_dirs(app_name: str) -> List[Path]:
    home = Path.home()
    out: List[Path] = []
    system = platform.system().lower()
    if system == "windows":
        for env_k in ("APPDATA", "LOCALAPPDATA"):
            v = os.environ.get(env_k)
            if v:
                out.append(Path(v) / app_name)
    elif system == "darwin":
        out.append(home / "Library" / "Application Support" / app_name)
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            out.append(Path(xdg) / app_name.lower())
        out.append(home / ".config" / app_name.lower())
    return out


def sqlite_has_table_cols(db_path: Path, table: str, required_cols: List[str]) -> bool:
    if not db_path.exists() or not db_path.is_file():
        return False
    tmp_dir = Path(tempfile.mkdtemp(prefix="conv_org_chk_"))
    try:
        dst = copy_sqlite_for_ro(db_path, tmp_dir, db_path.name)
        conn = sqlite3.connect(str(dst))
        try:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info([{table}])").fetchall()}
            return all(c in cols for c in required_cols)
        finally:
            conn.close()
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Discovery (Fingerprint-verified, cross-platform, zero hardcoded user paths)
# ---------------------------------------------------------------------------

def discover_antigravity(override: Optional[str] = None) -> Dict[str, Any]:
    live_api = bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    if os.environ.get("ANTIGRAVITY_DATA_DIR"):
        candidates.append(Path(os.environ["ANTIGRAVITY_DATA_DIR"]))
    candidates.append(Path.home() / ".gemini" / "antigravity")
    candidates.extend(get_platform_app_dirs("Antigravity"))

    found_root: Optional[Path] = None
    for c in candidates:
        if not c.exists():
            continue
        db = c / "conversation_summaries.db"
        ann = c / "annotations"
        brain = c / "brain"
        if sqlite_has_table_cols(db, "conversation_summaries", ["conversation_id", "title"]) or (ann.is_dir() and brain.is_dir()):
            found_root = c
            break

    status = "found" if (live_api or found_root) else "not_found"
    mode = "live_api" if live_api else ("offline_files" if found_root else "none")
    return {
        "agent": "antigravity",
        "status": status,
        "mode": mode,
        "root": str(found_root) if found_root else "",
        "liveApi": live_api,
        "runningProcess": is_agent_process_running("antigravity"),
        "fingerprintHints": ["conversation_summaries.db", "annotations/*.pbtxt", "brain/*/transcript.jsonl"],
    }


def find_codex_state_db(root: Path) -> Optional[Path]:
    if not root.exists():
        return None
    dbs = sorted(root.glob("state_*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)
    if (root / "state.sqlite").exists():
        dbs.append(root / "state.sqlite")
    for db in dbs:
        if sqlite_has_table_cols(db, "threads", ["id", "name", "title", "thread_source", "archived"]):
            return db
    return None


def discover_codex(override: Optional[str] = None) -> Dict[str, Any]:
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    if os.environ.get("CODEX_HOME"):
        candidates.append(Path(os.environ["CODEX_HOME"]))
    candidates.append(Path.home() / ".codex")
    candidates.extend(get_platform_app_dirs("Codex"))

    found_root: Optional[Path] = None
    state_db: Optional[Path] = None
    for c in candidates:
        db = find_codex_state_db(c)
        if db:
            found_root = c
            state_db = db
            break

    return {
        "agent": "codex",
        "status": "found" if found_root else "not_found",
        "mode": "sqlite" if found_root else "none",
        "root": str(found_root) if found_root else "",
        "stateDb": str(state_db) if state_db else "",
        "runningProcess": is_agent_process_running("codex"),
        "fingerprintHints": ["state_*.sqlite (table: threads)", "session_index.jsonl", "thread_history_*.sqlite"],
    }


def discover_workbuddy(override: Optional[str] = None) -> Dict[str, Any]:
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    for k in ("WORKBUDDY_HOME", "WORKBUDDY_CONFIG_DIR"):
        if os.environ.get(k):
            candidates.append(Path(os.environ[k]))
    candidates.append(Path.home() / ".workbuddy")
    candidates.append(Path.home() / ".workbuddy-ai")
    candidates.extend(get_platform_app_dirs("WorkBuddy"))

    found_root: Optional[Path] = None
    db_path: Optional[Path] = None
    for c in candidates:
        if not c.exists():
            continue
        wb_db = c / "workbuddy.db"
        if sqlite_has_table_cols(wb_db, "sessions", ["id", "title", "custom_title", "deleted_at"]):
            found_root = c
            db_path = wb_db
            break

    return {
        "agent": "workbuddy",
        "status": "found" if found_root else "not_found",
        "mode": "sqlite" if found_root else "none",
        "root": str(found_root) if found_root else "",
        "dbPath": str(db_path) if db_path else "",
        "runningProcess": is_agent_process_running("workbuddy"),
        "fingerprintHints": ["workbuddy.db (table: sessions)", "projects/*/*.jsonl"],
    }


def discover_claude_code(override: Optional[str] = None) -> Dict[str, Any]:
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        candidates.append(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    candidates.append(Path.home() / ".claude")
    candidates.extend(get_platform_app_dirs("Claude"))

    found_root: Optional[Path] = None
    for c in candidates:
        proj = c / "projects"
        if proj.is_dir():
            has_jsonl = any(
                p.suffix == ".jsonl" and not p.name.startswith("agent-")
                for p in proj.glob("*/*.jsonl")
            )
            if has_jsonl or (c / "settings.json").exists() or (c / ".claude.json").exists():
                found_root = c
                break

    return {
        "agent": "claude-code",
        "status": "found" if found_root else "not_found",
        "mode": "jsonl" if found_root else "none",
        "root": str(found_root) if found_root else "",
        "runningProcess": is_agent_process_running("claude-code"),
        "fingerprintHints": ["projects/<slug>/<uuid>.jsonl", "sessions-index.json"],
    }


def discover_all(overrides: Dict[str, str], include_saved: bool = True) -> Dict[str, Dict[str, Any]]:
    saved = load_user_config().get("roots", {}) if include_saved else {}
    merged = dict(saved)
    merged.update(overrides)
    return {
        "antigravity": discover_antigravity(merged.get("antigravity")),
        "codex": discover_codex(merged.get("codex")),
        "workbuddy": discover_workbuddy(merged.get("workbuddy")),
        "claude-code": discover_claude_code(merged.get("claude-code")),
    }


# ---------------------------------------------------------------------------
# Antigravity Adapter (Live API + Offline pbtxt/SQLite)
# ---------------------------------------------------------------------------

def ag_api_call(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    addr = os.environ["ANTIGRAVITY_LS_ADDRESS"]
    token = os.environ["ANTIGRAVITY_CSRF_TOKEN"]
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_ag_transcript(brain_root: Path, cid: str) -> Tuple[List[str], str, List[str]]:
    tpath = brain_root / cid / ".system_generated" / "logs" / "transcript.jsonl"
    user_msgs: List[str] = []
    last_assistant = ""
    path_hints: List[str] = []
    if not tpath.exists():
        return user_msgs, last_assistant, path_hints
    try:
        with tpath.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                t = obj.get("type", "")
                content = obj.get("content")
                if t == "USER_INPUT" and content:
                    user_msgs.append(clean_text(strip_user_request_tags(str(content)), 240))
                elif t in ("PLANNER_RESPONSE", "MODEL_RESPONSE", "ASSISTANT_RESPONSE", "NOTIFY_USER") and content:
                    last_assistant = clean_text(str(content), 240)
                if len(path_hints) < 4:
                    for m in re.findall(r'(?:[A-Za-z]:[/\\]{1,2}[^"\s<>|\\]+[/\\]{1,2}[^"\s<>|]+|/(?:Users|home)/[^"\s<>|]+)', line):
                        if not re.search(r"AppData|\.gemini|Windows|Program Files|System32|http:|https:", m, re.I):
                            if m not in path_hints:
                                path_hints.append(m)
                                if len(path_hints) >= 4:
                                    break
    except Exception:
        pass
    return user_msgs, last_assistant, path_hints


def parse_pbtxt_annotations(pb_path: Path) -> Tuple[str, List[str], bool]:
    if not pb_path.exists():
        return "", [], False
    txt = pb_path.read_text(encoding="utf-8", errors="replace")
    title = ""
    m = re.search(r'\btitle\s*:\s*"((?:\\.|[^"\\])*)"', txt)
    if m:
        try:
            title = json.loads('"' + m.group(1) + '"')
        except Exception:
            title = m.group(1)
    tags: List[str] = []
    for tm in re.finditer(r'\btags\s*:\s*"((?:\\.|[^"\\])*)"', txt):
        try:
            tags.append(json.loads('"' + tm.group(1) + '"'))
        except Exception:
            tags.append(tm.group(1))
    archived = bool(re.search(r'\barchived\s*:\s*true\b', txt))
    return title, tags, archived


def update_pbtxt_annotations(pb_path: Path, new_title: str, new_tags: Optional[List[str]]) -> None:
    txt = pb_path.read_text(encoding="utf-8", errors="replace") if pb_path.exists() else ""
    escaped_title = json.dumps(new_title, ensure_ascii=False)
    if re.search(r'\btitle\s*:\s*"(?:\\.|[^"\\])*"', txt):
        txt = re.sub(r'\btitle\s*:\s*"(?:\\.|[^"\\])*"', f"title:{escaped_title}", txt, count=1)
    else:
        txt = f"title:{escaped_title}  " + txt.lstrip()

    if new_tags is not None and len(new_tags) > 0:
        # Remove existing tags entries and re-insert right after title
        txt = re.sub(r'\s*\btags\s*:\s*"(?:\\.|[^"\\])*"', "", txt)
        tags_str = "  ".join(f"tags:{json.dumps(t, ensure_ascii=False)}" for t in new_tags)
        txt = re.sub(
            r'(\btitle\s*:\s*"(?:\\.|[^"\\])*")',
            lambda m: f"{m.group(1)}  {tags_str}",
            txt,
            count=1,
        )
    pb_path.parent.mkdir(parents=True, exist_ok=True)
    pb_path.write_text(txt.strip() + "\n", encoding="utf-8")


def list_antigravity(info: Dict[str, Any], include_archived: bool, only_unformatted: bool) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    root = Path(info["root"]) if info.get("root") else (Path.home() / ".gemini" / "antigravity")
    brain_root = root / "brain"

    if info.get("liveApi"):
        convs: List[Dict[str, Any]] = []
        page_token = ""
        while True:
            req: Dict[str, Any] = {"pageSize": 100, "includeArchived": include_archived}
            if page_token:
                req["pageToken"] = page_token
            resp = ag_api_call("ListConversations", req)
            convs.extend(resp.get("conversations", []))
            page_token = resp.get("nextPageToken", "")
            if not page_token:
                break
        for c in convs:
            cid = str(c.get("id", ""))
            ann = c.get("annotations") or {}
            st = c.get("state") or {}
            meta = c.get("metadata") or {}
            title = str(ann.get("title") or "")
            if only_unformatted and FORMATTED_RE.match(title):
                continue
            umsgs, last_a, hints = parse_ag_transcript(brain_root, cid)
            results.append({
                "agent": "antigravity",
                "id": cid,
                "currentTitle": title,
                "currentTags": ann.get("tags") or [],
                "summary": clean_text(st.get("summary") or "", 220),
                "cwdOrProject": str(meta.get("projectId") or ""),
                "createdAt": str(meta.get("createTime") or ""),
                "updatedAt": str(st.get("updateTime") or ""),
                "userTurnCount": len(umsgs),
                "sampledPrompts": sample_prompts(umsgs),
                "lastAssistant": last_a,
                "pathHints": hints,
            })
        return results

    # Offline fallback via conversation_summaries.db + annotations/*.pbtxt
    db_path = root / "conversation_summaries.db"
    ann_dir = root / "annotations"
    if not db_path.exists():
        return results
    tmp_dir = Path(tempfile.mkdtemp(prefix="ag_ro_"))
    try:
        dst = copy_sqlite_for_ro(db_path, tmp_dir, db_path.name)
        conn = sqlite3.connect(str(dst))
        rows = conn.execute(
            """
            SELECT conversation_id, title, preview, last_modified_time, project_id, workspace_uris
            FROM conversation_summaries
            WHERE (parent_conversation_id IS NULL OR parent_conversation_id = '')
              AND (nesting_depth IS NULL OR nesting_depth = 0)
            ORDER BY last_modified_time DESC
            """
        ).fetchall()
        conn.close()
        for cid, db_title, preview, lmt, proj_id, ws_uris in rows:
            pb_title, pb_tags, archived = parse_pbtxt_annotations(ann_dir / f"{cid}.pbtxt")
            if archived and not include_archived:
                continue
            cur_title = pb_title or str(db_title or "")
            if only_unformatted and FORMATTED_RE.match(cur_title):
                continue
            umsgs, last_a, hints = parse_ag_transcript(brain_root, cid)
            if not umsgs and not (brain_root / cid).exists():
                continue  # skip orphan/system entries with no local brain
            results.append({
                "agent": "antigravity",
                "id": cid,
                "currentTitle": cur_title,
                "currentTags": pb_tags,
                "summary": clean_text(preview or db_title or "", 220),
                "cwdOrProject": str(ws_uris or proj_id or ""),
                "createdAt": "",
                "updatedAt": str(lmt or ""),
                "userTurnCount": len(umsgs),
                "sampledPrompts": sample_prompts(umsgs),
                "lastAssistant": last_a,
                "pathHints": hints,
            })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def apply_antigravity(info: Dict[str, Any], items: List[Dict[str, Any]], force: bool, backup_root: Optional[Path]) -> Tuple[int, int]:
    ok, fail = 0, 0
    if info.get("liveApi"):
        for it in items:
            cid = str(it["id"])
            title = str(it["title"])
            tags = [str(t) for t in (it.get("tags") or []) if str(t).strip()]
            ann: Dict[str, Any] = {"title": title}
            if tags:
                ann["tags"] = tags
            try:
                resp = ag_api_call("UpdateConversation", {"conversationId": cid, "annotations": ann})
                actual = (resp.get("annotations") or {}).get("title", "")
                if actual != title:
                    raise RuntimeError(f"mismatch: expected '{title}', got '{actual}'")
                print(f"[OK][antigravity/api] {cid} -> {title}")
                ok += 1
            except Exception as e:
                print(f"[FAIL][antigravity/api] {cid} -> {e}", file=sys.stderr)
                fail += 1
        return ok, fail

    # Offline write
    if info.get("runningProcess") and not force:
        print(
            "[SKIP][antigravity] Antigravity process is running and no live API env vars found. "
            "Run from inside Antigravity, or close Antigravity first (or pass --force).",
            file=sys.stderr,
        )
        return 0, len(items)

    root = Path(info["root"])
    ann_dir = root / "annotations"
    db_path = root / "conversation_summaries.db"
    to_backup = [db_path] + [ann_dir / f"{it['id']}.pbtxt" for it in items]
    bdir = backup_files(to_backup, "antigravity", backup_root)
    print(f"[BACKUP][antigravity] Saved backup to {bdir}")

    conn = sqlite3.connect(str(db_path)) if db_path.exists() else None
    try:
        for it in items:
            cid = str(it["id"])
            title = str(it["title"])
            tags = [str(t) for t in (it.get("tags") or []) if str(t).strip()] or None
            try:
                update_pbtxt_annotations(ann_dir / f"{cid}.pbtxt", title, tags)
                if conn:
                    conn.execute("UPDATE conversation_summaries SET title = ? WHERE conversation_id = ?", (title, cid))
                print(f"[OK][antigravity/offline] {cid} -> {title}")
                ok += 1
            except Exception as e:
                print(f"[FAIL][antigravity/offline] {cid} -> {e}", file=sys.stderr)
                fail += 1
        if conn:
            conn.commit()
    finally:
        if conn:
            conn.close()
    return ok, fail


# ---------------------------------------------------------------------------
# Codex Adapter (state_*.sqlite + session_index.jsonl + thread_history_*.sqlite)
# ---------------------------------------------------------------------------

def extract_codex_messages(root: Path, tid: str, rollout_path: str, hist_conn: Optional[sqlite3.Connection]) -> Tuple[List[str], str]:
    user_msgs: List[str] = []
    last_assistant = ""

    # 1. Try paginated thread_history_*.sqlite (fast indexed read-only query)
    if hist_conn is not None:
        try:
            rows = hist_conn.execute(
                "SELECT item_type, item_json FROM thread_items WHERE thread_id = ? AND item_type IN ('userMessage', 'agentMessage') ORDER BY rollout_ordinal ASC",
                (tid,),
            ).fetchall()
            for itype, ijson in rows:
                try:
                    obj = json.loads(ijson)
                except Exception:
                    continue
                if itype == "userMessage":
                    parts = []
                    for c in obj.get("content") or []:
                        if isinstance(c, dict) and c.get("text"):
                            parts.append(str(c["text"]))
                        elif isinstance(c, str):
                            parts.append(c)
                    txt = " ".join(parts).strip()
                    if txt:
                        user_msgs.append(clean_text(txt, 240))
                elif itype == "agentMessage":
                    txt = obj.get("text") or ""
                    if not txt and isinstance(obj.get("content"), list):
                        txt = " ".join(str(c.get("text", "")) for c in obj["content"] if isinstance(c, dict))
                    if txt.strip():
                        last_assistant = clean_text(txt, 240)
            if user_msgs:
                return user_msgs, last_assistant
        except Exception:
            pass

    # 2. Fallback: rollout_path JSONL
    if rollout_path and os.path.exists(rollout_path):
        try:
            with open(rollout_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                    if obj.get("type") == "event_msg" and payload.get("type") == "user_message":
                        msg = payload.get("message") or ""
                        if msg:
                            user_msgs.append(clean_text(msg, 240))
                    elif obj.get("type") == "response_item" and payload.get("type") == "message":
                        role = payload.get("role")
                        parts = [str(c.get("text", "")) for c in (payload.get("content") or []) if isinstance(c, dict)]
                        txt = " ".join(parts).strip()
                        if role == "user" and txt and not txt.startswith("<environment_context>"):
                            user_msgs.append(clean_text(txt, 240))
                        elif role == "assistant" and txt:
                            last_assistant = clean_text(txt, 240)
        except Exception:
            pass
    return user_msgs, last_assistant


def list_codex(info: Dict[str, Any], include_archived: bool, only_unformatted: bool) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if info.get("status") != "found":
        return results
    root = Path(info["root"])
    state_db = Path(info["stateDb"])
    tmp_dir = Path(tempfile.mkdtemp(prefix="codex_ro_"))
    hist_conn: Optional[sqlite3.Connection] = None
    try:
        # Open thread_history_*.sqlite directly in immutable read-only mode (avoids copying 700MB+)
        hist_dbs = sorted(root.glob("thread_history_*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)
        if hist_dbs:
            try:
                uri = "file:" + str(hist_dbs[0]).replace("\\", "/") + "?mode=ro&immutable=1"
                hist_conn = sqlite3.connect(uri, uri=True)
            except Exception:
                hist_conn = None

        dst = copy_sqlite_for_ro(state_db, tmp_dir, state_db.name)
        conn = sqlite3.connect(str(dst))
        where = "thread_source = 'user'" if include_archived else "archived = 0 AND thread_source = 'user'"
        rows = conn.execute(
            f"""
            SELECT id, cwd, name, title, first_user_message, rollout_path, created_at, updated_at, git_origin_url
            FROM threads
            WHERE {where}
            ORDER BY updated_at DESC
            """
        ).fetchall()
        conn.close()

        for tid, cwd, name, title, first_msg, rpath, cat, uat, git_url in rows:
            cur_title = str(name or title or "")
            if only_unformatted and FORMATTED_RE.match(cur_title):
                continue
            umsgs, last_a = extract_codex_messages(root, tid, str(rpath or ""), hist_conn)
            if not umsgs and first_msg:
                umsgs = [clean_text(first_msg, 240)]
            clean_cwd = str(cwd or "").replace("\\\\?\\", "")
            hints = [h for h in [clean_cwd, str(git_url or "")] if h]
            results.append({
                "agent": "codex",
                "id": str(tid),
                "currentTitle": cur_title,
                "currentTags": [],
                "summary": clean_text(first_msg or title or "", 220),
                "cwdOrProject": clean_cwd,
                "createdAt": iso_from_epoch(cat),
                "updatedAt": iso_from_epoch(uat),
                "userTurnCount": len(umsgs),
                "sampledPrompts": sample_prompts(umsgs),
                "lastAssistant": last_a,
                "pathHints": hints,
            })
    finally:
        if hist_conn:
            hist_conn.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def apply_codex(info: Dict[str, Any], items: List[Dict[str, Any]], force: bool, backup_root: Optional[Path]) -> Tuple[int, int]:
    if info.get("status") != "found":
        print("[SKIP][codex] Codex storage not found.", file=sys.stderr)
        return 0, len(items)
    if info.get("runningProcess") and not force:
        print(
            "[BLOCKED][codex] Codex desktop process is currently running. "
            "Please quit Codex completely before applying renames to avoid SQLite WAL conflicts or memory cache overwrite "
            "(or pass --force only if you are sure).",
            file=sys.stderr,
        )
        return 0, len(items)

    root = Path(info["root"])
    state_db = Path(info["stateDb"])
    idx_path = root / "session_index.jsonl"
    bdir = backup_files([state_db, idx_path], "codex", backup_root)
    print(f"[BACKUP][codex] Saved backup to {bdir}")

    ok, fail = 0, 0
    updated_map: Dict[str, str] = {}
    conn = sqlite3.connect(str(state_db), timeout=15)
    try:
        for it in items:
            tid = str(it["id"])
            new_title = str(it["title"])
            try:
                cur = conn.execute(
                    "UPDATE threads SET name = ? WHERE id = ? AND thread_source = 'user'",
                    (new_title, tid),
                )
                if cur.rowcount == 0:
                    raise RuntimeError("thread id not found or not a user thread")
                actual = conn.execute("SELECT name FROM threads WHERE id = ?", (tid,)).fetchone()[0]
                if actual != new_title:
                    raise RuntimeError(f"verify mismatch: got '{actual}'")
                updated_map[tid] = new_title
                print(f"[OK][codex] {tid} -> {new_title}")
                ok += 1
            except Exception as e:
                print(f"[FAIL][codex] {tid} -> {e}", file=sys.stderr)
                fail += 1
        conn.commit()
    finally:
        conn.close()

    # Mirror into session_index.jsonl if present
    if idx_path.exists() and updated_map:
        now_iso = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        lines = idx_path.read_text(encoding="utf-8", errors="replace").splitlines()
        new_lines: List[str] = []
        seen_ids = set()
        for ln in lines:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
                oid = obj.get("id")
                if oid in updated_map:
                    obj["thread_name"] = updated_map[oid]
                    obj["updated_at"] = now_iso
                    seen_ids.add(oid)
                    new_lines.append(json.dumps(obj, ensure_ascii=False))
                else:
                    new_lines.append(ln)
            except Exception:
                new_lines.append(ln)
        for tid, tname in updated_map.items():
            if tid not in seen_ids:
                new_lines.append(json.dumps({"id": tid, "thread_name": tname, "updated_at": now_iso}, ensure_ascii=False))
        idx_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return ok, fail


# ---------------------------------------------------------------------------
# WorkBuddy Adapter (workbuddy.db + projects/*/*.jsonl)
# ---------------------------------------------------------------------------

def parse_workbuddy_jsonl(root: Path, sid: str) -> Tuple[List[str], str]:
    user_msgs: List[str] = []
    last_assistant = ""
    matches = list((root / "projects").glob(f"*/{sid}.jsonl")) if (root / "projects").is_dir() else []
    if not matches:
        return user_msgs, last_assistant
    try:
        with matches[0].open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("type") == "message":
                    role = obj.get("role")
                    content = obj.get("content")
                    parts: List[str] = []
                    if isinstance(content, str):
                        parts.append(content)
                    elif isinstance(content, list):
                        for c in content:
                            if isinstance(c, dict) and c.get("text"):
                                parts.append(str(c["text"]))
                    txt = " ".join(parts).strip()
                    # Strip injected <system-reminder ...> and <task-notification> blocks
                    txt = re.sub(r"<system-reminder[^>]*>.*?</system-reminder>", "", txt, flags=re.S)
                    txt = re.sub(r"<task-notification>.*?</task-notification>", "", txt, flags=re.S)
                    m_q = re.search(r"<user_query>\s*(.*?)\s*</user_query>", txt, flags=re.S)
                    if m_q:
                        txt = m_q.group(1)
                    txt = txt.strip()
                    if not txt:
                        continue
                    if role == "user":
                        user_msgs.append(clean_text(txt, 240))
                    elif role == "assistant":
                        last_assistant = clean_text(txt, 240)
    except Exception:
        pass
    return user_msgs, last_assistant


def list_workbuddy(info: Dict[str, Any], include_archived: bool, only_unformatted: bool) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if info.get("status") != "found":
        return results
    root = Path(info["root"])
    db_path = Path(info["dbPath"])
    tmp_dir = Path(tempfile.mkdtemp(prefix="wb_ro_"))
    try:
        dst = copy_sqlite_for_ro(db_path, tmp_dir, db_path.name)
        conn = sqlite3.connect(str(dst))
        where = "1=1" if include_archived else "deleted_at IS NULL"
        rows = conn.execute(
            f"""
            SELECT id, cwd, title, custom_title, created_at, updated_at
            FROM sessions
            WHERE {where}
            ORDER BY updated_at DESC
            """
        ).fetchall()
        conn.close()

        for sid, cwd, title, custom_title, cat, uat in rows:
            cur_title = str(custom_title or title or "")
            if only_unformatted and FORMATTED_RE.match(cur_title):
                continue
            umsgs, last_a = parse_workbuddy_jsonl(root, str(sid))
            results.append({
                "agent": "workbuddy",
                "id": str(sid),
                "currentTitle": cur_title,
                "currentTags": [],
                "summary": clean_text(title or "", 220),
                "cwdOrProject": str(cwd or ""),
                "createdAt": iso_from_epoch(cat),
                "updatedAt": iso_from_epoch(uat),
                "userTurnCount": len(umsgs),
                "sampledPrompts": sample_prompts(umsgs),
                "lastAssistant": last_a,
                "pathHints": [str(cwd)] if cwd else [],
            })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def apply_workbuddy(info: Dict[str, Any], items: List[Dict[str, Any]], force: bool, backup_root: Optional[Path]) -> Tuple[int, int]:
    if info.get("status") != "found":
        print("[SKIP][workbuddy] WorkBuddy storage not found.", file=sys.stderr)
        return 0, len(items)
    if info.get("runningProcess") and not force:
        print(
            "[BLOCKED][workbuddy] WorkBuddy process is currently running. "
            "Quit WorkBuddy before updating workbuddy.db to prevent SQLite conflicts (or pass --force).",
            file=sys.stderr,
        )
        return 0, len(items)

    db_path = Path(info["dbPath"])
    bdir = backup_files([db_path], "workbuddy", backup_root)
    print(f"[BACKUP][workbuddy] Saved backup to {bdir}")

    ok, fail = 0, 0
    conn = sqlite3.connect(str(db_path), timeout=15)
    try:
        for it in items:
            sid = str(it["id"])
            new_title = str(it["title"])
            try:
                cur = conn.execute(
                    "UPDATE sessions SET custom_title = ?, title = ? WHERE id = ? AND deleted_at IS NULL",
                    (new_title, new_title, sid),
                )
                if cur.rowcount == 0:
                    raise RuntimeError("session id not found")
                actual = conn.execute("SELECT custom_title FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
                if actual != new_title:
                    raise RuntimeError(f"verify mismatch: got '{actual}'")
                print(f"[OK][workbuddy] {sid} -> {new_title}")
                ok += 1
            except Exception as e:
                print(f"[FAIL][workbuddy] {sid} -> {e}", file=sys.stderr)
                fail += 1
        conn.commit()
    finally:
        conn.close()
    return ok, fail


# ---------------------------------------------------------------------------
# Claude Code Adapter (projects/*/<uuid>.jsonl + optional sessions-index.json)
# ---------------------------------------------------------------------------

def locate_claude_session_file(root: Path, sid: str) -> Optional[Path]:
    proj = root / "projects"
    if not proj.is_dir():
        return None
    matches = list(proj.glob(f"*/{sid}.jsonl"))
    return matches[0] if matches else None


def parse_claude_session(jsonl_path: Path) -> Dict[str, Any]:
    user_msgs: List[str] = []
    last_assistant = ""
    custom_title = ""
    cwd = ""
    created_at = ""
    updated_at = ""
    with jsonl_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            ts = obj.get("timestamp")
            if ts:
                if not created_at:
                    created_at = str(ts)
                updated_at = str(ts)
            if not cwd and obj.get("cwd"):
                cwd = str(obj["cwd"])
            t = obj.get("type")
            if t == "custom-title" and obj.get("customTitle"):
                custom_title = str(obj["customTitle"])
            elif t == "user":
                msg = obj.get("message") or {}
                content = msg.get("content") if isinstance(msg, dict) else ""
                txt = ""
                if isinstance(content, str):
                    txt = content
                elif isinstance(content, list):
                    txt = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text")
                txt = txt.strip()
                if txt and not txt.startswith("<command-") and not txt.startswith("<local-command"):
                    user_msgs.append(clean_text(txt, 240))
            elif t == "assistant":
                msg = obj.get("message") or {}
                content = msg.get("content") if isinstance(msg, dict) else ""
                if isinstance(content, list):
                    txt = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text").strip()
                    if txt:
                        last_assistant = clean_text(txt, 240)
    return {
        "customTitle": custom_title,
        "cwd": cwd,
        "createdAt": created_at,
        "updatedAt": updated_at or iso_from_epoch(jsonl_path.stat().st_mtime),
        "userMsgs": user_msgs,
        "lastAssistant": last_assistant,
    }


def list_claude_code(info: Dict[str, Any], include_archived: bool, only_unformatted: bool) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if info.get("status") != "found":
        return results
    proj_dir = Path(info["root"]) / "projects"
    if not proj_dir.is_dir():
        return results

    files = [
        p for p in proj_dir.glob("*/*.jsonl")
        if not p.name.startswith("agent-") and UUID_RE.match(p.stem)
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    for fp in files:
        sid = fp.stem
        parsed = parse_claude_session(fp)
        cur_title = parsed["customTitle"]
        # Fallback check sessions-index.json
        idx_file = fp.parent / "sessions-index.json"
        if not cur_title and idx_file.exists():
            try:
                idx_data = json.loads(idx_file.read_text(encoding="utf-8", errors="replace"))
                for entry in idx_data.get("entries", []):
                    if entry.get("sessionId") == sid:
                        cur_title = str(entry.get("customTitle") or entry.get("summary") or "")
                        break
            except Exception:
                pass
        if only_unformatted and FORMATTED_RE.match(cur_title):
            continue
        umsgs = parsed["userMsgs"]
        results.append({
            "agent": "claude-code",
            "id": sid,
            "currentTitle": cur_title,
            "currentTags": [],
            "summary": umsgs[0] if umsgs else "",
            "cwdOrProject": parsed["cwd"] or fp.parent.name,
            "createdAt": parsed["createdAt"],
            "updatedAt": parsed["updatedAt"],
            "userTurnCount": len(umsgs),
            "sampledPrompts": sample_prompts(umsgs),
            "lastAssistant": parsed["lastAssistant"],
            "pathHints": [parsed["cwd"]] if parsed["cwd"] else [str(fp.parent)],
        })
    return results


def apply_claude_code(info: Dict[str, Any], items: List[Dict[str, Any]], force: bool, backup_root: Optional[Path]) -> Tuple[int, int]:
    if info.get("status") != "found":
        print("[SKIP][claude-code] Claude Code storage not found.", file=sys.stderr)
        return 0, len(items)
    root = Path(info["root"])
    ok, fail = 0, 0
    for it in items:
        sid = str(it["id"])
        new_title = str(it["title"])
        fp = locate_claude_session_file(root, sid)
        if not fp:
            print(f"[FAIL][claude-code] {sid} -> session jsonl not found", file=sys.stderr)
            fail += 1
            continue
        try:
            rec = json.dumps({"type": "custom-title", "customTitle": new_title, "sessionId": sid}, ensure_ascii=False)
            with fp.open("a", encoding="utf-8") as f:
                f.write("\n" + rec + "\n")
            # Also sync sessions-index.json if present
            idx_file = fp.parent / "sessions-index.json"
            if idx_file.exists():
                try:
                    idx_data = json.loads(idx_file.read_text(encoding="utf-8", errors="replace"))
                    changed = False
                    for entry in idx_data.get("entries", []):
                        if entry.get("sessionId") == sid:
                            entry["customTitle"] = new_title
                            changed = True
                    if changed:
                        idx_file.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
            print(f"[OK][claude-code] {sid} -> {new_title}")
            ok += 1
        except Exception as e:
            print(f"[FAIL][claude-code] {sid} -> {e}", file=sys.stderr)
            fail += 1
    return ok, fail


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def fast_count_agent(agent: str, info: Dict[str, Any]) -> Tuple[int, int]:
    """Quickly count (activeCount, unformattedCount) without parsing full transcripts."""
    if agent == "antigravity" and info.get("liveApi"):
        convs: List[Dict[str, Any]] = []
        page_token = ""
        while True:
            req: Dict[str, Any] = {"pageSize": 100, "includeArchived": False}
            if page_token:
                req["pageToken"] = page_token
            resp = ag_api_call("ListConversations", req)
            convs.extend(resp.get("conversations", []))
            page_token = resp.get("nextPageToken", "")
            if not page_token:
                break
        unfmt = sum(1 for c in convs if not FORMATTED_RE.match(str((c.get("annotations") or {}).get("title") or "")))
        return len(convs), unfmt

    if agent == "codex" and info.get("stateDb"):
        tmp_dir = Path(tempfile.mkdtemp(prefix="codex_cnt_"))
        try:
            dst = copy_sqlite_for_ro(Path(info["stateDb"]), tmp_dir, "state.sqlite")
            conn = sqlite3.connect(str(dst))
            rows = conn.execute("SELECT name, title FROM threads WHERE archived = 0 AND thread_source = 'user'").fetchall()
            conn.close()
            unfmt = sum(1 for n, t in rows if not FORMATTED_RE.match(str(n or t or "")))
            return len(rows), unfmt
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if agent == "workbuddy" and info.get("dbPath"):
        tmp_dir = Path(tempfile.mkdtemp(prefix="wb_cnt_"))
        try:
            dst = copy_sqlite_for_ro(Path(info["dbPath"]), tmp_dir, "wb.db")
            conn = sqlite3.connect(str(dst))
            rows = conn.execute("SELECT custom_title, title FROM sessions WHERE deleted_at IS NULL").fetchall()
            conn.close()
            unfmt = sum(1 for ct, t in rows if not FORMATTED_RE.match(str(ct or t or "")))
            return len(rows), unfmt
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    all_items = list_for_agent(agent, info, include_archived=False, only_unformatted=False)
    unfmt = sum(1 for x in all_items if not FORMATTED_RE.match(x.get("currentTitle") or ""))
    return len(all_items), unfmt


def cmd_discover(args: argparse.Namespace) -> int:
    overrides = parse_root_overrides(args.root)
    res = discover_all(overrides)
    for agent, info in res.items():
        if info["status"] == "found":
            try:
                active_cnt, unfmt_cnt = fast_count_agent(agent, info)
                info["activeCount"] = active_cnt
                info["unformattedCount"] = unfmt_cnt
            except Exception as e:
                info["inspectError"] = str(e)

    if args.save_paths and overrides:
        cfg = load_user_config()
        roots = cfg.get("roots") or {}
        for k, v in overrides.items():
            if res[k]["status"] == "found":
                roots[k] = res[k]["root"] or v
            else:
                print(f"[WARN] Refusing to save unverified path for {k}: {v}", file=sys.stderr)
        cfg["roots"] = roots
        save_user_config(cfg)
        print(f"Saved verified custom paths to {CONFIG_PATH}", file=sys.stderr)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def list_for_agent(agent: str, info: Dict[str, Any], include_archived: bool, only_unformatted: bool) -> List[Dict[str, Any]]:
    if agent == "antigravity":
        return list_antigravity(info, include_archived, only_unformatted)
    if agent == "codex":
        return list_codex(info, include_archived, only_unformatted)
    if agent == "workbuddy":
        return list_workbuddy(info, include_archived, only_unformatted)
    if agent == "claude-code":
        return list_claude_code(info, include_archived, only_unformatted)
    return []


def cmd_list(args: argparse.Namespace) -> int:
    overrides = parse_root_overrides(args.root)
    disc = discover_all(overrides)
    target_agents = ALL_AGENTS if args.agents.lower() == "all" else [a.strip().lower() for a in args.agents.split(",") if a.strip()]

    items: List[Dict[str, Any]] = []
    for ag in target_agents:
        if ag not in disc:
            print(f"[WARN] Unknown agent: {ag}", file=sys.stderr)
            continue
        info = disc[ag]
        if info["status"] != "found":
            print(f"[INFO] {ag}: not_found (skipping; see discovery guide if installed elsewhere)", file=sys.stderr)
            continue
        items.extend(list_for_agent(ag, info, include_archived=args.include_archived, only_unformatted=args.only_unformatted))

    out_text = json.dumps(items, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_text, encoding="utf-8")
        print(f"Exported {len(items)} conversations across {target_agents} to {out_path}")
    else:
        print(out_text)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan)
    if not plan_path.exists():
        print(f"Plan file not found: {plan_path}", file=sys.stderr)
        return 1
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, list) or not plan:
        print("Plan is empty. Nothing to do.")
        return 0

    if not args.apply:
        print(f"=== DRY RUN PREVIEW ({len(plan)} items) ===")
        for i, it in enumerate(plan, 1):
            tags = ", ".join(it.get("tags") or [])
            tag_str = f" [Tags: {tags}]" if tags else ""
            print(f"{i:2d}. [{it.get('agent')}] {it.get('id')} -> {it.get('title')}{tag_str}")
        print("\nPass --apply to execute these updates.")
        return 0

    overrides = parse_root_overrides(args.root)
    disc = discover_all(overrides)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for it in plan:
        ag = str(it.get("agent", "")).lower()
        grouped.setdefault(ag, []).append(it)

    backup_root = Path(args.backup_dir) if args.backup_dir else None
    total_ok, total_fail = 0, 0
    for ag, grp in grouped.items():
        if ag not in disc:
            print(f"[WARN] Unknown agent '{ag}', skipping {len(grp)} items.", file=sys.stderr)
            total_fail += len(grp)
            continue
        info = disc[ag]
        if ag == "antigravity":
            o, f = apply_antigravity(info, grp, args.force, backup_root)
        elif ag == "codex":
            o, f = apply_codex(info, grp, args.force, backup_root)
        elif ag == "workbuddy":
            o, f = apply_workbuddy(info, grp, args.force, backup_root)
        elif ag == "claude-code":
            o, f = apply_claude_code(info, grp, args.force, backup_root)
        else:
            o, f = 0, len(grp)
        total_ok += o
        total_fail += f

    print(f"\nDone. Succeeded: {total_ok}, Failed/Skipped: {total_fail}")
    return 0 if total_fail == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Universal Cross-Agent Conversation Organizer")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover installed agents and verify storage fingerprints")
    p_disc.add_argument("--root", action="append", help="Override agent root, e.g. --root codex=/custom/path")
    p_disc.add_argument("--save-paths", action="store_true", help="Save verified --root overrides to ~/.conversation-organizer.json")
    p_disc.set_defaults(func=cmd_discover)

    p_list = sub.add_parser("list", help="List conversations with multi-turn context")
    p_list.add_argument("--agents", default="all", help="Comma-separated agents or 'all'")
    p_list.add_argument("--only-unformatted", action="store_true", help="Only return conversations not matching 【分类】...")
    p_list.add_argument("--include-archived", action="store_true", help="Include archived/deleted conversations")
    p_list.add_argument("--root", action="append", help="Override agent root")
    p_list.add_argument("--out", default="", help="Write JSON output to file")
    p_list.set_defaults(func=cmd_list)

    p_apply = sub.add_parser("apply", help="Preview or apply rename plan JSON")
    p_apply.add_argument("--plan", required=True, help="Path to UTF-8 JSON array of {agent, id, title, tags}")
    p_apply.add_argument("--apply", action="store_true", help="Execute updates (default is dry-run preview)")
    p_apply.add_argument("--force", action="store_true", help="Proceed even if desktop app process is detected running")
    p_apply.add_argument("--backup-dir", default="", help="Custom backup root directory")
    p_apply.add_argument("--root", action="append", help="Override agent root")
    p_apply.set_defaults(func=cmd_apply)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
