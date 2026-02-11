#!/usr/bin/env bash
# setup_oauth.sh
#
# One-time script to get Upwork OAuth2 tokens.
# Run this once, then you won't need it again (tokens auto-refresh).
#
# Prerequisites:
#   1. Create an app at https://www.upwork.com/developer/keys/apply
#   2. Set callback URL to: http://localhost:9876/callback
#   3. Copy your Client ID and Client Secret
#
# Usage:
#   ./setup_oauth.sh

set -euo pipefail

echo "═══════════════════════════════════════"
echo "  Upwork OAuth2 Setup"
echo "═══════════════════════════════════════"
echo ""

# ── Get credentials ──────────────────────────────────────────────────────

if [[ -f .env ]]; then
    source <(grep -E '^UPWORK_CLIENT_(ID|SECRET)=' .env)
fi

if [[ -z "${UPWORK_CLIENT_ID:-}" ]]; then
    read -rp "Client ID: " UPWORK_CLIENT_ID
fi
if [[ -z "${UPWORK_CLIENT_SECRET:-}" ]]; then
    read -rp "Client Secret: " UPWORK_CLIENT_SECRET
fi

REDIRECT_URI="http://localhost:9876/callback"

echo ""
echo "Redirect URI: $REDIRECT_URI"
echo "(Make sure this matches the callback URL in your Upwork app settings)"
echo ""

# ── Step 1: Open browser for authorization ───────────────────────────────

AUTH_URL="https://www.upwork.com/ab/account-security/oauth2/authorize?client_id=${UPWORK_CLIENT_ID}&response_type=code&redirect_uri=${REDIRECT_URI}"

echo "Opening browser for authorization..."
echo ""
echo "If the browser doesn't open, go to this URL manually:"
echo "$AUTH_URL"
echo ""

# Try to open browser
if command -v xdg-open &>/dev/null; then
    xdg-open "$AUTH_URL" 2>/dev/null &
elif command -v open &>/dev/null; then
    open "$AUTH_URL" &
fi

# ── Step 2: Listen for the callback to capture the auth code ─────────────

echo "Waiting for Upwork to redirect back..."
echo "(Listening on $REDIRECT_URI)"
echo ""

# Minimal HTTP server using netcat to capture the redirect
# Upwork redirects to: http://localhost:9876/callback?code=XXXXX
AUTH_CODE=""

# Use python to run a tiny HTTP server that captures the code
AUTH_CODE=$(python3 <<'PYEOF'
import http.server
import urllib.parse
import sys

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        code = params.get("code", [None])[0]

        if code:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>Authorization successful!</h1><p>You can close this tab.</p>")
            print(code, file=sys.stdout, flush=True)
        else:
            self.send_response(400)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>Error: No code received</h1>")
            print("", file=sys.stdout, flush=True)

        # Shutdown after first request
        raise KeyboardInterrupt

    def log_message(self, format, *args):
        pass  # Suppress request logging

server = http.server.HTTPServer(("127.0.0.1", 9876), Handler)
try:
    server.handle_request()
except KeyboardInterrupt:
    pass
server.server_close()
PYEOF
)

if [[ -z "$AUTH_CODE" ]]; then
    echo "ERROR: Failed to capture authorization code."
    echo "You can also paste the code manually."
    read -rp "Authorization code: " AUTH_CODE
fi

echo "Got authorization code: ${AUTH_CODE:0:10}..."
echo ""

# ── Step 3: Exchange code for tokens ─────────────────────────────────────

echo "Exchanging code for tokens..."

TOKEN_RESPONSE=$(curl -s -X POST "https://www.upwork.com/api/v3/oauth2/token" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    -d "client_id=${UPWORK_CLIENT_ID}" \
    -d "client_secret=${UPWORK_CLIENT_SECRET}" \
    -d "code=${AUTH_CODE}" \
    -d "grant_type=authorization_code" \
    -d "redirect_uri=${REDIRECT_URI}")

# Parse the response
ACCESS_TOKEN=$(echo "$TOKEN_RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('access_token',''))" 2>/dev/null)
REFRESH_TOKEN=$(echo "$TOKEN_RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('refresh_token',''))" 2>/dev/null)
EXPIRES_IN=$(echo "$TOKEN_RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('expires_in',''))" 2>/dev/null)

if [[ -z "$ACCESS_TOKEN" ]]; then
    echo "ERROR: Token exchange failed."
    echo "Response: $TOKEN_RESPONSE"
    exit 1
fi

echo "Access token:  ${ACCESS_TOKEN:0:20}..."
echo "Refresh token: ${REFRESH_TOKEN:0:20}..."
echo "Expires in:    ${EXPIRES_IN}s"
echo ""

# ── Step 4: Write to .env ────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/.env"

# Create .env from example if it doesn't exist
if [[ ! -f "$ENV_FILE" && -f "$SCRIPT_DIR/.env.example" ]]; then
    cp "$SCRIPT_DIR/.env.example" "$ENV_FILE"
    echo "Created .env from .env.example"
fi

# Update or append each token value
update_env() {
    local key="$1" val="$2"
    if grep -q "^${key}=" "$ENV_FILE" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${val}|" "$ENV_FILE"
    else
        echo "${key}=${val}" >> "$ENV_FILE"
    fi
}

update_env "UPWORK_CLIENT_ID" "$UPWORK_CLIENT_ID"
update_env "UPWORK_CLIENT_SECRET" "$UPWORK_CLIENT_SECRET"
update_env "UPWORK_ACCESS_TOKEN" "$ACCESS_TOKEN"
update_env "UPWORK_REFRESH_TOKEN" "$REFRESH_TOKEN"

echo "Tokens written to $ENV_FILE"
echo ""
echo "═══════════════════════════════════════"
echo "  ✅ Setup complete"
echo "═══════════════════════════════════════"
echo ""
echo "The access token expires in ${EXPIRES_IN}s."
echo "The app will auto-refresh it using the refresh token."
echo "You won't need to run this script again."
