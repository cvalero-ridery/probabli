"""
push_server.py — Proxy local para envío de push via Braze REST API.

El HTML no puede llamar a la API de Braze directamente (CORS + restricción
server-side de Braze). Este servidor corre en localhost:5001 y actúa de puente.

Uso:
    python push_server.py

Mantenerlo corriendo mientras uses el HTML. Ctrl+C para detener.
"""

import json
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

BRAZE_ENDPOINT = "https://rest.iad-07.braze.com/messages/send"
BRAZE_TOKEN    = "45012733-6496-4127-b938-f00932203ad5"
PORT           = 5001


class PushHandler(BaseHTTPRequestHandler):

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin",  "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        if self.path != "/send-push":
            self.send_response(404)
            self.end_headers()
            return

        length  = int(self.headers.get("Content-Length", 0))
        payload = self.rfile.read(length)

        # ── Log de validación ──
        try:
            parsed = json.loads(payload)
            ids    = parsed.get("external_user_ids", [])
            has_campaign = "campaign_id" in parsed or "canvas_id" in parsed
            print(f"\n{'─'*50}")
            print(f"  external_user_ids ({len(ids)}): {ids}")
            print(f"  campaign_id / canvas_id: {'⚠️  SÍ' if has_campaign else '✅ ninguno'}")
            print(f"  android → title: {parsed.get('messages',{}).get('android_push',{}).get('title','—')} | alert: {parsed.get('messages',{}).get('android_push',{}).get('alert','—')}")
            apple_alert = parsed.get('messages',{}).get('apple_push',{}).get('alert','—')
            if isinstance(apple_alert, dict):
                print(f"  apple   → title: {apple_alert.get('title','⚠️ SIN TITLE')} | body: {apple_alert.get('body','—')}")
            else:
                print(f"  apple   → ⚠️ alert es string (sin title): {apple_alert}")
            print(f"{'─'*50}\n")
        except Exception:
            print(f"  [payload no parseable]: {payload[:200]}")

        try:
            req = urllib.request.Request(
                BRAZE_ENDPOINT,
                data=payload,
                headers={
                    "Content-Type":  "application/json",
                    "Authorization": f"Bearer {BRAZE_TOKEN}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                status = resp.status
                body   = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            body   = e.read()

        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # Formato más limpio que el default
        method, path, _ = (args[0].split() + ["", "", ""])[:3]
        status = args[1]
        print(f"  {status}  {method} {path}")


if __name__ == "__main__":
    print(f"🚀 Push server corriendo en http://localhost:{PORT}")
    print(f"   Proxy → {BRAZE_ENDPOINT}")
    print("   Ctrl+C para detener\n")
    HTTPServer(("localhost", PORT), PushHandler).serve_forever()
