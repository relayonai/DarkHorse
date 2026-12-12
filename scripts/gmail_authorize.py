"""One-time Gmail OAuth authorization for the DarkHorse operations mailbox.

Run this on a computer with a browser, signed in as the operations mailbox:

    pip install -e ".[gmail]"
    python scripts/gmail_authorize.py --client-secret client_secret.json --token secrets/gmail_token.json

`client_secret.json` is the OAuth client (type "Desktop app") from Google Cloud Console, with the Gmail API
enabled. Store the resulting token file in your secret manager and point GMAIL_TOKEN_FILE at it.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.brox.gmail_gateway import SCOPES  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client-secret", required=True)
    ap.add_argument("--token", default="secrets/gmail_token.json")
    args = ap.parse_args()

    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = InstalledAppFlow.from_client_secrets_file(args.client_secret, SCOPES).run_local_server(port=0)
    os.makedirs(os.path.dirname(args.token) or ".", exist_ok=True)
    fd = os.open(args.token, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(creds.to_json())
    print(f"Saved token to {args.token} (permissions 600). Keep it out of git.")


if __name__ == "__main__":
    main()
