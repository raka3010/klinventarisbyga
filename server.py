import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DATABASE_PATH = DATA_DIR / "inventory.sqlite3"
PORT = int(os.environ.get("PORT", "8080"))
MAX_BODY_SIZE = 8 * 1024 * 1024
TOKEN_TTL_SECONDS = 12 * 60 * 60
USERS = {
    "raka": ("Raka", os.environ.get("INVENTORY_PASSWORD_RAKA", "")),
    "doni": ("Doni", os.environ.get("INVENTORY_PASSWORD_DONI", "")),
    "arga": ("Arga", os.environ.get("INVENTORY_PASSWORD_ARGA", "")),
}
TOKENS = {}
TOKENS_LOCK = threading.Lock()


def connect_database():
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def initialize_database():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect_database() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS shared_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                revision INTEGER NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS audit_events_created_at_idx ON audit_events (created_at DESC, id DESC)"
        )


def record_map(items):
    result = {}
    for index, item in enumerate(items):
        if isinstance(item, dict):
            key = str(item.get("id") or f"__index_{index}")
            result[key] = item
    return result


def changed_fields(before, after):
    keys = set(before) | set(after)
    return sorted(key for key in keys if before.get(key) != after.get(key))


def translated_fields(fields):
    labels = {
        "name": "nama",
        "barcode": "barcode",
        "category": "kategori",
        "price": "harga",
        "minStock": "batas minimum",
        "stock": "stok",
        "employeeId": "ID staff",
        "department": "departemen",
        "position": "jabatan",
        "location": "cabang",
        "penempatan": "penempatan",
        "phone": "nomor telepon",
        "email": "email",
        "status": "status",
        "contractStartDate": "awal kontrak",
        "contractEndDate": "akhir kontrak",
        "assignmentType": "jenis penyerahan",
        "sourceType": "sumber aset",
        "assetName": "nama aset",
        "assetCategory": "kategori aset",
        "trackingCode": "kode barcode aset",
        "serialNumber": "nomor seri",
        "qty": "jumlah",
        "assignedDate": "tanggal penyerahan",
        "dueDate": "tanggal pengembalian",
        "returnedAt": "waktu pengembalian",
        "returnCondition": "kondisi pengembalian",
        "returnLocation": "lokasi pengembalian",
        "returnNote": "catatan pengembalian",
        "condition": "kondisi",
        "note": "catatan",
    }
    return ", ".join(labels.get(field, field) for field in fields)


def build_audit_events(previous, current, operation):
    counts = (
        f"{len(current.get('products', []))} barang, "
        f"{len(current.get('transactions', []))} transaksi, "
        f"{len(current.get('staff', []))} staff, "
        f"{len(current.get('assetAssignments', []))} catatan aset"
    )
    if operation == "restore":
        return [("Pemulihan data", f"Data inventaris dipulihkan dari file backup ({counts}).")]
    if operation == "reset":
        return [("Reset data", f"Data inventaris dikembalikan ke data awal ({counts}).")]
    if previous is None:
        return [("Inisialisasi data", "Data awal KL Inventaris dibuat di server NAS.")]

    events = []
    old_products = record_map(previous.get("products", []))
    new_products = record_map(current.get("products", []))
    old_transactions = record_map(previous.get("transactions", []))
    new_transactions = record_map(current.get("transactions", []))
    old_staff = record_map(previous.get("staff", []))
    new_staff = record_map(current.get("staff", []))
    old_assignments = record_map(previous.get("assetAssignments", []))
    new_assignments = record_map(current.get("assetAssignments", []))

    new_transaction_product_ids = {
        str(transaction.get("productId"))
        for key, transaction in new_transactions.items()
        if key not in old_transactions and transaction.get("productId") is not None
    }

    for key in sorted(set(old_products) | set(new_products)):
        before = old_products.get(key)
        after = new_products.get(key)
        name = str((after or before).get("name") or "barang")
        if before is None:
            events.append(("Barang ditambahkan", f"Barang ditambahkan: {name}."))
        elif after is None:
            events.append(("Barang dihapus", f"Barang dihapus: {name}."))
        else:
            fields = changed_fields(before, after)
            if not fields:
                continue
            if fields == ["stock"] and key in new_transaction_product_ids:
                continue
            if fields == ["stock"]:
                events.append(("Stok barang diubah", f"Stok {name} diubah."))
            else:
                events.append((
                    "Data barang diubah",
                    f"Data barang {name} diubah. Kolom: {translated_fields(fields)}."
                ))

    for key in sorted(set(old_transactions) | set(new_transactions)):
        before = old_transactions.get(key)
        after = new_transactions.get(key)
        transaction = after or before
        if before is not None and after is not None and not changed_fields(before, after):
            continue
        transaction_type = str(transaction.get("type", "")).upper()
        if after is None:
            action = "Transaksi dihapus"
        elif before is not None:
            action = "Transaksi diubah"
        elif transaction_type == "IN":
            action = "Barang masuk"
        elif transaction_type == "OUT":
            action = "Barang keluar"
        else:
            action = "Transaksi ditambahkan"
        product_name = str(transaction.get("productName") or "barang")
        quantity = transaction.get("qty", "?")
        location = str(transaction.get("location") or "lokasi tidak diketahui")
        verb = "dihapus" if after is None else "dicatat" if before is None else "diubah"
        events.append((
            action,
            f"Transaksi {product_name} {verb}: {quantity} unit di {location}."
        ))

    for key in sorted(set(old_staff) | set(new_staff)):
        before = old_staff.get(key)
        after = new_staff.get(key)
        name = str((after or before).get("name") or "staff")
        if before is None:
            events.append(("Staff ditambahkan", f"Staff ditambahkan: {name}."))
        elif after is None:
            events.append(("Staff dihapus", f"Staff dihapus: {name}."))
        else:
            fields = changed_fields(before, after)
            if fields:
                events.append((
                    "Data staff diubah",
                    f"Data staff {name} diubah. Kolom: {translated_fields(fields)}."
                ))

    for key in sorted(set(old_assignments) | set(new_assignments)):
        before = old_assignments.get(key)
        after = new_assignments.get(key)
        assignment = after or before
        staff_id = str(assignment.get("staffId") or "")
        staff = new_staff.get(staff_id) or old_staff.get(staff_id) or {}
        staff_name = str(staff.get("name") or "staff tidak diketahui")
        asset_name = str(assignment.get("assetName") or "aset")
        if before is None:
            events.append((
                "Aset diserahkan",
                f"{asset_name} diserahkan kepada {staff_name}."
            ))
        elif after is None:
            events.append((
                "Penyerahan aset dihapus",
                f"Catatan penyerahan {asset_name} untuk {staff_name} dihapus."
            ))
        else:
            fields = changed_fields(before, after)
            if not fields:
                continue
            if before.get("status") != after.get("status"):
                new_status = str(after.get("status") or "status tidak diketahui")
                if new_status == "returned":
                    action = "Aset dikembalikan"
                elif new_status == "pickup_pending":
                    action = "Aset menunggu pengambilan"
                elif new_status == "damaged":
                    action = "Aset rusak atau hilang"
                elif new_status == "active":
                    action = "Aset aktif"
                else:
                    action = "Status aset diubah"
                events.append((action, f"{asset_name} untuk {staff_name}: {new_status}."))
            else:
                events.append((
                    "Data penyerahan aset diubah",
                    f"Data {asset_name} untuk {staff_name} diubah. Kolom: {translated_fields(fields)}."
                ))

    if not events and previous != current:
        events.append(("Data inventaris diubah", "Perubahan data inventaris disimpan."))
    return [(action, detail[:1000]) for action, detail in events]


class RequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(APP_DIR), **kwargs)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "Content-Length tidak valid."})
            return None
        if length < 1 or length > MAX_BODY_SIZE:
            self.send_json(413, {"error": "Ukuran permintaan tidak valid atau terlalu besar."})
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(400, {"error": "JSON tidak valid."})
            return None

    def authenticated_user(self):
        authorization = self.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            return None
        token = authorization[7:]
        now = time.time()
        with TOKENS_LOCK:
            expired = [key for key, session in TOKENS.items() if session["expires_at"] <= now]
            for key in expired:
                TOKENS.pop(key, None)
            session = TOKENS.get(token)
            return session["user"] if session else None

    def require_authentication(self):
        user = self.authenticated_user()
        if user is None:
            self.send_json(401, {"error": "Autentikasi diperlukan."})
        return user

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == "/api/health":
            self.send_json(200, {"ok": True})
            return
        if path.path == "/api/me":
            user = self.require_authentication()
            if user is not None:
                self.send_json(200, {"user": user})
            return
        if path.path == "/api/audit":
            if self.require_authentication() is None:
                return
            query = parse_qs(path.query)
            try:
                limit = min(max(int(query.get("limit", ["100"])[0]), 1), 200)
                offset = max(int(query.get("offset", ["0"])[0]), 0)
            except ValueError:
                self.send_json(400, {"error": "Parameter halaman riwayat tidak valid."})
                return
            with connect_database() as connection:
                rows = connection.execute(
                    """
                    SELECT id, created_at, actor, action, detail
                    FROM audit_events
                    ORDER BY id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (limit, offset)
                ).fetchall()
            self.send_json(200, {"events": [dict(row) for row in rows]})
            return
        if path.path != "/api/state":
            super().do_GET()
            return
        if self.require_authentication() is None:
            return

        with connect_database() as connection:
            row = connection.execute(
                "SELECT revision, payload FROM shared_state WHERE id = 1"
            ).fetchone()
        if row is None:
            self.send_json(404, {"initialized": False})
            return
        self.send_json(200, {
            "revision": row["revision"],
            "data": json.loads(row["payload"])
        })

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/api/logout":
            if self.require_authentication() is None:
                return
            token = self.headers.get("Authorization", "")[7:]
            with TOKENS_LOCK:
                TOKENS.pop(token, None)
            self.send_json(200, {"ok": True})
            return
        if path != "/api/login":
            self.send_json(404, {"error": "Endpoint tidak ditemukan."})
            return
        request = self.read_json()
        if request is None:
            return
        username = request.get("username", "") if isinstance(request, dict) else ""
        password = request.get("password", "") if isinstance(request, dict) else ""
        if not isinstance(username, str) or not isinstance(password, str):
            self.send_json(401, {"error": "Nama pengguna atau password tidak sesuai."})
            return
        configured_user = USERS.get(username.strip().lower())
        if configured_user is None or not hmac.compare_digest(
            password.encode("utf-8"), configured_user[1].encode("utf-8")
        ):
            self.send_json(401, {"error": "Nama pengguna atau password tidak sesuai."})
            return
        user = {"username": username.strip().lower(), "name": configured_user[0]}
        token = secrets.token_urlsafe(32)
        with TOKENS_LOCK:
            TOKENS[token] = {
                "user": user,
                "expires_at": time.time() + TOKEN_TTL_SECONDS,
            }
        self.send_json(200, {"token": token, "user": user})

    def do_PUT(self):
        if urlsplit(self.path).path != "/api/state":
            self.send_json(404, {"error": "Endpoint tidak ditemukan."})
            return
        user = self.require_authentication()
        if user is None:
            return
        request = self.read_json()
        if request is None:
            return

        revision = request.get("revision") if isinstance(request, dict) else None
        data = request.get("data") if isinstance(request, dict) else None
        operation = request.get("operation", "") if isinstance(request, dict) else ""
        if operation not in ("", "initialize", "restore", "reset"):
            self.send_json(400, {"error": "Jenis perubahan data tidak valid."})
            return
        required_lists = ("products", "transactions", "staff", "assetAssignments")
        if not isinstance(revision, int) or revision < 0:
            self.send_json(400, {"error": "Revisi data tidak valid."})
            return
        if not isinstance(data, dict) or any(not isinstance(data.get(key), list) for key in required_lists):
            self.send_json(400, {"error": "Struktur data inventaris tidak valid."})
            return

        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        try:
            with connect_database() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT revision, payload FROM shared_state WHERE id = 1"
                ).fetchone()
                if row is not None and operation == "initialize":
                    connection.rollback()
                    self.send_json(400, {"error": "Inisialisasi hanya diperbolehkan untuk database baru."})
                    return
                if row is None:
                    if revision != 0:
                        connection.rollback()
                        self.send_json(409, {"error": "Data bersama sudah dibuat oleh perangkat lain."})
                        return
                    previous = None
                    next_revision = 1
                    connection.execute(
                        "INSERT INTO shared_state (id, revision, payload) VALUES (1, ?, ?)",
                        (next_revision, payload)
                    )
                else:
                    if row["revision"] != revision:
                        connection.rollback()
                        self.send_json(409, {"error": "Data server berubah dari perangkat lain."})
                        return
                    previous = json.loads(row["payload"])
                    next_revision = revision + 1
                    connection.execute(
                        """
                        UPDATE shared_state
                        SET revision = ?, payload = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = 1
                        """,
                        (next_revision, payload)
                    )
                if operation != "initialize":
                    events = build_audit_events(previous, data, operation)
                    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    connection.executemany(
                        """
                        INSERT INTO audit_events (created_at, actor, action, detail)
                        VALUES (?, ?, ?, ?)
                        """,
                        [(created_at, user["name"], action, detail) for action, detail in events]
                    )
                connection.commit()
        except (sqlite3.Error, ValueError, TypeError):
            self.send_json(500, {"error": "Gagal menyimpan database atau riwayat perubahan di NAS."})
            return
        self.send_json(200, {"revision": next_revision})


if __name__ == "__main__":
    passwords = [password for _, password in USERS.values()]
    if any(len(password) < 14 or password.startswith("REPLACE_WITH") for password in passwords):
        raise SystemExit("Isi password Raka, Doni, dan Arga minimal 14 karakter pada file .env.")
    if len(set(passwords)) != len(passwords):
        raise SystemExit("Password Raka, Doni, dan Arga harus berbeda.")
    initialize_database()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), RequestHandler)
    print(f"KL Inventaris shared server listening on port {PORT}", flush=True)
    server.serve_forever()
