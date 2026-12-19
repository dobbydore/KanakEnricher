"""Helper script to exchange an OAuth code for a permanent Shopify Admin API token."""
import urllib.parse
import webbrowser
import requests
from pathlib import Path

SCOPES = "write_products,read_products,write_files,read_files"
REDIRECT_URI = "https://localhost:5055"

def main():
    print("\n=======================================================")
    print("  Shopify Admin API Token Generator (Direct OAuth)")
    print("=======================================================\n")

    store = input("1. Enter your Shopify store domain (e.g. your-store.myshopify.com): ").strip()
    store = store.replace("https://", "").replace("http://", "").rstrip("/")
    if not store:
        print("Error: Store domain cannot be empty.")
        return

    client_id = input("2. Enter your Client ID (from dev.shopify.com -> App setup): ").strip()
    if not client_id:
        print("Error: Client ID cannot be empty.")
        return

    client_secret = input("3. Enter your Client Secret (from dev.shopify.com -> App setup): ").strip()
    if not client_secret:
        print("Error: Client Secret cannot be empty.")
        return

    auth_url = (
        f"https://{store}/admin/oauth/authorize"
        f"?client_id={urllib.parse.quote(client_id)}"
        f"&scope={urllib.parse.quote(SCOPES)}"
        f"&redirect_uri={urllib.parse.quote(REDIRECT_URI)}"
    )

    print("\n-------------------------------------------------------")
    print("STEP A: Open this URL in your web browser:")
    print(f"\n{auth_url}\n")
    print("-------------------------------------------------------")

    open_choice = input("Would you like to open this URL automatically in your default browser? (y/n): ").strip().lower()
    if open_choice in ("y", "yes"):
        try:
            webbrowser.open(auth_url)
        except Exception:
            print("Could not launch browser automatically. Please open the URL manually above.")

    print("\nSTEP B: In your browser:")
    print("  1. Approve/Install the app permissions.")
    print("  2. When finished, your browser will navigate to a URL starting with:")
    print("     https://localhost:5055/?code=...")
    print("     (It is completely normal if the page says 'site cannot be reached')")
    print("  3. Copy that entire URL from your browser address bar.\n")

    redirect_input = input("STEP C: Paste the redirected URL (or the 'code=' value) here: ").strip()
    code = redirect_input
    if "code=" in redirect_input:
        parsed = urllib.parse.urlparse(redirect_input)
        params = urllib.parse.parse_qs(parsed.query)
        code = params.get("code", [redirect_input])[0]

    if not code:
        print("Error: Could not extract a valid code.")
        return

    print("\nRequesting permanent Admin API access token from Shopify...")
    token_url = f"https://{store}/admin/oauth/access_token"
    try:
        resp = requests.post(token_url, json={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code
        }, timeout=30)
        data = resp.json()
    except Exception as exc:
        print(f"\nError contacting Shopify: {exc}")
        return

    if "access_token" in data:
        token = data["access_token"]
        print("\n=======================================================")
        print(" SUCCESS! Your SHOPIFY_ADMIN_TOKEN is:")
        print(f" {token}")
        print("=======================================================\n")

        env_path = Path(__file__).resolve().parent / ".env"
        if env_path.exists():
            update = input("Would you like to automatically save this to your .env file? (y/n): ").strip().lower()
            if update in ("y", "yes"):
                lines = env_path.read_text(encoding="utf-8").splitlines()
                new_lines = []
                store_updated = False
                token_updated = False
                for line in lines:
                    if line.startswith("SHOPIFY_STORE="):
                        new_lines.append(f"SHOPIFY_STORE={store}")
                        store_updated = True
                    elif line.startswith("SHOPIFY_ADMIN_TOKEN="):
                        new_lines.append(f"SHOPIFY_ADMIN_TOKEN={token}")
                        token_updated = True
                    else:
                        new_lines.append(line)
                if not store_updated:
                    new_lines.insert(0, f"SHOPIFY_STORE={store}")
                if not token_updated:
                    new_lines.insert(1, f"SHOPIFY_ADMIN_TOKEN={token}")
                env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                print(f"Updated {env_path.name} successfully!\n")
    else:
        error_msg = data.get("error_description") or data.get("error") or data
        print(f"\nFailed to get token from Shopify: {error_msg}")

if __name__ == "__main__":
    main()
