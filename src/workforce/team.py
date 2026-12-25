# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The shared task queue. A handoff transfers work, never an approval."""
from datetime import datetime, timezone
import json
from pathlib import PurePosixPath
from .autonomy import ALL_AGENTS, common, registered, running, transaction, safe_name
from .audit import audit
from .session import SessionError

COMMANDS = ("task-assign","task-claim","task-status","review-request","review-result",
            "lane-check","handoff","escalate","team-status")


def register(commands):
    for cmd in COMMANDS:
        p = commands.add_parser(cmd)
        common(p)
        if cmd not in ("team-status","lane-check"):
            p.add_argument("task")
        if cmd in ("task-assign","handoff","review-request"):
            p.add_argument("--to",choices=ALL_AGENTS,required=True)
        if cmd in ("task-assign","task-claim","lane-check"):
            p.add_argument("--area",action="append",default=[])
        if cmd == "task-status":
            p.add_argument("--state",choices=("active","blocked","done"))
        if cmd == "review-result":
            p.add_argument("--result",choices=("passed","changes"),required=True)
        if cmd not in ("team-status","lane-check"):
            p.add_argument("--note",required=cmd in ("review-request","review-result","escalate","handoff","task-assign"))


def area(value):
    path = PurePosixPath(value.strip().replace(chr(92),"/").casefold())
    if path.is_absolute() or ".." in path.parts or not path.parts or ":" in str(path):
        raise SessionError("Use a relative project path.")
    return str(path)


def overlap(left,right):
    return any(a==b or a.startswith(b+"/") or b.startswith(a+"/") for a in left for b in right)


def rows(db, project):
    db.execute("""CREATE TABLE IF NOT EXISTS tasks (
        project TEXT, id TEXT, data TEXT, PRIMARY KEY(project,id))""")
    return {k:json.loads(v) for k,v in db.execute("SELECT id,data FROM tasks WHERE project=?",(project,))}


def conflicts(tasks,areas,exclude=None):
    return [k for k,t in tasks.items() if k!=exclude and t["state"]!="done" and overlap(t["areas"],areas)]


def check_push(project,agent,paths):
    with transaction() as db:
        tasks = rows(db,project)
        other = {k:t for k,t in tasks.items() if t["owner"]!=agent}
        if conflicts(other,[area(p) for p in paths]):
            raise SessionError("Another agent has reserved an overlapping area. Run team-status.")


def run(a):
    agent,cmd = a.agent,a.command
    _,target = registered(agent,a.project)
    areas = sorted(set(area(x) for x in getattr(a,"area",[])))
    note = getattr(a,"note",None)
    if note is not None and (not note.strip() or len(note)>1200):
        raise SessionError("Use a brief nonempty note up to 1200 characters.")
    if hasattr(a,"to"):
        registered(a.to,a.project)
        if a.to==agent:
            raise SessionError("Choose a different agent.")
    with transaction() as db:
        tasks = rows(db,a.project)
        if cmd=="team-status":
            print(json.dumps(list(tasks.values()),indent=2))
            return 0
        if cmd=="lane-check":
            print(json.dumps(conflicts(tasks,areas) if areas else
                {k:conflicts(tasks,t["areas"],k) for k,t in tasks.items() if t["state"]!="done"}))
            return 0
        safe_name(a.task)
        t = tasks.get(a.task)
        if cmd=="task-status" and not a.state and not note:
            if not t:
                raise SessionError("Unknown task.")
            print(json.dumps(t))
            return 0
        running()
        if not t:
            if cmd not in ("task-claim","task-assign") or not areas:
                raise SessionError("Create a task with at least one --area.")
            if conflicts(tasks,areas):
                raise SessionError("Overlapping task. Use lane-check.")
            t = dict(id=a.task,owner=getattr(a,"to",agent),areas=areas,reviewer=None,
                     state="assigned" if cmd=="task-assign" else "active",history=[])
        elif cmd=="review-result":
            if agent!=t["reviewer"] or agent==t["owner"] or t["state"]!="review":
                raise SessionError("Only the requested independent reviewer may respond.")
            t.update(state="active",reviewer=None,review=a.result)
        elif t["owner"]!=agent or cmd=="task-assign" or t["state"]=="done":
            raise SessionError("Task already reserved or complete.")
        elif t["state"]=="review" and cmd!="escalate":
            raise SessionError("Review pending.")
        elif cmd=="task-claim":
            if t["state"]!="assigned" or (areas and areas!=t["areas"]):
                raise SessionError("Existing reservation differs or is already claimed.")
            t["state"]="active"
        elif cmd=="handoff":
            t.update(owner=a.to,state="assigned",reviewer=None)
        elif cmd=="escalate":
            t.update(state="blocked",reviewer=None)
        elif cmd=="review-request":
            if any(e["agent"]==a.to and e["cmd"] in ("task-claim","task-status","handoff") for e in t["history"]):
                raise SessionError("Choose an independent reviewer.")
            t.update(state="review",reviewer=a.to,review=None)
        elif cmd=="task-status" and a.state:
            t["state"]=a.state
        if note:
            t["note"]=note
        t["history"].append(dict(agent=agent,cmd=cmd,time=datetime.now(timezone.utc).isoformat(),
                                 note=note,state=t["state"],owner=t["owner"],reviewer=t["reviewer"],
                                 result=getattr(a,"result",None)))
        db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?)",(a.project,a.task,json.dumps(t)))
        audit(agent,cmd,target["repository"],"recorded",task=a.task)
        print(json.dumps(t))
    return 0
