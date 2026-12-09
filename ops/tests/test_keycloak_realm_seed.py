import json
from pathlib import Path
import unittest


DEVELOPMENT = Path(__file__).resolve().parents[2]
REALM_SEED = (
    DEVELOPMENT
    / "os-mirror"
    / "development-macos"
    / "CEDAR_HOME"
    / "keycloak"
    / "keycloak-realm.CEDAR.development.2023-07-05.json"
)


def clients():
    realm = json.loads(REALM_SEED.read_text(encoding="utf-8"))
    return {client["clientId"]: client for client in realm["clients"]}


class KeycloakRealmSeedTest(unittest.TestCase):
    def test_browser_clients_keep_legacy_adapter_token_claims(self):
        realm = json.loads(REALM_SEED.read_text(encoding="utf-8"))
        clients = {client["clientId"]: client for client in realm["clients"]}
        for name in ("cedar-angular-app", "cedar-frontend-bridging", "cedar-frontend-monitoring"):
            with self.subTest(client=name):
                self.assertEqual("true", clients[name]["attributes"]["exclude.issuer.from.auth.response"])
                mappers = {mapper["protocolMapper"]: mapper for mapper in clients[name]["protocolMappers"]}
                self.assertIn("oidc-nonce-backwards-compatible-mapper", mappers)
                session = mappers["oidc-session-state-mapper"]["config"]
                self.assertEqual("true", session["access.token.claim"])
                self.assertEqual("true", session["id.token.claim"])

    def test_web_client_requires_pkce_and_refuses_password_grants(self):
        web = clients()["cedar-angular-app"]
        self.assertTrue(web["standardFlowEnabled"])
        self.assertFalse(web["directAccessGrantsEnabled"])
        self.assertFalse(web["implicitFlowEnabled"])
        self.assertEqual("S256", web["attributes"]["pkce.code.challenge.method"])

    def test_bridging_and_monitoring_refuse_password_grants(self):
        for name in ("cedar-frontend-bridging", "cedar-frontend-monitoring"):
            with self.subTest(client=name):
                client = clients()[name]
                self.assertTrue(client["standardFlowEnabled"])
                self.assertFalse(client["directAccessGrantsEnabled"])

    def test_test_scripts_sign_in_through_a_client_of_their_own(self):
        tests = clients()["cedar-e2e"]
        self.assertTrue(tests["publicClient"])
        self.assertTrue(tests["directAccessGrantsEnabled"])
        self.assertFalse(tests["standardFlowEnabled"])
        self.assertFalse(tests["implicitFlowEnabled"])
        self.assertFalse(tests["serviceAccountsEnabled"])
        self.assertEqual([], tests["redirectUris"])
        self.assertEqual("true", tests["attributes"]["cedar.provision-users"],
                         "A password grant there must create the CEDAR user, as a browser sign-in does")
        self.assertEqual(clients()["cedar-angular-app"]["defaultClientScopes"], tests["defaultClientScopes"],
                         "The scripts must receive the claims a browser sign-in receives")

    def test_codes_and_access_tokens_are_short_lived(self):
        realm = json.loads(REALM_SEED.read_text(encoding="utf-8"))
        limits = {
            "accessCodeLifespan": 60,
            "accessCodeLifespanUserAction": 300,
            "accessCodeLifespanLogin": 1800,
            "accessTokenLifespan": 300,
            "accessTokenLifespanForImplicitFlow": 900,
            "actionTokenGeneratedByUserLifespan": 300,
        }
        for key, limit in limits.items():
            with self.subTest(setting=key):
                self.assertLessEqual(realm[key], limit)

    def test_mirrored_realm_seed_contains_no_generated_key_material(self):
        realm = json.loads(REALM_SEED.read_text(encoding="utf-8"))
        providers = realm.get("components", {}).get(
            "org.keycloak.keys.KeyProvider", []
        )
        self.assertEqual(
            [],
            providers,
            "Realm seeds must let each Keycloak installation generate unique providers",
        )


if __name__ == "__main__":
    unittest.main()
