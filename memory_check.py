"""Repeatable check that the No Movement page fits the 512 MB staging instance (#108).

    python memory_check.py            # exits 1 above LIMIT_MB

Starts the real app under gunicorn, the way Render does, with a synthetic ShipSidekick that is about
the size of the seven stores on 2026-12-22. No network, key or client data is used. Every page load
starts a new refresh, so old and new rows are in memory together. Reports the peak of all processes.
Linux only.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request

LIMIT_MB = 512
ROUNDS = 4
# store slug -> {tracking status: (shipments, carrier events on each)}
STORES = {
    "claritymd": {"pre-transit": (4500, 1), "in-transit": (500, 20)},
    "fascial-labs": {"pre-transit": (1600, 1), "in-transit": (6800, 20), "out-for-delivery": (600, 20)},
    "muravai": {"pre-transit": (1100, 1), "in-transit": (1800, 20)},
    "neurosmile": {"pre-transit": (120, 1), "in-transit": (180, 20)},
    "puravita": {"pre-transit": (1800, 1), "in-transit": (1250, 20)},
    "onset": {"pre-transit": (1600, 1), "in-transit": (1700, 20)},
    "vitalia": {"pre-transit": (2850, 1), "in-transit": (7800, 20), "out-for-delivery": (850, 20)},
}


def shipment(store, status, n, events, read):
    sid = f"{store}-{status}-{n:06d}"
    # One shipment in ten has a new scan on each read, so some rows can't be reused.
    text = f"Processed at synthetic carrier facility {read if n % 10 == 0 else 0}"
    return {"id": sid, "trackingCode": "SYN" + sid, "createdAt": "2026-12-01T10:00:00Z",
            "updatedAt": "2026-12-20T10:00:00Z", "voidStatus": None, "order": {"id": sid, "name": f"#{n}"},
            "returnAddress": {"name": "Synthetic", "street1": "x" * 200},
            "packages": [{"shippingLabel": {"createdAt": "2026-12-01T10:00:00Z", "url": "x" * 300},
                          "lineItems": [{"quantity": 1, "productVariant": {
                              "sku": f"SKU-{i}", "title": "x" * 100, "product": {"name": "Synthetic product"}}}
                              for i in range(2)]}],
            "tracker": {"status": status, "carrierCode": "usps", "trackingUrl": "https://track.example/" + sid,
                        "trackingDetails": [{"status": status, "message": f"{text} {e}", "source": "carrier",
                                             "createdAt": f"2026-12-{e % 18 + 2:02d}T{e % 24:02d}:00:00Z",
                                             "trackingLocation": {"city": "Synthetic", "state": "XX"}}
                                            for e in range(events)]}}


def synthetic_app():
    """What gunicorn serves: the real app, with only the ShipSidekick reply faked."""
    import app as app_module
    import ssk_source
    reads = {}

    class Reply:
        status_code, headers = 200, {}

        def __init__(self, text):
            self.text = text

        def json(self):
            return json.loads(self.text)  # decoded like a real reply

    def get(url, params=None, headers=None, timeout=None):
        store, status, page = headers["X-SSK-Client"], params["trackingStatus"], params["page"]
        count, events = STORES[store].get(status, (0, 0))
        if page == 1:
            reads[store, status] = reads.get((store, status), 0) + 1
        first, last = (page - 1) * params["limit"], min(page * params["limit"], count)
        rows = [shipment(store, status, n, events, reads[store, status]) for n in range(first, last)]
        return Reply(json.dumps({"data": rows, "hasMore": last < count}))

    ssk_source.requests.get = get
    ssk_source.SHIPMENT_CACHE_SECONDS = ssk_source.REFRESH_SECONDS = 0
    return app_module.app


def peak_mb(pid):
    pids = [pid] + [int(p) for p in open(f"/proc/{pid}/task/{pid}/children").read().split()]
    kb = 0
    for each in pids:
        kb += next(int(line.split()[1]) for line in open(f"/proc/{each}/status") if line.startswith("VmHWM"))
    return kb // 1024


def main():
    port = os.getenv("PORT", "5099")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SSK_", "INVENTORY_", "SHOPIFY_", "APP_", "DATABASE_"))}
    env.update(SSK_API_ENABLED="true", SSK_API_KEY_ALL="synthetic", WORKSPACE_USER="check",
               WORKSPACE_PASSWORD="check", SECRET_KEY="synthetic", PYTHONDONTWRITEBYTECODE="1")
    env.pop("WORKSPACE_PASSWORD_HASH", None)
    server = subprocess.Popen([sys.executable, "-m", "gunicorn", "memory_check:synthetic_app()",
                               "--bind", f"127.0.0.1:{port}"], env=env, stderr=subprocess.DEVNULL)
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/workspace", headers={
        "Authorization": "Basic " + base64.b64encode(b"check:check").decode(), "Accept-Encoding": "identity"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    peak, done, stamps, deadline = 0, 0, None, time.time() + 300
    try:
        while done < ROUNDS:
            if time.time() > deadline or server.poll() is not None:
                print(f"FAIL: only {done} of {ROUNDS} refreshes finished; peak {peak} MB")
                return 1
            time.sleep(1)
            try:
                body = json.load(opener.open(request, timeout=60))
            except OSError:
                continue  # still starting
            peak = max(peak, peak_mb(server.pid))
            now = {s["client_id"]: s.get("fetched_at") for s in body["sources"]}
            if all(now.values()) and (stamps is None or all(now[c] != stamps[c] for c in now)):
                done, stamps = done + 1, now
                print(f"refresh {done}: {len(now)} stores, {len(body['shipments']):,} shipments, peak {peak} MB", flush=True)
    finally:
        server.terminate()
        server.wait()
    print(("PASS" if peak <= LIMIT_MB else "FAIL") + f": peak {peak} MB, limit {LIMIT_MB} MB")
    return 0 if peak <= LIMIT_MB else 1


if __name__ == "__main__":
    sys.exit(main())
