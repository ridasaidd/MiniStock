"""MiniStock: small SQLite-backed inventory application."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import csv
import io
import json
import os
import sqlite3
from datetime import datetime, timezone

DB_PATH = os.environ.get("MINISTOCK_DB", os.path.join(os.path.dirname(__file__), "ministock.db"))


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL CHECK(length(trim(name)) > 0),
            sku TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK(length(trim(sku)) > 0),
            price REAL NOT NULL CHECK(price >= 0),
            quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity >= 0),
            low_stock_threshold INTEGER NOT NULL DEFAULT 5 CHECK(low_stock_threshold >= 0),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS adjustments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            delta INTEGER NOT NULL CHECK(delta != 0),
            reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
            created_at TEXT NOT NULL
        );
        """)


def products(search="", low=False):
    with connect() as db:
        query = "SELECT * FROM products WHERE (name LIKE ? OR sku LIKE ?)"
        args = [f"%{search}%", f"%{search}%"]
        if low:
            query += " AND quantity <= low_stock_threshold"
        query += " ORDER BY name COLLATE NOCASE, id"
        return [dict(row) for row in db.execute(query, args)]


def products_csv(search="", low=False):
    """Return a UTF-8-BOM CSV snapshot of products matching the requested view."""
    fields = ("id", "name", "sku", "price", "quantity", "low_stock_threshold", "created_at")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(products(search, low))
    return "\ufeff" + output.getvalue()


def create_product(data):
    name, sku = str(data.get("name", "")).strip(), str(data.get("sku", "")).strip()
    if not name or not sku:
        raise ValueError("Name and SKU are required.")
    price = float(data.get("price", 0))
    quantity = int(data.get("quantity", 0))
    threshold = int(data.get("low_stock_threshold", 5))
    if price < 0 or quantity < 0 or threshold < 0:
        raise ValueError("Price, quantity, and threshold cannot be negative.")
    with connect() as db:
        cur = db.execute("INSERT INTO products(name,sku,price,quantity,low_stock_threshold) VALUES(?,?,?,?,?)", (name, sku, price, quantity, threshold))
        pid = cur.lastrowid
        if quantity > 0:
            db.execute("INSERT INTO adjustments(product_id,delta,reason,created_at) VALUES(?,?,?,?)", (pid, quantity, "Initial stock", datetime.now(timezone.utc).isoformat()))
    return pid


def update_product(pid, data):
    name, sku = str(data.get("name", "")).strip(), str(data.get("sku", "")).strip()
    if not name or not sku:
        raise ValueError("Name and SKU are required.")
    price, threshold = float(data.get("price", 0)), int(data.get("low_stock_threshold", 5))
    if price < 0 or threshold < 0:
        raise ValueError("Price and threshold cannot be negative.")
    with connect() as db:
        cur = db.execute("UPDATE products SET name=?, sku=?, price=?, low_stock_threshold=? WHERE id=?", (name, sku, price, threshold, pid))
        if not cur.rowcount:
            raise LookupError("Product not found.")


def adjust(pid, delta, reason):
    delta, reason = int(delta), str(reason).strip()
    if not delta or not reason:
        raise ValueError("A non-zero quantity change and reason are required.")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT quantity FROM products WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise LookupError("Product not found.")
        if row["quantity"] + delta < 0:
            raise ValueError("Adjustment would make stock negative.")
        db.execute("UPDATE products SET quantity=? WHERE id=?", (row["quantity"] + delta, pid))
        db.execute("INSERT INTO adjustments(product_id,delta,reason,created_at) VALUES(?,?,?,?)", (pid, delta, reason, datetime.now(timezone.utc).isoformat()))


def history(pid):
    with connect() as db:
        if not db.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
            raise LookupError("Product not found.")
        return [dict(row) for row in db.execute("SELECT delta,reason,created_at FROM adjustments WHERE product_id=? ORDER BY id DESC", (pid,))]


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, value):
        raw = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")

    def do_GET(self):
        path = urlparse(self.path)
        if path.path == "/":
            raw = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        try:
            if path.path == "/api/products":
                query = parse_qs(path.query)
                self.respond(200, products(query.get("q", [""])[0], query.get("low", [""])[0] == "1"))
            elif path.path == "/api/products.csv":
                query = parse_qs(path.query)
                scope = query.get("scope", ["all"])[0]
                if scope not in ("all", "filtered"):
                    self.respond(400, {"error": "Unknown export scope."})
                    return
                search = query.get("q", [""])[0] if scope == "filtered" else ""
                low = scope == "filtered" and query.get("low", [""])[0] == "1"
                raw = products_csv(search, low).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="ministock-inventory.csv"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif path.path.startswith("/api/products/") and path.path.endswith("/history"):
                self.respond(200, history(int(path.path.split("/")[3])))
            else:
                self.respond(404, {"error": "Not found"})
        except (ValueError, LookupError) as exc:
            self.respond(400, {"error": str(exc)})

    def do_POST(self):
        try:
            if self.path == "/api/products":
                pid = create_product(self.body())
                self.respond(201, {"id": pid})
            elif self.path.startswith("/api/products/") and self.path.endswith("/adjustments"):
                pid = int(self.path.split("/")[3])
                data = self.body()
                adjust(pid, data.get("delta", 0), data.get("reason", ""))
                self.respond(200, {"ok": True})
            else:
                self.respond(404, {"error": "Not found"})
        except sqlite3.IntegrityError as exc:
            self.respond(409, {"error": "SKU already exists or product data is invalid."})
        except (ValueError, LookupError, TypeError) as exc:
            self.respond(400, {"error": str(exc)})

    def do_PUT(self):
        try:
            pid = int(self.path.split("/")[3])
            update_product(pid, self.body())
            self.respond(200, {"ok": True})
        except sqlite3.IntegrityError:
            self.respond(409, {"error": "SKU already exists or product data is invalid."})
        except (ValueError, LookupError, TypeError, IndexError) as exc:
            self.respond(400, {"error": str(exc)})

    def do_DELETE(self):
        try:
            pid = int(self.path.split("/")[3])
            with connect() as db:
                cur = db.execute("DELETE FROM products WHERE id=?", (pid,))
                if not cur.rowcount:
                    raise LookupError("Product not found.")
            self.respond(200, {"ok": True})
        except (ValueError, LookupError, IndexError) as exc:
            self.respond(404, {"error": str(exc)})

    def log_message(self, *_):
        pass


PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MiniStock — Inventory</title><style>
:root{font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;color:#182531;background:#f4f7f8;font-synthesis:none}*{box-sizing:border-box}body{margin:0}header{background:#123d3b;color:white;padding:24px max(24px,calc((100vw - 1100px)/2));display:flex;align-items:center;justify-content:space-between}header h1{font-size:24px;margin:0}header p{margin:4px 0 0;color:#bdd2ce;font-size:14px}.wrap{max-width:1100px;padding:32px 24px;margin:auto}.toolbar{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}input,button{font:inherit;border:1px solid #d5dfe0;border-radius:8px;padding:10px 12px;background:white;color:inherit}input:focus{outline:2px solid #4ba897}.search{flex:1;min-width:190px}.check{display:flex;align-items:center;gap:8px;padding:0 12px;background:white;border:1px solid #d5dfe0;border-radius:8px;font-size:14px}.check input{accent-color:#167565}.primary{background:#167565;color:white;border:0;font-weight:650;cursor:pointer}.primary:hover{background:#10594d}button{cursor:pointer}.card{background:white;border:1px solid #e1e8e9;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px #18342b08}.table-scroll{overflow:auto}table{width:100%;border-collapse:collapse;min-width:700px}th,td{text-align:left;padding:14px 18px;border-bottom:1px solid #edf0f1}th{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#687a7f;background:#fbfcfc}td{font-size:14px}tbody tr:last-child td{border:0}.sku{color:#607277;font-family:ui-monospace,monospace}.badge{display:inline-block;padding:4px 8px;border-radius:20px;background:#e8f4ef;color:#17614f;font-size:12px}.badge.low{background:#fff1df;color:#94540b}.actions{display:flex;gap:7px}.small{padding:7px 9px;font-size:13px}.empty{padding:50px 20px;text-align:center;color:#718087}.empty strong{display:block;color:#23343b;margin-bottom:6px}.overlay{position:fixed;inset:0;background:#10242688;display:none;align-items:center;justify-content:center;padding:18px;z-index:2}.modal{width:min(480px,100%);background:white;padding:24px;border-radius:14px;max-height:90vh;overflow:auto}.modal h2{margin:0 0 18px}.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:13px}.field{display:flex;flex-direction:column;gap:6px;font-size:13px;color:#52646a}.field.full{grid-column:1/-1}.field input{width:100%}.modal-actions{display:flex;justify-content:flex-end;gap:9px;margin-top:20px}.history{list-style:none;padding:0;margin:0}.history li{padding:12px 0;border-bottom:1px solid #edf0f1;display:flex;justify-content:space-between;gap:12px}.history time{font-size:12px;color:#718087}.notice{margin:0 0 14px;padding:10px 12px;background:#fff2ee;border-radius:8px;color:#a23a25;display:none}@media(max-width:600px){.wrap{padding:22px 14px}header{padding:18px 16px}.form-grid{grid-template-columns:1fr}.field.full{grid-column:auto}.toolbar .primary{width:100%}}
</style></head><body><header><div><h1>MiniStock</h1><p>Simple inventory, always in hand.</p></div><button class="primary" onclick="openProduct()">＋ Add product</button></header><main class="wrap"><div class="toolbar"><input id="search" class="search" placeholder="Search name or SKU…" aria-label="Search products"><label class="check"><input type="checkbox" id="low"> Low stock only</label><button type="button" onclick="exportCsv('all')">Export all CSV</button><button type="button" onclick="exportCsv('filtered')">Export filtered CSV</button></div><section class="card"><div id="content"></div></section></main><div class="overlay" id="overlay" onclick="if(event.target===this)closeModal()"><section class="modal" id="modal"></section></div><script>
const $=s=>document.querySelector(s);let editing=null;const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));async function api(url,opts={}){let r=await fetch(url,{...opts,headers:{'Content-Type':'application/json',...(opts.headers||{})}});let d=await r.json();if(!r.ok)throw Error(d.error||'Something went wrong');return d}function money(v){return '$'+Number(v).toFixed(2)}function exportCsv(scope){const params=new URLSearchParams({scope});if(scope==='filtered'){params.set('q',$('#search').value);params.set('low',$('#low').checked?'1':'0')}location.href='/api/products.csv?'+params.toString()}async function load(){try{let p=await api('/api/products?q='+encodeURIComponent($('#search').value)+'&low='+($('#low').checked?'1':'0'));$('#content').innerHTML=p.length?`<div class="table-scroll"><table><thead><tr><th>Product</th><th>SKU</th><th>On hand</th><th>Unit price</th><th></th></tr></thead><tbody>${p.map(x=>`<tr><td><strong>${esc(x.name)}</strong></td><td class="sku">${esc(x.sku)}</td><td><span class="badge ${x.quantity<=x.low_stock_threshold?'low':''}">${x.quantity} ${x.quantity<=x.low_stock_threshold?'· Low':''}</span></td><td>${money(x.price)}</td><td><div class="actions"><button class="small" onclick="adjust(${x.id},${x.quantity})">Adjust</button><button class="small" onclick="history(${x.id},'${esc(x.name)}')">History</button><button class="small" onclick="edit(${x.id})">Edit</button><button class="small" onclick="removeProduct(${x.id},'${esc(x.name)}')">Delete</button></div></td></tr>`).join('')}</tbody></table></div>`:'<div class="empty"><strong>No products yet</strong>Add a product to get your inventory started.</div>'}catch(e){alert(e.message)}}function show(html){$('#modal').innerHTML=html;$('#overlay').style.display='flex'}function closeModal(){$('#overlay').style.display='none'}function openProduct(){editing=null;show(`<h2>Add product</h2><form onsubmit="save(event)"><div class="form-grid"><label class="field">Product name<input name="name" required></label><label class="field">SKU<input name="sku" required></label><label class="field">Unit price<input name="price" type="number" min="0" step="0.01" value="0" required></label><label class="field">Low-stock threshold<input name="low_stock_threshold" type="number" min="0" value="5" required></label><label class="field full">Initial quantity<input name="quantity" type="number" min="0" value="0" required></label></div><div class="modal-actions"><button type="button" onclick="closeModal()">Cancel</button><button class="primary">Create product</button></div></form>`)}async function save(e){e.preventDefault();let data=Object.fromEntries(new FormData(e.target));data.price=Number(data.price);data.low_stock_threshold=Number(data.low_stock_threshold);if(!editing)data.quantity=Number(data.quantity);try{await api(editing?'/api/products/'+editing:'/api/products',{method:editing?'PUT':'POST',body:JSON.stringify(data)});closeModal();load()}catch(err){alert(err.message)}}async function edit(id){try{let x=(await api('/api/products')).find(y=>y.id===id);editing=id;show(`<h2>Edit product</h2><form onsubmit="save(event)"><div class="form-grid"><label class="field">Product name<input name="name" value="${esc(x.name)}" required></label><label class="field">SKU<input name="sku" value="${esc(x.sku)}" required></label><label class="field">Unit price<input name="price" type="number" min="0" step="0.01" value="${x.price}" required></label><label class="field">Low-stock threshold<input name="low_stock_threshold" type="number" min="0" value="${x.low_stock_threshold}" required></label><div class="field full">Quantity (use Adjust to change stock)<strong>${x.quantity} on hand</strong></div></div><div class="modal-actions"><button type="button" onclick="closeModal()">Cancel</button><button class="primary">Save changes</button></div></form>`)}catch(e){alert(e.message)}}async function adjust(id,qty){show(`<h2>Adjust stock</h2><p>Current quantity: <strong>${qty}</strong></p><form onsubmit="submitAdjustment(event,${id})"><div class="form-grid"><label class="field">Change in quantity (+ / −)<input name="delta" type="number" step="1" required placeholder="e.g. 8 or -2"></label><label class="field">Reason<input name="reason" required placeholder="Sale, delivery, correction…"></label></div><div class="modal-actions"><button type="button" onclick="closeModal()">Cancel</button><button class="primary">Save adjustment</button></div></form>`)}async function submitAdjustment(e,id){e.preventDefault();let f=new FormData(e.target);try{await api(`/api/products/${id}/adjustments`,{method:'POST',body:JSON.stringify({delta:Number(f.get('delta')),reason:f.get('reason')})});closeModal();load()}catch(err){alert(err.message)}}async function history(id,name){try{let h=await api(`/api/products/${id}/history`);show(`<h2>Stock history · ${esc(name)}</h2>${h.length?`<ul class="history">${h.map(x=>`<li><span><strong>${x.delta>0?'+':''}${x.delta}</strong> · ${esc(x.reason)}</span><time>${new Date(x.created_at).toLocaleString()}</time></li>`).join('')}</ul>`:'<p>No stock adjustments yet.</p>'}<div class="modal-actions"><button onclick="closeModal()">Close</button></div>`)}catch(e){alert(e.message)}}async function removeProduct(id,name){if(!confirm(`Delete ${name} and its stock history?`))return;try{await api('/api/products/'+id,{method:'DELETE'});load()}catch(e){alert(e.message)}}$('#search').addEventListener('input',load);$('#low').addEventListener('change',load);load();
</script></body></html>'''

if __name__ == "__main__":
    initialize()
    server = ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8000"))), Handler)
    print(f"MiniStock running at http://{server.server_address[0]}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
