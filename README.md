# MiniStock

A small, standalone SQLite-backed inventory application. It provides product management, searchable/low-stock views, and an append-only stock adjustment history.

## Run

Requires Python 3.9+ (standard library only).

```sh
python3 app.py
```

Open <http://127.0.0.1:8000>. Set `MINISTOCK_DB` to choose another SQLite file; `HOST` and `PORT` can configure the local listener.

## Tests

```sh
python3 -m unittest -v
```
