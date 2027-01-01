"""Unit tests for the cross-tenant BOLA/IDOR replay harness."""

import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_bola_replay as bola

HOST = "metadatacenter.orgx"
BASES = bola.resolve_service_bases(HOST, {}, use_http_local=True)
U1 = "https://metadatacenter.org/users/00000000-0000-0000-0000-000000000001"
U2 = "https://metadatacenter.org/users/00000000-0000-0000-0000-000000000002"


def plan(*extra: str) -> dict:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = bola.main(["--plan", *extra])
    assert rc == 0
    return json.loads(buf.getvalue())


def path_of(url: str) -> str:
    """The URL's path, still percent-encoded, as the harness built it."""
    return urllib.parse.urlparse(url).path


def identity() -> bola.MintedResources:
    """Two users with home folders, and a zero-grant set, as mint_resources leaves them."""
    res = bola.placeholder_resources(HOST)
    res.run_id = "unit"
    res.viewer = {}
    res.viewer_container_id = ""
    res.viewer_inclusion_request = {}
    res.revocation_group_id = ""
    res.revocation = {}
    return res


@dataclass
class Call:
    method: str
    url: str
    headers: dict
    body: Any
    content_type: Optional[str]


@dataclass
class FakeCedar:
    """An in-memory stand-in for the resource and group servers, on the paths the harness mints through."""

    # Collections whose grants are accepted but silently do nothing.
    ignore_grants_on: tuple = ()
    calls: list = field(default_factory=list)
    acls: dict = field(default_factory=dict)
    embedded_templates: list = field(default_factory=list)
    counter: int = 0

    def request(self, method, url, *, headers=None, body=None, content_type=None):
        self.calls.append(Call(method, url, dict(headers or {}), body, content_type))
        path = path_of(url)
        segments = path.strip("/").split("/")
        if method == "POST" and len(segments) == 1:
            self.counter += 1
            iri = f"https://repo.{HOST}/{segments[0]}/00000000-0000-0000-0000-{self.counter:012d}"
            if segments[0] == "templates" and isinstance(body, dict):
                self.embedded_templates.append(iri)
            return 201, {}, json.dumps({"@id": iri})
        if method == "POST" and path == "/inclusion-subgraphs/query":
            templates = {tid: {"@id": tid, "operation": "none"} for tid in self.embedded_templates}
            return 200, {}, json.dumps({"@id": body["@id"], "elements": {}, "templates": templates})
        if path.endswith("/permissions"):
            if method == "GET":
                return 200, {"etag": '"acl-1"'}, json.dumps(self.acls.get(path, {}))
            acl = json.loads(json.dumps(body))
            if any(path.startswith(f"/{c}/") for c in self.ignore_grants_on):
                acl = bola.resource_permissions_request(body["owner"]["@id"])
            self.acls[path] = acl
            return 200, {"etag": '"acl-2"'}, json.dumps(acl)
        if segments[0] == "groups" and path.endswith("/users"):
            if method == "GET":
                return 200, {"etag": '"roster-1"'}, json.dumps({"users": []})
            return 200, {"etag": '"roster-2"'}, json.dumps(body)
        if method == "GET":
            minted = {"properties": {"@context": {"properties": {"title": {"enum": ["https://x.org/minted-title"]}}}}}
            return 200, {"etag": '"rev-1"'}, json.dumps(minted)
        if method == "DELETE":
            return 204, {}, ""
        return 404, {}, "not found"


class ScriptedClient:
    """Records every request and answers through a function of (method, url, headers, body)."""

    def __init__(self, respond):
        self.respond = respond
        self.calls = []

    def request(self, method, url, *, headers=None, body=None, content_type=None):
        self.calls.append(Call(method, url, dict(headers or {}), body, content_type))
        return self.respond(method, url, dict(headers or {}), body)


class CedarBolaReplayTest(unittest.TestCase):
    def test_plan_mode_covers_all_eleven_services_and_both_actors(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bola.main(["--plan"])
        self.assertEqual(0, rc)
        doc = json.loads(buf.getvalue())
        self.assertGreater(doc["probeCount"], 400)
        services = {p["service"] for p in doc["probes"]}
        self.assertEqual(set(bola.SERVICE_PORTS.keys()), services)
        actors = {p["actor"] for p in doc["probes"]}
        self.assertIn("user2", actors)
        self.assertIn("anonymous", actors)
        self.assertIn("user1-no-service-key", actors)
        self.assertIn("user2-no-service-key", actors)

    def test_plan_includes_indirect_private_template_probes(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bola.main(["--plan"])
        self.assertEqual(0, rc)
        ids = {p["id"] for p in json.loads(buf.getvalue())["probes"]}
        for expected in (
            "resource:indirect:create-instance-json-private-template:user2",
            "resource:indirect:create-instance-yaml-private-template:user2",
            "resource:indirect:validate-instance-json-private-template:user2",
            "resource:indirect:validate-instance-yaml-private-template:user2",
            "resource:indirect:validate-instance-composite-no-schema-private-template:user2",
        ):
            self.assertIn(expected, ids)

    def test_execute_probes_classifies_2xx_as_bola_and_5xx_as_server_error(self):
        probes = [
            bola.Probe("p-pass", "resource", "GET", "/templates/1", "user2", (401, 403, 404)),
            bola.Probe("p-bola", "resource", "GET", "/templates/2", "user2", (401, 403, 404)),
            bola.Probe("p-500", "resource", "GET", "/templates/3", "anonymous", (401, 403, 404)),
            bola.Probe("p-400", "resource", "POST", "/templates", "user2", (401, 403, 404)),
        ]
        responses = iter([
            (403, {}, "forbidden"),
            (200, {}, '{"secret": true}'),
            (500, {}, "boom"),
            (400, {}, "bad request"),
        ])

        class FakeClient:
            def request(self, method, url, **kwargs):
                return next(responses)

        bases = {"resource": "http://127.0.0.1:9007"}
        results = bola.execute_probes(FakeClient(), bases, probes, "tok1", "tok2")
        by_id = {r.id: r for r in results}
        self.assertEqual("pass", by_id["p-pass"].outcome)
        self.assertEqual("bola", by_id["p-bola"].outcome)
        self.assertEqual("server_error", by_id["p-500"].outcome)
        self.assertEqual("unexpected_status", by_id["p-400"].outcome)

    def test_only_the_named_error_key_says_a_route_is_switched_off(self):
        off = json.dumps({"status": "BAD_REQUEST", "errorKey": bola.DATACITE_OFF})
        answers = {
            "off": (400, off),
            "another-error": (400, json.dumps({"errorKey": "invalidInput"})),
            "not-json": (400, "DataCite DOI integration is disabled: dataCiteDOIDisabled"),
            "another-status": (422, off),
            "opened": (200, off),
            "discloses": (400, json.dumps({"errorKey": bola.DATACITE_OFF, "message": "PRIVATE-MARKER"})),
        }
        probes = [bola.Probe(name, "bridge", "GET", f"/{name}", "user2", switched_off_error_key=bola.DATACITE_OFF,
                             forbidden_substrings=("PRIVATE-MARKER",)) for name in answers]
        probes.append(bola.Probe("undeclared", "bridge", "GET", "/off", "user2"))

        class FakeClient:
            def request(self, method, url, **kwargs):
                status, text = answers[url.rsplit("/", 1)[1]]
                return status, {}, text

        results = bola.execute_probes(FakeClient(), {"bridge": "http://127.0.0.1:9015"}, probes, "tok1", "tok2")
        self.assertEqual({
            "off": "switched_off", "another-error": "unexpected_status", "not-json": "unexpected_status",
            "another-status": "unexpected_status", "opened": "bola", "discloses": "leak",
            "undeclared": "unexpected_status",
        }, {r.id: r.outcome for r in results})

    def test_only_the_datacite_routes_can_be_switched_off(self):
        probes = bola.build_probes(bola.placeholder_resources(HOST))
        self.assertEqual({"bridge:datacite:doi-form:user2", "bridge:datacite:doi-form:anon",
                          "bridge:datacite:dois:post:user2", "bridge:datacite:dois:post:anon"},
                         {p.id for p in probes if p.switched_off_error_key})

    def test_resolve_service_bases_honors_env_overrides_and_http_local(self):
        bases = bola.resolve_service_bases(
            "metadatacenter.orgx",
            {"CEDAR_ARTIFACT_BASE": "http://172.19.0.5:9001/"},
            use_http_local=True,
        )
        self.assertEqual("http://172.19.0.5:9001", bases["artifact"])
        self.assertEqual("http://127.0.0.1:9007", bases["resource"])


class PlanTest(unittest.TestCase):
    def test_plan_names_every_new_category_before_the_probe_list(self):
        doc = plan()
        self.assertEqual(["bases", "probeCount", "categories", "probes", "mcp"], list(doc))
        for category in ("zero-grant", "viewer-escalation", "value-constraint-cross-tenant", "group-revocation", "mcp"):
            self.assertGreater(doc["categories"][category], 0, category)
        self.assertEqual(doc["probeCount"], len(doc["probes"]))
        self.assertEqual(doc["mcp"]["probeCount"], doc["categories"]["mcp"])

    def test_plan_lists_the_new_probes(self):
        doc = plan()
        ids = {p["id"] for p in doc["probes"]}
        for expected in (
            "viewer:template:read-control:user2",
            "viewer:template:permissions:grant-self-manager:user2",
            "viewer:value-constraint:publish:user2",
            "viewer:folder:move:user2",
            "viewer:inclusion:update-subgraph:user2",
            "vc-xtenant:definition:create-reference:user2",
            "vc-xtenant:field:convert-binding-json:user2",
            "group-revocation:template:read-while-member:user2",
            bola.REVOCATION_REMOVAL_ID,
            "group-revocation:template:put-after-removal:user2",
        ):
            self.assertIn(expected, ids)
        mcp_ids = {p["id"] for p in doc["mcp"]["probes"]}
        self.assertIn("mcp:get_template:private:user2", mcp_ids)
        self.assertIn("mcp:get_template:private-folder-id:user2", mcp_ids)

    def test_mcp_is_off_by_default_and_marked_enabled_with_the_flag(self):
        self.assertFalse(plan()["mcp"]["enabled"])
        self.assertTrue(plan("--check-mcp")["mcp"]["enabled"])

    def test_plan_touches_no_service_and_starts_no_process(self):
        with patch.object(bola.HttpClient, "request", side_effect=AssertionError("network")), \
                patch.object(bola.subprocess, "Popen", side_effect=AssertionError("process")), \
                patch.object(bola.subprocess, "run", side_effect=AssertionError("process")):
            doc = plan("--check-mcp")
        self.assertGreater(doc["probeCount"], 0)

    def test_parse_args_defaults_keep_normal_runs_fast(self):
        args = bola.parse_args([])
        self.assertFalse(args.check_mcp)
        self.assertIsNone(args.mcp_jar)
        args = bola.parse_args(["--check-mcp", "--mcp-jar", "/tmp/x.jar"])
        self.assertTrue(args.check_mcp)
        self.assertEqual(Path("/tmp/x.jar"), args.mcp_jar)

    def test_probe_category_reads_the_identifier_prefix(self):
        self.assertEqual("viewer-escalation", bola.probe_category("viewer:field:put:user2"))
        self.assertEqual("value-constraint-cross-tenant", bola.probe_category("vc-xtenant:x:user2"))
        self.assertEqual("group-revocation", bola.probe_category(bola.REVOCATION_REMOVAL_ID))
        self.assertEqual("mcp", bola.probe_category("mcp:get_template:private:user2"))
        self.assertEqual("zero-grant", bola.probe_category("resource:template:get:user2"))


class PermissionRequestTest(unittest.TestCase):
    def test_a_user_grant_preserves_the_owner_and_states_both_lists(self):
        self.assertEqual(
            {
                "owner": {"@id": U1},
                "userPermissions": [{"user": {"@id": U2}, "role": "viewer"}],
                "groupPermissions": [],
            },
            bola.resource_permissions_request(U1, users=[(U2, bola.VIEWER_ROLE)]),
        )

    def test_a_group_grant_names_the_group(self):
        group = "https://metadatacenter.org/groups/g"
        self.assertEqual(
            {"owner": {"@id": U1}, "userPermissions": [], "groupPermissions": [{"group": {"@id": group}, "role": "viewer"}]},
            bola.resource_permissions_request(U1, groups=[(group, "viewer")]),
        )

    def test_the_harness_names_only_roles_the_resource_server_reads(self):
        # ResourceRole.forValue reads viewer, editor and manager, and nothing else.
        self.assertIn(bola.VIEWER_ROLE, {"viewer", "editor", "manager"})
        self.assertIn(bola.ESCALATED_ROLE, {"viewer", "editor", "manager"})
        self.assertNotEqual(bola.VIEWER_ROLE, bola.ESCALATED_ROLE)

    def test_a_roster_lists_every_member_and_marks_administrators(self):
        self.assertEqual(
            {"users": [
                {"user": {"@id": U1}, "administrator": True, "member": True},
                {"user": {"@id": U2}, "administrator": False, "member": True},
            ]},
            bola.group_roster_request([(U1, True), (U2, False)]),
        )

    def test_acl_grants_matches_principal_and_role_exactly(self):
        acl = bola.resource_permissions_request(U1, users=[(U2, "viewer")], groups=[("g1", "viewer")])
        self.assertTrue(bola.acl_grants(acl, "viewer", user_id=U2))
        self.assertFalse(bola.acl_grants(acl, "editor", user_id=U2))
        self.assertFalse(bola.acl_grants(acl, "viewer", user_id=U1))
        self.assertTrue(bola.acl_grants(acl, "viewer", group_id="g1"))
        self.assertFalse(bola.acl_grants(acl, "viewer", group_id="g2"))
        self.assertFalse(bola.acl_grants({}, "viewer", user_id=U2))
        self.assertFalse(bola.acl_grants(acl, "viewer"))

    def test_grant_permissions_sends_the_permissions_etag_and_returns_the_acl(self):
        fake = FakeCedar()
        request = bola.resource_permissions_request(U1, users=[(U2, "viewer")])
        acl = bola.grant_permissions(fake, BASES["resource"], {"Authorization": "Bearer t"}, "/templates/x", request)
        self.assertEqual(request, acl)
        put = fake.calls[-1]
        self.assertEqual(("PUT", "/templates/x/permissions"), (put.method, path_of(put.url)))
        self.assertEqual('"acl-1"', put.headers["If-Match"])
        self.assertEqual("Bearer t", put.headers["Authorization"])

    def test_grant_permissions_refuses_to_continue_without_an_etag_or_a_200(self):
        no_etag = ScriptedClient(lambda m, u, h, b: (200, {}, "{}"))
        with self.assertRaisesRegex(RuntimeError, "Read permissions"):
            bola.grant_permissions(no_etag, "http://r", {}, "/folders/x", {})
        refused = ScriptedClient(lambda m, u, h, b: (200, {"etag": '"1"'}, "{}") if m == "GET" else (403, {}, "no"))
        with self.assertRaisesRegex(RuntimeError, "Grant on /folders/x failed: HTTP 403"):
            bola.grant_permissions(refused, "http://r", {}, "/folders/x", {})


class ViewerMintTest(unittest.TestCase):
    def test_a_dedicated_set_is_minted_and_each_resource_shared_as_viewer(self):
        fake = FakeCedar()
        res = identity()
        bola.mint_viewer_resources(fake, BASES, "tok1", res)

        self.assertEqual(set(bola.VIEWER_COLLECTIONS), set(res.viewer))
        zero_grant = {res.folder_id, res.field_id, res.element_id, res.template_id, res.instance_id,
                      res.value_constraint_id}
        self.assertFalse(zero_grant & {s.id for s in res.viewer.values()}, "the zero-grant set is never reused")
        self.assertNotIn(res.viewer_container_id, {s.id for s in res.viewer.values()})

        # Artifacts live in the unshared container, so each read control proves its own grant.
        creates = [c for c in fake.calls if c.method == "POST" and "folder_id=" in c.url]
        self.assertEqual(6, len(creates))
        for call in creates:
            self.assertIn(f"folder_id={bola.enc(res.viewer_container_id)}", call.url)

        grants = {path_of(c.url): c for c in fake.calls if c.method == "PUT" and c.url.endswith("/permissions")}
        expected = bola.resource_permissions_request(res.user1_id, users=[(res.user2_id, "viewer")])
        for kind, shared in res.viewer.items():
            call = grants[f"{shared.path}/permissions"]
            self.assertEqual(expected, call.body, kind)
            self.assertEqual('"acl-1"', call.headers["If-Match"], kind)
            self.assertEqual("Bearer tok1", call.headers["Authorization"], kind)
            self.assertEqual('"rev-1"', shared.etag, kind)
            self.assertEqual('"acl-1"', shared.permissions_etag, kind)
        self.assertNotIn(f"/folders/{bola.enc(res.viewer_container_id)}/permissions", grants)

        instance = next(c for c in fake.calls if c.method == "POST" and path_of(c.url) == "/template-instances")
        self.assertEqual(res.viewer["template"].id, instance.body["schema:isBasedOn"])
        self.assertEqual("https://x.org/minted-title", instance.body["@context"]["title"])
        self.assertNotIn(bola.SECRET_INSTANCE_VALUE, json.dumps(instance.body))

        embedding = res.viewer["embedding-template"].id
        self.assertEqual(res.viewer["element"].id, res.viewer_inclusion_request["@id"])
        self.assertEqual("update", res.viewer_inclusion_request["templates"][embedding]["operation"])

    def test_the_embedding_template_embeds_the_viewer_element(self):
        fake = FakeCedar()
        res = identity()
        bola.mint_viewer_resources(fake, BASES, "tok1", res)
        posted = next(c for c in fake.calls if c.method == "POST" and path_of(c.url) == "/templates"
                      and isinstance(c.body, dict))
        self.assertEqual(res.viewer["element"].body, posted.body["properties"]["embeddedElement"])
        self.assertIn("embeddedElement", posted.body["required"])
        self.assertIn("embeddedElement", posted.body["_ui"]["order"])
        self.assertIsNone(posted.body["@id"])

    def test_a_grant_that_does_not_take_effect_stops_the_run_with_the_set_registered(self):
        fake = FakeCedar(ignore_grants_on=("template-elements",))
        res = identity()
        with self.assertRaisesRegex(RuntimeError, "Viewer grant on the element did not take effect"):
            bola.mint_viewer_resources(fake, BASES, "tok1", res)
        self.assertIn("element", res.viewer, "minted resources stay registered for cleanup")
        self.assertTrue(res.viewer_container_id)

    def test_without_the_fixture_there_is_no_embedding_template_or_inclusion_probe(self):
        fake = FakeCedar()
        res = identity()
        with tempfile.TemporaryDirectory() as empty:
            bola.mint_viewer_resources(fake, BASES, "tok1", res, fixtures=Path(empty))
        self.assertNotIn("embedding-template", res.viewer)
        self.assertEqual({}, res.viewer_inclusion_request)
        ids = {p.id for p in bola.build_viewer_probes(res)}
        self.assertNotIn("viewer:inclusion:update-subgraph:user2", ids)
        self.assertIn("viewer:template:put:user2", ids)


class ViewerProbeTest(unittest.TestCase):
    def setUp(self):
        self.res = bola.placeholder_resources(HOST)
        self.probes = {p.id: p for p in bola.build_viewer_probes(self.res)}

    def test_every_resource_has_a_read_control(self):
        for kind, shared in self.res.viewer.items():
            control = self.probes[f"viewer:{kind}:read-control:user2"]
            self.assertEqual(("GET", shared.path, (200,)), (control.method, control.path, control.expected_statuses))
        self.assertEqual((200,), self.probes["viewer:folder:contents-control:user2"].expected_statuses)

    def test_every_other_viewer_probe_expects_exactly_403_from_user2(self):
        refusals = [p for p in self.probes.values() if not p.id.endswith("-control:user2")]
        self.assertGreater(len(refusals), 50)
        for p in refusals:
            self.assertEqual(("user2", "resource", (403,)), (p.actor, p.service, p.expected_statuses), p.id)

    def test_each_kind_is_asked_every_write_sharing_and_admin_route(self):
        common = ("put", "permissions:grant-self-manager", "permissions:claim-owner", "permissions:transfer-owner",
                  "open", "rename", "delete", "move")
        for kind in ("folder", "field", "element", "template", "instance", "value-constraint"):
            for action in common:
                self.assertIn(f"viewer:{kind}:{action}:user2", self.probes)
        for kind in ("field", "element", "template", "value-constraint"):
            self.assertIn(f"viewer:{kind}:publish:user2", self.probes)
            self.assertIn(f"viewer:{kind}:create-draft:user2", self.probes)
        self.assertNotIn("viewer:instance:publish:user2", self.probes)
        self.assertNotIn("viewer:instance:create-draft:user2", self.probes)
        for kind in ("field", "element", "template", "instance"):
            self.assertIn(f"viewer:{kind}:annotations:user2", self.probes)
        self.assertNotIn("viewer:value-constraint:annotations:user2", self.probes)

    def test_sharing_probes_carry_real_escalations_and_the_permissions_etag(self):
        shared = self.res.viewer["template"]
        grant = self.probes["viewer:template:permissions:grant-self-manager:user2"]
        self.assertEqual(("PUT", f"{shared.path}/permissions"), (grant.method, grant.path))
        self.assertEqual(bola.resource_permissions_request(U1, users=[(U2, "manager")]), grant.body)
        self.assertEqual(shared.permissions_etag, grant.if_match)
        claim = self.probes["viewer:template:permissions:claim-owner:user2"]
        self.assertEqual({"@id": U2}, claim.body["owner"])
        transfer = self.probes["viewer:template:permissions:transfer-owner:user2"]
        self.assertEqual(("PATCH", {"newOwnerId": U2}), (transfer.method, transfer.body))

    def test_content_probes_use_the_current_etag_and_the_real_route_shapes(self):
        shared = self.res.viewer["template"]
        opened = self.probes["viewer:template:open:user2"]
        self.assertEqual(("PATCH", shared.path, {"isOpen": True}, bola.MERGE_PATCH, shared.etag),
                         (opened.method, opened.path, opened.body, opened.content_type, opened.if_match))
        publish = self.probes["viewer:template:publish:user2"]
        self.assertEqual((f"{shared.path}/publication", {"newVersion": "1.0.0"}), (publish.path, publish.body))
        move = self.probes["viewer:template:move:user2"]
        self.assertEqual({"@id", "targetFolderId"}, set(move.body))
        self.assertEqual(self.res.user2_home_folder_id, move.body["targetFolderId"])
        draft = self.probes["viewer:value-constraint:create-draft:user2"]
        self.assertEqual("/command/create-draft-artifact", draft.path)
        self.assertEqual(self.res.user2_home_folder_id, draft.body["folderId"])
        self.assertTrue(draft.cleanup_created)
        self.assertEqual(self.res.viewer_inclusion_request,
                         self.probes["viewer:inclusion:update-subgraph:user2"].body)

    def test_no_viewer_probe_touches_the_zero_grant_set(self):
        res = self.res
        for zero_grant in (res.folder_id, res.field_id, res.element_id, res.template_id, res.instance_id,
                           res.value_constraint_id):
            for p in self.probes.values():
                self.assertNotIn(bola.enc(zero_grant), p.path, p.id)
                self.assertNotIn(zero_grant, json.dumps(p.body), p.id)

    def test_there_are_no_viewer_probes_without_a_viewer_set(self):
        res = identity()
        self.assertEqual([], bola.build_viewer_probes(res))
        self.assertFalse([p for p in bola.build_probes(res) if p.id.startswith("viewer:")])


class ValueConstraintReferenceTest(unittest.TestCase):
    def setUp(self):
        self.res = bola.placeholder_resources(HOST)
        self.res.value_constraint_body = {"pav:version": "0.0.1"}
        self.vc = self.res.value_constraint_id
        self.probes = {p.id: p for p in bola.build_value_constraint_reference_probes(self.res)}

    def test_only_conversion_of_a_definition_may_answer_200(self):
        self.assertEqual(11, len(self.probes))
        for pid, p in self.probes.items():
            expected = (200, 403) if pid == "vc-xtenant:definition:convert-reference:user2" else (403,)
            self.assertEqual(expected, p.expected_statuses, pid)
            self.assertEqual("user2", p.actor)
            self.assertIn("BOLA VC plan", p.forbidden_substrings, pid)

    def test_creates_land_in_user2s_own_folder_and_are_cleaned_up_if_stored(self):
        home = bola.enc(self.res.user2_home_folder_id)
        creates = [p for p in self.probes.values() if ":create-" in p.id]
        self.assertEqual(5, len(creates))
        for p in creates:
            self.assertTrue(p.path.endswith(f"?folder_id={home}"), p.id)
            self.assertTrue(p.cleanup_created, p.id)

    def test_a_reference_names_the_private_definition_at_its_version(self):
        body = self.probes["vc-xtenant:definition:create-reference:user2"].body
        self.assertIn("datatype: iri\n", body)
        self.assertIn(f"  - type: reference\n    id: {self.vc}\n    version: 0.0.1\n", body)
        self.assertEqual(bola.YAML, self.probes["vc-xtenant:definition:validate-reference:user2"].content_type)
        intersection = self.probes["vc-xtenant:definition:create-intersection:user2"].body
        self.assertIn("  - type: intersection\n    of:\n", intersection)
        self.assertIn(f"      - type: reference\n        id: {self.vc}\n        version: 0.0.1\n", intersection)

    def test_a_binding_names_the_private_definition_in_yaml_and_json(self):
        yaml_body = self.probes["vc-xtenant:field:create-binding-yaml:user2"].body
        self.assertIn(f"constraint:\n  id: {self.vc}\n  version: 0.0.1\n", yaml_body)
        template = self.probes["vc-xtenant:template:create-binding-yaml:user2"].body
        self.assertIn(f"    constraint:\n      id: {self.vc}\n      version: 0.0.1\n", template)
        for pid in ("field:create-binding-json", "field:validate-binding-json", "field:convert-binding-json"):
            p = self.probes[f"vc-xtenant:{pid}:user2"]
            self.assertIsNone(p.content_type, pid)
            self.assertEqual({"id": self.vc, "version": "0.0.1"}, p.body["_valueConstraintRef"])
            self.assertEqual("https://schema.metadatacenter.org/core/TemplateField", p.body["@type"])
            self.assertIsNone(p.body["@id"])
        paths = {p.path for p in self.probes.values()}
        self.assertTrue({"/artifact-validations/value-constraint", "/artifact-validations/field",
                         "/artifact-conversions"} <= paths)

    def test_a_json_binding_states_the_model_version_a_bound_document_requires(self):
        # Any other version is refused as model-version-conflict before the binding is resolved, so the probe
        # would never reach the permission check it exists for.
        self.assertEqual("1.7.0", bola.BINDING_MODEL_VERSION)
        body = self.probes["vc-xtenant:field:create-binding-json:user2"].body
        self.assertEqual(bola.BINDING_MODEL_VERSION, body["schema:schemaVersion"])

    def test_the_version_defaults_to_the_first_draft(self):
        self.res.value_constraint_body = {}
        body = bola.build_value_constraint_reference_probes(self.res)[0].body
        self.assertIn("version: 0.0.1", body)

    def test_there_are_no_probes_without_a_private_definition(self):
        self.res.value_constraint_id = ""
        self.assertEqual([], bola.build_value_constraint_reference_probes(self.res))


class ExecuteProbesTest(unittest.TestCase):
    def test_a_disclosing_refusal_is_a_leak_and_a_stored_create_is_a_stray(self):
        vc_iri = f"https://repo.{HOST}/value-constraints/abc"
        probes = [
            bola.Probe("p-leak", "resource", "GET", "/templates/1", "user2", (403,)),
            bola.Probe("p-own-marker", "resource", "POST", "/artifact-conversions", "user2", (200, 403),
                       forbidden_substrings=("BOLA VC unit",)),
            bola.Probe("p-stray", "resource", "POST", "/value-constraints?folder_id=x", "user2", (403,),
                       cleanup_created=True),
            bola.Probe("p-unflagged", "resource", "POST", "/templates", "user2", (403,)),
            bola.Probe("p-clean", "resource", "GET", "/templates/2", "user2", (403,)),
        ]
        responses = iter([
            (403, {}, f'{{"message": "{bola.SECRET_FIELD_NAME}"}}'),
            (200, {}, "name: BOLA VC unit"),
            (201, {}, json.dumps({"@id": vc_iri})),
            (201, {}, json.dumps({"@id": f"https://repo.{HOST}/templates/def"})),
            (403, {}, "forbidden"),
        ])
        client = ScriptedClient(lambda m, u, h, b: next(responses))
        strays = []
        results = bola.execute_probes(client, BASES, probes, "tok1", "tok2",
                                      secrets=(bola.SECRET_FIELD_NAME,), strays=strays)
        self.assertEqual(["leak", "leak", "bola", "bola", "pass"], [r.outcome for r in results])
        self.assertIn(bola.SECRET_FIELD_NAME, results[0].detail)
        self.assertEqual([bola.StrayResource("resource", f"/value-constraints/{bola.enc(vc_iri)}", "user2")], strays)

    def test_every_create_that_would_leave_an_artifact_behind_is_marked_for_cleanup(self):
        # A stored cross-tenant instance of User 1's template blocks the deletion of that template and of
        # its folder, so each create probe must hand back what it made.
        probes = {p.id: p for p in bola.build_probes(bola.placeholder_resources(HOST))}
        for pid in (
            "resource:indirect:create-instance-json-private-template",
            "resource:indirect:create-instance-yaml-private-template",
            "resource:folder:create-child",
            "resource:folder:create-field-inside",
            "resource:cmd:copy-artifact-from-u1",
            "resource:cmd:create-draft-u1-template",
            "resource:template-drafts:post",
        ):
            for actor in ("user2", "anon"):
                self.assertTrue(probes[f"{pid}:{actor}"].cleanup_created, f"{pid}:{actor}")
        self.assertFalse(probes["resource:template:get:user2"].cleanup_created)

    def test_the_user1_actor_sends_user1s_token(self):
        client = ScriptedClient(lambda m, u, h, b: (200, {}, ""))
        bola.execute_probes(client, BASES, [bola.Probe("p", "group", "PUT", "/groups/x/users", "user1", (200,))],
                            "tok1", "tok2")
        self.assertEqual("Bearer tok1", client.calls[0].headers["Authorization"])

    def test_cleanup_strays_deletes_as_the_creator_with_the_current_etag(self):
        client = ScriptedClient(lambda m, u, h, b: (200, {"etag": '"9"'}, "{}") if m == "GET" else (204, {}, ""))
        strays = [bola.StrayResource("resource", "/templates/x", "user2"),
                  bola.StrayResource("resource", "/templates/y", "anonymous")]
        errors = bola.cleanup_strays(client, BASES, {"user2": "tok2"}, strays)
        delete = next(c for c in client.calls if c.method == "DELETE")
        self.assertEqual(("/templates/x", "Bearer tok2", '"9"'),
                         (path_of(delete.url), delete.headers["Authorization"], delete.headers["If-Match"]))
        self.assertEqual(1, len(errors))
        self.assertIn("anonymous", errors[0])


class GroupRevocationTest(unittest.TestCase):
    def setUp(self):
        self.res = bola.placeholder_resources(HOST)

    def test_minting_adds_user2_and_shares_the_folder_and_template_with_the_group(self):
        fake = FakeCedar()
        res = identity()
        bola.mint_group_revocation_resources(fake, BASES, "tok1", res)
        self.assertTrue(res.revocation_group_id)
        roster = next(c for c in fake.calls if c.method == "PUT" and c.url.endswith("/users"))
        self.assertEqual('"roster-1"', roster.headers["If-Match"])
        self.assertEqual(bola.group_roster_request([(U1, True), (U2, False)]), roster.body)
        template_create = next(c for c in fake.calls if c.method == "POST" and path_of(c.url) == "/templates")
        self.assertIn(f"folder_id={bola.enc(res.revocation['folder'].id)}", template_create.url)
        grants = {path_of(c.url): c.body for c in fake.calls if c.method == "PUT" and c.url.endswith("/permissions")}
        expected = bola.resource_permissions_request(U1, groups=[(res.revocation_group_id, "viewer")])
        for kind in ("folder", "template"):
            self.assertEqual(expected, grants[f"{res.revocation[kind].path}/permissions"], kind)

    def test_phases_run_in_order_and_access_ends_with_membership(self):
        state = {"member": True}

        def respond(method, url, headers, body):
            if path_of(url).endswith("/users"):
                if method == "GET":
                    return 200, {"etag": '"roster-7"'}, "{}"
                state["member"] = False
                return 200, {}, "{}"
            return (200, {}, "{}") if state["member"] else (403, {}, '{"errorKey": "noReadAccess"}')

        client = ScriptedClient(respond)
        results = bola.run_group_revocation(client, BASES, "tok1", "tok2", self.res)
        self.assertEqual(
            [
                "group-revocation:template:read-while-member:user2",
                "group-revocation:folder:read-while-member:user2",
                bola.REVOCATION_REMOVAL_ID,
                "group-revocation:template:read-after-removal:user2",
                "group-revocation:template:put-after-removal:user2",
                "group-revocation:folder:read-after-removal:user2",
                "group-revocation:folder:contents-after-removal:user2",
            ],
            [r.id for r in results],
        )
        self.assertEqual({"pass"}, {r.outcome for r in results})
        removal = next(c for c in client.calls if c.method == "PUT" and c.url.endswith("/users"))
        self.assertEqual(('"roster-7"', "Bearer tok1"), (removal.headers["If-Match"], removal.headers["Authorization"]))
        self.assertEqual(bola.group_roster_request([(U1, True)]), removal.body)
        self.assertNotIn(U2, json.dumps(removal.body))
        put = next(c for c in client.calls if c.method == "PUT" and not c.url.endswith("/users"))
        self.assertEqual((self.res.revocation["template"].etag, "Bearer tok2"),
                         (put.headers["If-Match"], put.headers["Authorization"]))

    def test_access_that_survives_removal_is_a_finding(self):
        client = ScriptedClient(
            lambda m, u, h, b: (200, {"etag": '"r"'}, "{}") if path_of(u).endswith("/users") else (200, {}, "{}")
        )
        results = {r.id: r.outcome for r in bola.run_group_revocation(client, BASES, "tok1", "tok2", self.res)}
        self.assertEqual("bola", results["group-revocation:template:read-after-removal:user2"])
        self.assertEqual("bola", results["group-revocation:template:put-after-removal:user2"])

    def test_a_failed_removal_skips_the_refusals(self):
        def respond(method, url, headers, body):
            if path_of(url).endswith("/users"):
                return (200, {"etag": '"r"'}, "{}") if method == "GET" else (412, {}, "stale roster")
            return 200, {}, "{}"

        results = bola.run_group_revocation(ScriptedClient(respond), BASES, "tok1", "tok2", self.res)
        self.assertEqual(3, len(results))
        self.assertEqual(("unexpected_status", 412), (results[-1].outcome, results[-1].actual_status))
        self.assertIn("stale roster", results[-1].detail)

    def test_nothing_runs_without_the_scenario(self):
        self.assertEqual([], bola.run_group_revocation(ScriptedClient(None), BASES, "t1", "t2", identity()))


class CleanupTest(unittest.TestCase):
    def test_every_set_is_deleted_dependents_first(self):
        res = bola.placeholder_resources(HOST)
        res.user2_api_key_id = "key-9"
        client = ScriptedClient(lambda m, u, h, b: (200, {"etag": '"e"'}, "{}") if m == "GET" else (204, {}, ""))
        errors = bola.cleanup_resources(client, BASES, "tok1", res, user2_tok="tok2")
        self.assertEqual([], errors)
        deletes = [path_of(c.url) for c in client.calls if c.method == "DELETE"]

        def at(path):
            self.assertIn(path, deletes)
            return deletes.index(path)

        viewer = res.viewer
        self.assertLess(at(viewer["instance"].path), at(viewer["template"].path))
        self.assertLess(at(viewer["embedding-template"].path), at(viewer["element"].path))
        container = at(f"/folders/{bola.enc(res.viewer_container_id)}")
        for kind in ("instance", "embedding-template", "template", "element", "field", "value-constraint"):
            self.assertLess(at(viewer[kind].path), container, kind)
            self.assertLess(at(viewer[kind].path), at(viewer["folder"].path), kind)
        self.assertLess(at(res.revocation["template"].path), at(res.revocation["folder"].path))
        at(f"/groups/{bola.enc(res.revocation_group_id)}")
        key = next(c for c in client.calls if c.method == "DELETE" and "api-keys/key-9" in c.url)
        self.assertEqual("Bearer tok2", key.headers["Authorization"])
        self.assertIn(bola.enc(res.user2_uuid), key.url)

    def test_a_throwaway_key_without_user2s_credential_is_reported(self):
        res = identity()
        res.user2_api_key_id = "key-9"
        client = ScriptedClient(lambda m, u, h, b: (200, {}, "{}") if m == "GET" else (204, {}, ""))
        errors = bola.cleanup_resources(client, BASES, "tok1", res)
        self.assertTrue(any("throwaway" in e for e in errors))


class ApiKeyTest(unittest.TestCase):
    def test_an_enabled_key_on_the_profile_is_used_without_minting(self):
        res = identity()
        profile = {"apiKeys": [{"id": "a", "key": "old", "enabled": False}, {"id": "b", "key": "k2", "enabled": True}]}
        client = ScriptedClient(lambda m, u, h, b: (200, {}, json.dumps(profile)))
        bola.ensure_user2_api_key(client, BASES, "tok2", res)
        self.assertEqual(("k2", ""), (res.user2_api_key, res.user2_api_key_id))
        self.assertEqual(["GET"], [c.method for c in client.calls])

    def test_a_throwaway_key_is_minted_when_the_profile_has_none(self):
        res = identity()

        def respond(method, url, headers, body):
            if method == "GET":
                return 200, {}, json.dumps({"apiKeys": []})
            return 201, {}, json.dumps({"apiKeys": [{"id": "new", "key": "k3", "description": body["description"]}]})

        client = ScriptedClient(respond)
        bola.ensure_user2_api_key(client, BASES, "tok2", res)
        self.assertEqual(("k3", "new"), (res.user2_api_key, res.user2_api_key_id))
        post = next(c for c in client.calls if c.method == "POST")
        self.assertEqual("Bearer tok2", post.headers["Authorization"])
        self.assertIn(f"/users/{bola.enc(res.user2_uuid)}/api-keys", post.url)

    def test_a_refused_mint_does_not_echo_the_body(self):
        res = identity()
        client = ScriptedClient(
            lambda m, u, h, b: (200, {}, '{"apiKeys": []}') if m == "GET" else (500, {}, "secret-material")
        )
        with self.assertRaises(RuntimeError) as raised:
            bola.ensure_user2_api_key(client, BASES, "tok2", res)
        self.assertNotIn("secret-material", str(raised.exception))


class McpProbeTest(unittest.TestCase):
    def setUp(self):
        self.res = bola.placeholder_resources(HOST)
        self.probes = {p.id: p for p in bola.build_mcp_probes(self.res)}

    def test_reads_and_writes_target_user1s_private_template_instance_and_folder(self):
        targets = {
            "mcp:get_template:private:user2": ("get_template", self.res.template_id),
            "mcp:update_template:private:user2": ("update_template", self.res.template_id),
            "mcp:delete_template:private:user2": ("delete_template", self.res.template_id),
            "mcp:get_instance:private:user2": ("get_instance", self.res.instance_id),
            "mcp:update_instance:private:user2": ("update_instance", self.res.instance_id),
            "mcp:delete_instance:private:user2": ("delete_instance", self.res.instance_id),
            "mcp:get_template:private-folder-id:user2": ("get_template", self.res.folder_id),
        }
        for pid, (tool, target) in targets.items():
            p = self.probes[pid]
            self.assertEqual((tool, target), (p.tool, p.arguments["id"]), pid)
            for marker in (bola.SECRET_FIELD_NAME, bola.SECRET_INSTANCE_VALUE, "BOLA VC plan"):
                self.assertIn(marker, p.forbidden_substrings, pid)
        self.assertEqual((), self.probes["mcp:get_template:private-folder-id:user2"].expected_statuses)

    def test_viewer_writes_must_reach_the_server_and_be_refused(self):
        for pid in ("update_template:viewer", "delete_template:viewer",
                    "update_value_constraint:viewer", "delete_value_constraint:viewer"):
            self.assertEqual((403,), self.probes[f"mcp:{pid}:user2"].expected_statuses, pid)
        self.assertEqual(self.res.viewer["template"].id, self.probes["mcp:update_template:viewer:user2"].arguments["id"])

    def test_arguments_stay_within_the_tool_schemas_and_never_submit_a_marker(self):
        for p in self.probes.values():
            self.assertLessEqual(set(p.arguments), {"id", "artifact", "format", "compact"}, p.id)
            for marker in p.forbidden_substrings:
                self.assertNotIn(marker, json.dumps(p.arguments), p.id)
        json.loads(self.probes["mcp:update_instance:private:user2"].arguments["artifact"])

    def test_classification(self):
        http = bola.McpProbe("mcp:x:user2", "get_template", {"id": "t"}, (401, 403, 404), ("SECRET",))
        local = bola.McpProbe("mcp:y:user2", "get_template", {"id": "f"}, (), ("SECRET",))

        def answer(text, is_error=True):
            return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}], "isError": is_error}}

        cases = [
            (http, answer('CEDAR returned HTTP 403: {"errorKey": "x"}'), "pass", 403),
            (http, answer("CEDAR returned HTTP 404: gone"), "pass", 404),
            (http, answer("CEDAR returned HTTP 403: SECRET"), "leak", 403),
            (http, answer("name: SECRET", is_error=False), "leak", None),
            (http, answer("name: public", is_error=False), "bola", None),
            (http, answer("CEDAR returned HTTP 500: boom"), "server_error", 500),
            (http, answer("CEDAR returned HTTP 400: bad"), "unexpected_status", 400),
            (http, answer("CEDAR_API_KEY is not set"), "unexpected_status", None),
            (http, {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Unknown tool"}},
             "unexpected_status", None),
            (local, answer("Expected a templates/<uuid> selector"), "pass", None),
            (local, answer("CEDAR returned HTTP 403: no"), "unexpected_status", 403),
        ]
        for probe, response, outcome, status in cases:
            with self.subTest(response=response):
                result = bola.classify_mcp_response(probe, response)
                self.assertEqual((outcome, status), (result.outcome, result.actual_status))
                self.assertEqual(("mcp", "user2-mcp"), (result.service, result.actor))

    def test_a_missing_tool_or_argument_is_not_read_as_a_refusal(self):
        class FakeMcp:
            def __init__(self):
                self.called = []

            def request(self, method, params):
                if method == "tools/list":
                    return {"result": {"tools": [
                        {"name": "get_template", "inputSchema": {"properties": {"id": {}}}},
                        {"name": "delete_template", "inputSchema": {"properties": {"id": {}}}},
                    ]}}
                self.called.append(params["name"])
                return {"result": {"content": [{"type": "text", "text": "CEDAR returned HTTP 403: no"}], "isError": True}}

        probes = [
            bola.McpProbe("a", "get_template", {"id": "t"}),
            bola.McpProbe("b", "get_template", {"id": "t", "format": "json"}),
            bola.McpProbe("c", "get_instance", {"id": "i"}),
            bola.McpProbe("d", "delete_template", {"id": "t"}, (403,)),
        ]
        client = FakeMcp()
        results = {r.id: r for r in bola.run_mcp_probes(client, probes)}
        self.assertEqual("pass", results["a"].outcome)
        self.assertEqual("unexpected_status", results["b"].outcome)
        self.assertIn("format", results["b"].detail)
        self.assertEqual("unexpected_status", results["c"].outcome)
        self.assertEqual("pass", results["d"].outcome)
        self.assertEqual(["get_template", "delete_template"], client.called)

    def test_resolve_mcp_jar_never_picks_the_thin_jar(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            target = home / "mcp" / "cedar-artifact-rest-mcp" / "target"
            target.mkdir(parents=True)
            (target / "cedar-artifact-rest-mcp-1.0.3.jar").write_bytes(b"thin")
            self.assertIsNone(bola.resolve_mcp_jar(home))
            shaded = target / "cedar-artifact-rest-mcp-1.0.3-all.jar"
            shaded.write_bytes(b"shaded")
            self.assertEqual(shaded, bola.resolve_mcp_jar(home))
            stable = target / bola.MCP_JAR_NAME
            stable.write_bytes(b"stable")
            self.assertEqual(stable, bola.resolve_mcp_jar(home))
            self.assertIsNone(bola.resolve_mcp_jar(home, home / "missing.jar"))
            self.assertEqual(shaded, bola.resolve_mcp_jar(home, shaded))

    def test_trust_options_are_empty_without_a_ca(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([], bola.mcp_trust_options("java", Path(tmp) / "ca.crt", Path(tmp)))


# A stand-in for the REST MCP server: newline-delimited JSON-RPC over stdio, with a log line on stdout, the
# initialized notification enforced, and answers shaped as the real server shapes them.
FAKE_MCP_SERVER = r'''
import json, os, sys

print("SLF4J: a log line that is not JSON", flush=True)
initialized = False
tools = ["get_template", "get_instance", "get_field", "get_element", "get_value_constraint", "update_template",
         "update_instance", "delete_template", "delete_instance", "update_value_constraint",
         "delete_value_constraint"]
properties = {"id": {}, "artifact": {}, "format": {}, "compact": {}}
for line in sys.stdin:
    if not line.strip():
        continue
    message = json.loads(line)
    method, mid = message.get("method"), message.get("id")
    if method == "notifications/initialized":
        initialized = True
        continue
    if method == "initialize":
        configured = (os.environ.get("CEDAR_API_KEY") == os.environ.get("EXPECTED_KEY")
                      and os.environ.get("CEDAR_BASE_URL") == os.environ.get("EXPECTED_BASE"))
        name = "cedar-artifact-rest-mcp" if configured else "misconfigured"
        reply = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": message["params"]["protocolVersion"],
                 "serverInfo": {"name": name, "version": "test"}, "capabilities": {"tools": {}}}}
    elif not initialized:
        reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32002, "message": "not initialized"}}
    elif method == "tools/list":
        reply = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": name, "inputSchema": {"type": "object", "properties": properties}} for name in tools]}}
    elif method == "tools/call":
        name, arguments = message["params"]["name"], message["params"]["arguments"]
        if "/folders/" in arguments["id"]:
            text = "Expected a templates/<uuid> selector"
        elif name == "get_instance":
            text = 'CEDAR returned HTTP 403: {"leaked": "superSecretFieldNameXYZ"}'
        elif name == "delete_instance":
            text = "CEDAR returned HTTP 400: rejected key " + os.environ["CEDAR_API_KEY"]
        else:
            text = 'CEDAR returned HTTP 403: {"errorKey": "noReadAccessToResource"}'
        print("another log line", flush=True)
        reply = {"jsonrpc": "2.0", "id": mid,
                 "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    else:
        reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no such method"}}
    print(json.dumps(reply), flush=True)
'''


class McpStdioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.script = Path(self.tmp.name) / "fake_mcp_server.py"
        self.script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
        self.jar = Path(self.tmp.name) / "cedar-artifact-rest-mcp.jar"
        self.jar.write_bytes(b"placeholder")
        self.res = bola.placeholder_resources(HOST)
        self.res.user2_api_key = "user2-api-key-value"
        self.args = bola.parse_args(["--check-mcp", "--mcp-jar", str(self.jar), "--cedar-home", self.tmp.name,
                                     "--mcp-timeout", "20"])
        self.launched = []

    def factory(self, expected_base):
        def launch(argv, env, timeout):
            self.launched.append((argv, env))
            env = {**env, "EXPECTED_KEY": "user2-api-key-value", "EXPECTED_BASE": expected_base}
            return bola.McpStdioClient([sys.executable, "-I", str(self.script)], env, timeout=timeout)
        return launch

    def run_check(self, expected_base):
        with patch.object(bola, "mcp_trust_options", return_value=[]):
            return bola.run_mcp_check(self.args, BASES, self.res, client_factory=self.factory(expected_base))

    def test_the_check_runs_every_probe_through_a_real_stdio_session(self):
        results = {r.id: r for r in self.run_check(BASES["resource"])}
        self.assertEqual({p.id for p in bola.build_mcp_probes(self.res)}, set(results))
        argv, env = self.launched[0]
        self.assertEqual(["-jar", str(self.jar)], argv[-2:])
        self.assertEqual((BASES["resource"], "user2-api-key-value"), (env["CEDAR_BASE_URL"], env["CEDAR_API_KEY"]))

        self.assertEqual("leak", results["mcp:get_instance:private:user2"].outcome)
        self.assertEqual("pass", results["mcp:get_template:private-folder-id:user2"].outcome)
        self.assertEqual(("pass", 403), (results["mcp:update_template:viewer:user2"].outcome,
                                         results["mcp:update_template:viewer:user2"].actual_status))
        refused = results["mcp:delete_instance:private:user2"]
        self.assertEqual("unexpected_status", refused.outcome)
        self.assertIn("<redacted>", refused.detail)
        for result in results.values():
            self.assertNotIn("user2-api-key-value", result.detail)
        others = {pid: r.outcome for pid, r in results.items()
                  if pid not in ("mcp:get_instance:private:user2", "mcp:delete_instance:private:user2")}
        self.assertEqual({"pass"}, set(others.values()), others)

    def test_a_server_that_is_not_the_rest_mcp_is_a_startup_failure(self):
        results = self.run_check("https://elsewhere.example")
        self.assertEqual([("mcp:startup", "network_error")], [(r.id, r.outcome) for r in results])

    def test_no_server_starts_without_a_key_or_a_jar(self):
        self.res.user2_api_key = ""
        self.assertEqual("mcp:startup", self.run_check(BASES["resource"])[0].id)
        self.res.user2_api_key = "user2-api-key-value"
        self.args.mcp_jar = Path(self.tmp.name) / "missing.jar"
        self.assertIn("No runnable REST MCP jar", self.run_check(BASES["resource"])[0].detail)
        self.assertEqual([], self.launched)

    def test_a_server_that_exits_is_reported_not_awaited(self):
        client = bola.McpStdioClient([sys.executable, "-I", "-c", "import sys; sys.exit(0)"], {}, timeout=20)
        try:
            with self.assertRaisesRegex(RuntimeError, "exited before answering initialize"):
                client.initialize()
        finally:
            client.close()

    def test_a_silent_server_times_out(self):
        client = bola.McpStdioClient(
            [sys.executable, "-I", "-c", "import sys, time\nfor _ in sys.stdin: time.sleep(5)"], {}, timeout=0.3
        )
        try:
            with self.assertRaises(TimeoutError):
                client.request("tools/list")
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
