"""A small local server for trying out DocuVault webhooks.

    python scripts/webhook_receiver.py --secret whsec_...

It only needs Python itself, so it also works as an example for writing your own.
"""

import argparse
import hashlib
import hmac
import random
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

TOLERANCE_SECONDS = 300
MAX_BODY_BYTES = 1_000_000


def verify_signature(
    secret: str, header: str, timestamp: str, body: bytes, tolerance: int
) -> bool:
    try:
        seconds = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - seconds) > tolerance:
        return False  # too old: someone may be sending a captured request again
    message = f"{seconds}.".encode() + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v1={digest}".encode(), header.encode())


class Handler(BaseHTTPRequestHandler):
    secret = ""
    fail_rate = 0.0
    seen_deliveries: set[str] = set()

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY_BYTES:
            self.send_error(400)
            return
        body = self.rfile.read(length)  # the exact bytes, as they were signed

        valid = verify_signature(
            self.secret,
            self.headers.get("X-DocuVault-Signature", ""),
            self.headers.get("X-DocuVault-Timestamp", ""),
            body,
            TOLERANCE_SECONDS,
        )
        delivery_id = self.headers.get("X-DocuVault-Delivery", "")
        duplicate = delivery_id in self.seen_deliveries
        if valid:
            self.seen_deliveries.add(delivery_id)
        status = 500 if random.random() < self.fail_rate else 200

        print(f"event:     {self.headers.get('X-DocuVault-Event', '')!r}")
        print(f"delivery:  {delivery_id!r}")
        print(f"signature: {'valid' if valid else 'INVALID'}")
        print(f"duplicate: {'yes' if duplicate else 'no'}")
        # A real receiver must ignore the body if the signature is invalid.
        print(f"body:      {body.decode(errors='replace')!r}")
        print(f"answer:    {status}\n", flush=True)

        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass  # no default log lines


def main() -> None:
    parser = argparse.ArgumentParser(description="Receive DocuVault webhooks locally.")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--secret", required=True, help="the webhook's secret")
    parser.add_argument(
        "--fail-rate",
        type=float,
        default=0,
        help="probability (0 to 1) of answering 500, to try out retries",
    )
    args = parser.parse_args()
    if not 0 <= args.fail_rate <= 1:
        parser.error("--fail-rate must be between 0 and 1")
    Handler.secret = args.secret
    Handler.fail_rate = args.fail_rate

    # 127.0.0.1: only reachable from this computer
    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Listening on http://127.0.0.1:{args.port} (Ctrl+C to stop)\n", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
