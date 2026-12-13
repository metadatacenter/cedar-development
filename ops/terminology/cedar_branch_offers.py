#!/usr/bin/env python3
"""Compare local retrieval, a typed query and exact verification for a single pinned branch."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection
import json
from pathlib import Path

from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import digest, encoded, file_digest


def local(route, payload):
    # Never send research inputs to another host, a proxy or a redirect.
    connection = HTTPConnection("127.0.0.1", 9004, timeout=30)
    try:
        connection.request("POST", "/bioportal/" + route, body=encoded(payload).encode(),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"{route} unavailable (HTTP {response.status})")
        return json.loads(response.read())
    finally:
        connection.close()


def walk(post, constraints, query, limit=100, budget=25000):
    """Keep the order returned by the server. A truncated or drifting response cannot prove absence."""
    if not 1 <= limit <= 500 or budget < 1:
        raise ValueError("Invalid page size or budget")
    route = "integrated-retrieve" if query is None else "integrated-search"
    request = dict(valueConstraints=constraints, limit=limit)
    if query is not None:
        request["inputText"] = query
    items = []
    total = None
    while True:
        page = post(route, dict(**request, offset=len(items)))
        rows, count = page["collection"], page.get("totalCount")
        if (type(count) is not int or count < 0 or (total is not None and total != count)
                or page.get("currentOffset") != len(items) or not isinstance(rows, list) or len(rows) > limit
                or len(rows) + len(items) > count):
            raise ValueError("Inconsistent paging metadata")
        total = count
        for entry in rows:
            iri = entry.get("@id")
            if not isinstance(iri, str) or not iri:
                raise ValueError("Missing offer identifier")
            items.append(iri)
        if len(items) != len(set(items)):
            raise ValueError("Duplicate IRI in single-branch results")
        if page.get("countCapped") or total > budget:
            return dict(status="partial", reported=total, identifiers=items)
        if len(items) == total:
            return dict(status="complete", reported=total, identifiers=items)
        if not rows:
            raise ValueError("Premature empty page")


def compare(page, expansion, root):
    ids = set(page["identifiers"])
    complete = page["status"] == "complete"
    valid = expansion["status"] == "complete"
    return dict(rootReturned=True if root in ids else False if complete else None,
                returnedOutsidePolicy=sorted(ids - expansion["members"].keys()) if valid else None,
                membersNotReturned=sorted(expansion["members"].keys() - ids) if complete and valid else None)


def capture(catalog, jar, acronym, version, root, query, depth):
    if not query.strip() or depth < 0:
        raise ValueError("Specify a search query and a nonnegative depth")
    release = snapshot(catalog, acronym, version)
    evaluator_id = file_digest(jar)
    branch = dict(acronym=acronym, uri=root, version=version, maxDepth=depth)
    vc = dict(branches=[branch], classes=[], ontologies=[], valueSets=[])
    pages = dict(retrieve=walk(local, vc, None), search=walk(local, vc, query))
    check = local("validate-term", dict(valueConstraints=vc, termIri=root))
    if check.get("iri") != root:
        raise ValueError("Mismatched verification response")
    policies = {}
    with evaluator(jar, catalog, [acronym]) as request:
        for policy in ("DESCENDANTS", "INCLUSIVE"):
            expansion = request(constraints=vc, before={acronym: version}, policy=policy, probes=[root])["before"]
            policies[policy] = dict(status=expansion["status"], diagnostics=expansion["diagnostics"],
                                    enumerated=len(expansion["members"]), root=expansion["checks"][root],
                                    **{k: compare(page, expansion, root) for k, page in pages.items()})
    if release != snapshot(catalog, acronym, version) or file_digest(jar) != evaluator_id:
        raise ValueError("Local inputs changed during comparison")
    inputs = dict(release=release, constraints=vc, query=query, evaluator=evaluator_id,
                  reader=file_digest(Path(__file__)), endpoint="http://127.0.0.1:9004/bioportal")
    return dict(inputs=inputs, pages=pages, verification=check, policies=policies,
                offersDigest=digest(encoded(pages).encode()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("catalog", "jar"):
        parser.add_argument("--" + flag, type=Path, required=True)
    for flag in ("acronym", "version", "root", "query"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--depth", type=int, default=0)
    print(encoded(capture(**vars(parser.parse_args()))))
