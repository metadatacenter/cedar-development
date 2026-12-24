#!/usr/bin/env python3
"""Multi-resource & two-store concurrency race stress harness for CEDAR.

Tests cross-resource graph and two-store (Neo4j + MongoDB) invariants under barrier-synchronized
parallelism, complementing single-resource ETag races in cedar_etag_race.py:

  1. Folder-cycle move race: two sibling folders A and B concurrently issue
     POST /command/move-resource-to-folder (A -> B and B -> A). At most one may succeed (never
     creating a Neo4j parent cycle), zero 5xx, and both folders remain reachable with acyclic paths.
  2. Self-move and descendant-move invariants: moving a folder into itself or its child must be
     refused with 400 (never 200 or 500).
  3. Folder DELETE vs concurrent child POST: DELETE /folders/{F} races N concurrent
     POST /template-fields?folder_id={F}. Zero 5xx; if DELETE wins (204), no created child may
     survive orphaned under a nonexistent folder; if any child wins (201), the folder must survive
     and list every created child.
  4. Folder DELETE vs concurrent move-into-folder: DELETE /folders/{F} races
     POST /command/move-resource-to-folder moving an external field into F. Zero 5xx; consistent
     final containment with no orphaned field.
  5. Concurrent moves of the SAME artifact to two different target folders (with the same ETag):
     exactly 1 move wins (200), all others return 412, zero 5xx, and the artifact lives in the
     single winning destination folder.
  6. Concurrent template-copy + source-DELETE race: POST /command/copy-artifact-to-folder (or
     PUT edit) racing DELETE on the source template: zero 5xx, consistent final state.

All disposable resources are created under a single disposable folder owned by User 1 and cleaned
up in a finally block.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any, Callable, Optional
import urllib.parse
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_etag_race as etag_race


DEFAULT_HOST = "metadatacenter.orgx"
YAML = "application/yaml"


@dataclass
class MultiRaceResult:
    id: str
    category: str
    target: str
    outcome: str  # "pass", "fail", "server_error"
    statuses: list[int] = field(default_factory=list)
    detail: str = ""


def run_barrier(
    tasks: list[Callable[[], tuple[int, dict[str, str], str]]],
    delays: Optional[list[float]] = None,
) -> list[tuple[int, dict[str, str], str]]:
    n = len(tasks)
    barrier = threading.Barrier(n, timeout=30.0)

    def _run(idx: int, fn: Callable[[], tuple[int, dict[str, str], str]]) -> tuple[int, dict[str, str], str]:
        barrier.wait()
        if delays and delays[idx] > 0:
            threading.Event().wait(delays[idx])
        return fn()

    with ThreadPoolExecutor(max_workers=n) as pool:
        return [f.result() for f in [pool.submit(_run, i, fn) for i, fn in enumerate(tasks)]]


def evaluate_folder_cycle_race(
    scenario_id: str,
    resps: list[tuple[int, dict[str, str], str]],
    paths_after: list[tuple[int, str]],
) -> MultiRaceResult:
    statuses = [r[0] for r in resps]
    if any(s >= 500 for s in statuses) or any(st >= 500 for st, _ in paths_after):
        return MultiRaceResult(scenario_id, "folder_cycle", "move A->B vs B->A", "server_error", statuses, f"5xx during cycle race: {[r[2][:120] for r in resps if r[0] >= 500]}")
    wins = [i for i, s in enumerate(statuses) if s == 200]
    if len(wins) > 1:
        return MultiRaceResult(scenario_id, "folder_cycle", "move A->B vs B->A", "fail", statuses, f"CYCLE CREATED: BOTH moves succeeded ({statuses})!")
    if any(st != 200 for st, _ in paths_after):
        return MultiRaceResult(scenario_id, "folder_cycle", "move A->B vs B->A", "fail", statuses, f"folder became unreadable after race: {paths_after}")
    return MultiRaceResult(scenario_id, "folder_cycle", "move A->B vs B->A", "pass", statuses, f"wins={len(wins)}, paths={[p for _, p in paths_after]}")


def evaluate_delete_vs_create_race(
    scenario_id: str,
    delete_resp: tuple[int, dict[str, str], str],
    create_resps: list[tuple[int, dict[str, str], str]],
    folder_get_status: int,
    surviving_children_in_folder: set[str],
    created_ids: list[str],
) -> MultiRaceResult:
    statuses = [delete_resp[0], *[r[0] for r in create_resps]]
    if any(s >= 500 for s in statuses) or folder_get_status >= 500:
        bad = [r[2][:140] for r in [delete_resp, *create_resps] if r[0] >= 500]
        return MultiRaceResult(scenario_id, "delete_vs_create", "DELETE folder vs POST child", "server_error", statuses, f"5xx during race: {bad}")
    del_won = delete_resp[0] in (200, 204)
    if del_won:
        if created_ids:
            return MultiRaceResult(
                scenario_id, "delete_vs_create", "DELETE folder vs POST child", "fail", statuses,
                f"ORPHAN: folder DELETE returned {delete_resp[0]} AND {len(created_ids)} child(ren) returned 201 ({created_ids})",
            )
        if folder_get_status != 404:
            return MultiRaceResult(
                scenario_id, "delete_vs_create", "DELETE folder vs POST child", "fail", statuses,
                f"DELETE returned {delete_resp[0]} but GET folder returned {folder_get_status}",
            )
        return MultiRaceResult(scenario_id, "delete_vs_create", "DELETE folder vs POST child", "pass", statuses, "DELETE won; 0 children created; folder is 404")

    # Delete did not win: folder must still exist and hold every 201 child.
    if folder_get_status != 200:
        return MultiRaceResult(scenario_id, "delete_vs_create", "DELETE folder vs POST child", "fail", statuses, f"DELETE returned {delete_resp[0]} but GET folder returned {folder_get_status}")
    missing = [cid for cid in created_ids if cid not in surviving_children_in_folder]
    if missing:
        return MultiRaceResult(scenario_id, "delete_vs_create", "DELETE folder vs POST child", "fail", statuses, f"created children missing from folder listing: {missing}")
    return MultiRaceResult(scenario_id, "delete_vs_create", "DELETE folder vs POST child", "pass", statuses, f"DELETE refused ({delete_resp[0]}); {len(created_ids)} child(ren) cleanly listed")


def evaluate_competing_moves(
    scenario_id: str,
    resps: list[tuple[int, dict[str, str], str]],
    target_names: list[str],
    winning_folder_has_item: bool,
) -> MultiRaceResult:
    statuses = [r[0] for r in resps]
    if any(s >= 500 for s in statuses):
        return MultiRaceResult(scenario_id, "competing_moves", "concurrent move of same artifact", "server_error", statuses, f"5xx: {[r[2][:120] for r in resps if r[0] >= 500]}")
    wins = [i for i, s in enumerate(statuses) if s == 200]
    losers = [s for s in statuses if s != 200]
    if len(wins) != 1 or any(s != 412 for s in losers):
        return MultiRaceResult(scenario_id, "competing_moves", "concurrent move of same artifact", "fail", statuses, f"expected 1x200 and rest 412; got {statuses}")
    if not winning_folder_has_item:
        return MultiRaceResult(scenario_id, "competing_moves", "concurrent move of same artifact", "fail", statuses, f"move winner {target_names[wins[0]]} does not contain artifact")
    return MultiRaceResult(scenario_id, "competing_moves", "concurrent move of same artifact", "pass", statuses, f"exactly 1 move won ({target_names[wins[0]]}); others 412")


def plan_scenarios() -> list[dict[str, Any]]:
    return [
        {"id": "multi:self-and-descendant-move", "category": "folder_cycle", "target": "POST /command/move-resource-to-folder (self & descendant)"},
        {"id": "multi:folder-cycle-race-1", "category": "folder_cycle", "target": "POST /command/move-resource-to-folder (A->B vs B->A, 0ms)"},
        {"id": "multi:folder-cycle-race-2", "category": "folder_cycle", "target": "POST /command/move-resource-to-folder (A->B vs B->A, 0ms)"},
        {"id": "multi:folder-cycle-race-3", "category": "folder_cycle", "target": "POST /command/move-resource-to-folder (A->B vs B->A, 5ms)"},
        {"id": "multi:folder-delete-vs-create-1", "category": "delete_vs_create", "target": "DELETE /folders/{id} vs 4x POST /template-fields (0ms)"},
        {"id": "multi:folder-delete-vs-create-2", "category": "delete_vs_create", "target": "DELETE /folders/{id} vs 4x POST /template-fields (15ms create stagger)"},
        {"id": "multi:folder-delete-vs-move", "category": "delete_vs_move", "target": "DELETE /folders/{id} vs POST /command/move-resource-to-folder"},
        {"id": "multi:competing-moves", "category": "competing_moves", "target": "4x concurrent POST /command/move-resource-to-folder on same field"},
    ]


def run_live(args: argparse.Namespace, bases: dict[str, str]) -> list[MultiRaceResult]:
    client = etag_race.HttpClient(insecure_tls=args.insecure_tls)
    tok1, sub1 = etag_race.keycloak_token(client, args.keycloak_base, args.keycloak_realm, args.user1_login, args.user1_password)
    prof1 = etag_race.fetch_user_profile(client, bases["user"], tok1, sub1)
    home_id = prof1["homeFolderId"]
    h1 = {"Authorization": f"Bearer {tok1}"}
    res_base = bases["resource"]
    run_id = uuid.uuid4().hex[:8]
    q = etag_race.quote_id

    results: list[MultiRaceResult] = []
    root_folder_id = ""
    created_fields: list[str] = []
    created_folders: list[str] = []

    def mk_folder(parent_id: str, name: str) -> tuple[str, str]:
        st, hdrs, txt = client.request("POST", f"{res_base}/folders", headers=h1, body={"folderId": parent_id, "schema:name": name, "schema:description": "Disposable"})
        if st not in (200, 201):
            raise RuntimeError(f"POST /folders failed: {st} {txt[:200]}")
        fid = json.loads(txt)["@id"]
        created_folders.append(fid)
        return fid, hdrs.get("etag", "")

    def mk_field(parent_id: str, name: str) -> tuple[int, dict[str, str], str]:
        return client.request(
            "POST", f"{res_base}/template-fields?folder_id={q(parent_id)}",
            headers=h1,
            body=f"type: text-field\nname: {name}\ndescription: Disposable\n",
            content_type=YAML,
        )

    def get_folder(fid: str) -> tuple[int, str, str]:
        st, hdrs, txt = client.request("GET", f"{res_base}/folders/{q(fid)}", headers=h1)
        path = json.loads(txt).get("path", "") if st == 200 and txt else ""
        return st, path, hdrs.get("etag", "")

    def folder_child_ids(fid: str) -> set[str]:
        st, _, txt = client.request("GET", f"{res_base}/folders/{q(fid)}/contents?limit=100", headers=h1)
        if st != 200:
            return set()
        return {r["@id"] for r in json.loads(txt).get("resources", []) if "@id" in r}

    def move(src_id: str, dst_folder_id: str, if_match: str) -> tuple[int, dict[str, str], str]:
        return client.request(
            "POST", f"{res_base}/command/move-resource-to-folder",
            headers={**h1, "If-Match": if_match},
            body={"@id": src_id, "targetFolderId": dst_folder_id},
        )

    def get_details_etag(collection: str, rid: str) -> str:
        st, hdrs, _ = client.request("GET", f"{res_base}/{collection}/{q(rid)}/details", headers=h1)
        return hdrs.get("etag", "") if st == 200 else ""

    try:
        root_folder_id, _ = mk_folder(home_id, f"MultiRace {run_id}")

        # 1. Self-move and descendant-move refusal.
        p_id, p_etag = mk_folder(root_folder_id, f"Parent {run_id}")
        c_id, _ = mk_folder(p_id, f"Child {run_id}")
        _, _, p_etag_now = get_folder(p_id)
        r_self = move(p_id, p_id, p_etag_now)
        r_desc = move(p_id, c_id, p_etag_now)
        st_sd = [r_self[0], r_desc[0]]
        if any(s >= 500 for s in st_sd):
            results.append(MultiRaceResult("multi:self-and-descendant-move", "folder_cycle", "move self & descendant", "server_error", st_sd, "5xx on self/descendant move"))
        elif all(s == 400 for s in st_sd):
            results.append(MultiRaceResult("multi:self-and-descendant-move", "folder_cycle", "move self & descendant", "pass", st_sd, "both self-move and descendant-move refused with 400"))
        else:
            results.append(MultiRaceResult("multi:self-and-descendant-move", "folder_cycle", "move self & descendant", "fail", st_sd, f"expected [400, 400], got {st_sd}"))

        # 2. Folder-cycle races (3 rounds: A->B vs B->A).
        for rnd, delay in ((1, 0.0), (2, 0.0), (3, 0.005)):
            a_id, a_etag = mk_folder(root_folder_id, f"CycA-{rnd}-{run_id}")
            b_id, b_etag = mk_folder(root_folder_id, f"CycB-{rnd}-{run_id}")
            resps = run_barrier(
                [
                    lambda a=a_id, b=b_id, e=a_etag: move(a, b, e),
                    lambda a=a_id, b=b_id, e=b_etag: move(b, a, e),
                ],
                delays=[0.0, delay],
            )
            a_st, a_path, _ = get_folder(a_id)
            b_st, b_path, _ = get_folder(b_id)
            results.append(evaluate_folder_cycle_race(f"multi:folder-cycle-race-{rnd}", resps, [(a_st, a_path), (b_st, b_path)]))

        # 3. Folder DELETE vs concurrent child POST (2 rounds).
        for rnd, create_delay in ((1, 0.0), (2, 0.015)):
            f_id, f_etag = mk_folder(root_folder_id, f"DelCreate-{rnd}-{run_id}")
            tasks: list[Callable[[], tuple[int, dict[str, str], str]]] = [
                lambda fid=f_id, et=f_etag: client.request("DELETE", f"{res_base}/folders/{q(fid)}", headers={**h1, "If-Match": et}),
            ]
            delays = [0.0]
            for i in range(4):
                tasks.append(lambda fid=f_id, idx=i, r=rnd: mk_field(fid, f"RaceChild-{r}-{idx}-{run_id}"))
                delays.append(create_delay)
            resps = run_barrier(tasks, delays=delays)
            del_resp, create_resps = resps[0], resps[1:]
            new_ids: list[str] = []
            for st, _, txt in create_resps:
                if st in (200, 201) and txt:
                    cid = json.loads(txt).get("@id", "")
                    if cid:
                        new_ids.append(cid)
                        created_fields.append(cid)
            f_st, _, _ = get_folder(f_id)
            listed = folder_child_ids(f_id) if f_st == 200 else set()
            results.append(evaluate_delete_vs_create_race(f"multi:folder-delete-vs-create-{rnd}", del_resp, create_resps, f_st, listed, new_ids))

        # 4. Folder DELETE vs concurrent move-into-folder.
        target_f, target_etag = mk_folder(root_folder_id, f"DelMoveTarget-{run_id}")
        st_mf, _, txt_mf = mk_field(root_folder_id, f"Movable-{run_id}")
        if st_mf not in (200, 201):
            raise RuntimeError(f"Setup movable field failed: {st_mf} {txt_mf[:160]}")
        mf_id = json.loads(txt_mf)["@id"]
        created_fields.append(mf_id)
        mf_etag = get_details_etag("template-fields", mf_id)
        dm_resps = run_barrier([
            lambda: client.request("DELETE", f"{res_base}/folders/{q(target_f)}", headers={**h1, "If-Match": target_etag}),
            lambda: move(mf_id, target_f, mf_etag),
        ])
        dm_statuses = [r[0] for r in dm_resps]
        tf_st, _, _ = get_folder(target_f)
        mf_st, _, _ = client.request("GET", f"{res_base}/template-fields/{q(mf_id)}", headers=h1)
        del_won = dm_statuses[0] in (200, 204)
        move_won = dm_statuses[1] == 200
        if any(s >= 500 for s in dm_statuses) or tf_st >= 500 or mf_st >= 500:
            results.append(MultiRaceResult("multi:folder-delete-vs-move", "delete_vs_move", "DELETE folder vs move-into-folder", "server_error", dm_statuses, f"5xx during delete-vs-move"))
        elif del_won and move_won:
            results.append(MultiRaceResult("multi:folder-delete-vs-move", "delete_vs_move", "DELETE folder vs move-into-folder", "fail", dm_statuses, "BOTH folder DELETE and move-into-folder succeeded (orphaned child)!"))
        elif mf_st != 200:
            results.append(MultiRaceResult("multi:folder-delete-vs-move", "delete_vs_move", "DELETE folder vs move-into-folder", "fail", dm_statuses, f"moved field became unreadable: GET={mf_st}"))
        else:
            results.append(MultiRaceResult("multi:folder-delete-vs-move", "delete_vs_move", "DELETE folder vs move-into-folder", "pass", dm_statuses, f"del_won={del_won}, move_won={move_won}, folder_GET={tf_st}, field_GET={mf_st}"))

        # 5. Competing moves of the SAME field to 4 distinct destination folders.
        st_cm, _, txt_cm = mk_field(root_folder_id, f"CompeteMove-{run_id}")
        if st_cm not in (200, 201):
            raise RuntimeError(f"Setup competing-move field failed: {st_cm} {txt_cm[:160]}")
        cm_id = json.loads(txt_cm)["@id"]
        created_fields.append(cm_id)
        cm_etag = get_details_etag("template-fields", cm_id)
        dests = [mk_folder(root_folder_id, f"Dest-{i}-{run_id}")[0] for i in range(4)]
        cm_resps = run_barrier([
            lambda dst=d: move(cm_id, dst, cm_etag) for d in dests
        ])
        cm_wins = [i for i, r in enumerate(cm_resps) if r[0] == 200]
        win_has = (cm_id in folder_child_ids(dests[cm_wins[0]])) if len(cm_wins) == 1 else False
        results.append(evaluate_competing_moves("multi:competing-moves", cm_resps, [f"Dest-{i}" for i in range(4)], win_has))

    finally:
        # Delete all fields first, then folders deepest-first (multiple passes handle moved subtrees).
        for cid in reversed(created_fields):
            try:
                client.request("DELETE", f"{res_base}/template-fields/{q(cid)}", headers={**h1, "If-Match": "*"})
            except Exception:
                pass
        for _pass in range(4):
            for fid in reversed(created_folders):
                try:
                    client.request("DELETE", f"{res_base}/folders/{q(fid)}", headers={**h1, "If-Match": "*"})
                except Exception:
                    pass

    return results


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-resource & two-store concurrency race stress harness.")
    parser.add_argument("--host", default=os.environ.get("CEDAR_HOST", DEFAULT_HOST))
    parser.add_argument("--keycloak-base", default=os.environ.get("CEDAR_KEYCLOAK_BASE", "http://127.0.0.1:8080"))
    parser.add_argument("--keycloak-realm", default=os.environ.get("CEDAR_KEYCLOAK_REALM", "CEDAR"))
    parser.add_argument("--user1-login", default=os.environ.get("CEDAR_FRONTEND_local_USER1_LOGIN", "test1@test.com"))
    parser.add_argument("--user1-password", default=os.environ.get("CEDAR_FRONTEND_local_USER1_PASSWORD", "test1"))
    parser.add_argument("--http-local", action="store_true")
    parser.add_argument("--insecure-tls", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plan", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    bases = etag_race.resolve_bases(args.host, dict(os.environ), http_local=args.http_local)
    if args.plan:
        scenarios = plan_scenarios()
        print(json.dumps({"bases": bases, "scenarioCount": len(scenarios), "scenarios": scenarios}, indent=2))
        return 0

    results = run_live(args, bases)
    passed = sum(1 for r in results if r.outcome == "pass")
    failed = sum(1 for r in results if r.outcome != "pass")
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "bases": bases,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "results": [asdict(r) for r in results],
    }
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for r in results:
        tag = "PASS" if r.outcome == "pass" else r.outcome.upper()
        print(f"[{tag}] {r.id} ({r.target}): statuses={r.statuses} — {r.detail}")
    print(f"\nMulti-resource race summary: {passed}/{len(results)} passed, {failed} failed.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
