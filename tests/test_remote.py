"""Offline test of the Claude web/phone connector: OAuth registration, pairing, tokens and an MCP call.
No network, printers or keychain: runs the Starlette app in-process."""
import base64, hashlib, json, os, secrets, tempfile, unittest
from urllib.parse import parse_qs, urlparse

os.environ["PRINTERLINK_HOME"] = tempfile.mkdtemp()

try:
    from starlette.testclient import TestClient
    from printerlink import remote
except ImportError:  # the MCP SDK isn't installed
    TestClient = None

BASE = "https://printer-mac.example.ts.net"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "Host": "printer-mac.example.ts.net"}


def _rpc(method, params=None, id=1):
    return json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}})


def _json_from(resp):
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:])
    return resp.json()


@unittest.skipIf(TestClient is None, "mcp not installed")
class Remote(unittest.TestCase):
    def setUp(self):
        remote.revoke_all()
        app, self.provider = remote.build_app(BASE, 8765)
        self.c = TestClient(app, base_url=BASE)
        self.c.__enter__()

    def tearDown(self):
        self.c.__exit__(None, None, None)

    def register(self, redirect=REDIRECT):
        return self.c.post("/register", json={"redirect_uris": [redirect], "client_name": "Claude",
                                               "token_endpoint_auth_method": "none",
                                               "grant_types": ["authorization_code", "refresh_token"],
                                               "response_types": ["code"]})

    def authorize(self, client_id):
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        r = self.c.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                                             "code_challenge": challenge, "code_challenge_method": "S256",
                                             "state": "xyz", "resource": BASE + "/mcp"}, follow_redirects=False)
        self.assertIn(r.status_code, (302, 307))
        pair_url = urlparse(r.headers["location"])
        self.assertEqual(pair_url.path, "/pair")
        return parse_qs(pair_url.query)["request"][0], verifier

    def test_metadata_and_unauthenticated(self):
        meta = self.c.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(meta["issuer"], BASE)
        r = self.c.post("/mcp", content=_rpc("initialize"), headers=MCP_HEADERS)
        self.assertEqual(r.status_code, 401)
        self.assertIn("resource_metadata", r.headers.get("www-authenticate", ""))

    def test_accepts_chatgpt(self):
        self.assertEqual(self.register("https://chatgpt.com/connector_platform_oauth_redirect").status_code, 201)

    def test_rejects_foreign_redirect(self):
        self.assertEqual(self.register("https://evil.example/callback").status_code, 400)
        self.assertEqual(self.register("http://claude.ai.evil.example/cb").status_code, 400)

    def test_full_flow(self):
        client = self.register().json()
        rid, verifier = self.authorize(client["client_id"])
        page = self.c.get("/pair", params={"request": rid})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["x-frame-options"], "DENY")

        # no code made yet, then a wrong code
        self.assertIn("No pairing code", self.c.post("/pair", data={"request": rid, "code": "AAAA-AAAA"}).text)
        code = remote.new_pairing_code()["code"]
        self.assertIn("isn", self.c.post("/pair", data={"request": rid, "code": "BBBB-BBBB"}).text)
        r = self.c.post("/pair", data={"request": rid, "code": code.lower()}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        back = urlparse(r.headers["location"])
        self.assertEqual(f"{back.scheme}://{back.netloc}{back.path}", REDIRECT)
        q = parse_qs(back.query)
        self.assertEqual(q["state"], ["xyz"])

        # the code was single use
        rid2, _ = self.authorize(client["client_id"])
        self.assertIn("No pairing code", self.c.post("/pair", data={"request": rid2, "code": code}).text)

        tok = self.c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
                                          "client_id": client["client_id"], "code_verifier": verifier,
                                          "resource": BASE + "/mcp"}).json()
        self.assertIn("access_token", tok)
        stored = open(remote.store_path()).read()
        self.assertNotIn(tok["access_token"], stored)  # only hashes on disk
        self.assertNotIn(tok["refresh_token"], stored)
        # the authorization code can't be used twice
        again = self.c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
                                            "client_id": client["client_id"], "code_verifier": verifier})
        self.assertEqual(again.status_code, 400)

        h = dict(MCP_HEADERS, Authorization="Bearer " + tok["access_token"])
        r = self.c.post("/mcp", content=_rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                           "clientInfo": {"name": "test", "version": "1"}}), headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        sid = r.headers.get("mcp-session-id")
        if sid:
            h["mcp-session-id"] = sid
        self.c.post("/mcp", content=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}), headers=h)
        tools = _json_from(self.c.post("/mcp", content=_rpc("tools/list", id=2), headers=h))
        names = {t["name"] for t in tools["result"]["tools"]}
        self.assertEqual(names, {"list_printers", "get_printer_status", "explain_error", "control_printer"})

        # wrong Host header (DNS rebinding) is refused
        bad = self.c.post("/mcp", content=_rpc("tools/list", id=3), headers=dict(h, Host="attacker.example"))
        self.assertIn(bad.status_code, (400, 403, 421))

        # refresh rotates: the old refresh token and its access token stop working
        new = self.c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                          "client_id": client["client_id"]}).json()
        self.assertIn("access_token", new)
        self.assertEqual(self.c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                                     "client_id": client["client_id"]}).status_code, 400)
        old = self.c.post("/mcp", content=_rpc("tools/list", id=4), headers=dict(h, Authorization="Bearer " + tok["access_token"]))
        self.assertEqual(old.status_code, 401)

        # revoke signs everyone out
        remote.revoke_all()
        r = self.c.post("/mcp", content=_rpc("tools/list", id=5), headers=dict(h, Authorization="Bearer " + new["access_token"]))
        self.assertEqual(r.status_code, 401)

    def test_code_cancelled_after_repeated_failures(self):
        client = self.register().json()
        remote.new_pairing_code()
        for _ in range(remote.MAX_FAILS_PER_CODE // remote.MAX_TRIES_PER_REQUEST + 1):
            rid, _ = self.authorize(client["client_id"])
            for _ in range(remote.MAX_TRIES_PER_REQUEST):
                self.c.post("/pair", data={"request": rid, "code": "WRONG-CODE"})
        rid, _ = self.authorize(client["client_id"])
        self.assertIn("No pairing code", self.c.post("/pair", data={"request": rid, "code": "AAAA-AAAA"}).text)


if __name__ == "__main__":
    unittest.main()
