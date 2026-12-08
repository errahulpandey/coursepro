"""Recycle bin: snapshot a record and everything that depends on it before deleting, so it can be restored.

Dependent rows are discovered automatically through the schema's foreign keys.
"""
import json

from .utils import db, rows


def _children_map():
    """{parent_table: [(child_table, child_column, parent_column), ...]} from PRAGMA foreign_key_list."""
    result = {}
    tables = [r[0] for r in rows("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    for t in tables:
        for fk in db().execute(f"PRAGMA foreign_key_list({t})").fetchall():
            result.setdefault(fk["table"], []).append((t, fk["from"], fk["to"] or "id"))
    return result


def snapshot(table, row_id, extra=None):
    """Collect the row plus all dependants (breadth-first, parent before child)."""
    children = _children_map()
    collected, seen = [], set()
    queue = [(table, "id", row_id)]
    while queue:
        tbl, col, val = queue.pop(0)
        for r in rows(f"SELECT rowid AS _rid, * FROM {tbl} WHERE {col} = ?", (val,)):
            key = (tbl, r["_rid"])
            if key in seen:
                continue
            seen.add(key)
            data = {k: r[k] for k in r.keys() if k != "_rid"}
            collected.append({"table": tbl, "data": data})
            for child, child_col, parent_col in children.get(tbl, []):
                if child != tbl or child_col != col:
                    queue.append((child, child_col, r[parent_col] if parent_col in r.keys() else r["_rid"]))
    for tbl, col, val in (extra or []):
        for r in rows(f"SELECT * FROM {tbl} WHERE {col} = ?", (val,)):
            collected.append({"table": tbl, "data": dict(r)})
    return collected


def move_to_trash(entity, table, row_id, label, deleted_by, extra=None):
    payload = snapshot(table, row_id, extra)
    db().execute("INSERT INTO trash (entity, entity_id, label, payload, deleted_by) VALUES (?, ?, ?, ?, ?)",
                 (entity, row_id, label, json.dumps(payload, default=str), deleted_by))
    return payload


def _table_depth():
    """Depth of each table in the FK graph (referenced tables first)."""
    refs = {}
    for parent, kids in _children_map().items():
        for child, _c, _p in kids:
            if child != parent:
                refs.setdefault(child, set()).add(parent)
    depth = {}

    def d(t, stack=()):
        if t in depth:
            return depth[t]
        if t in stack:
            return 0
        depth[t] = 1 + max((d(p, stack + (t,)) for p in refs.get(t, ())), default=0)
        return depth[t]

    for t in set(refs) | {p for ps in refs.values() for p in ps}:
        d(t)
    return depth


def restore(trash_id):
    item = db().execute("SELECT * FROM trash WHERE id = ?", (trash_id,)).fetchone()
    if not item:
        return None
    restored = 0
    depth = _table_depth()
    entries = json.loads(item["payload"])
    entries.sort(key=lambda e: depth.get(e["table"], 0))  # stable: keeps parent-first order within a table
    for entry in entries:
        data = entry["data"]
        cols = ", ".join(data.keys())
        marks = ", ".join("?" * len(data))
        cur = db().execute(f"INSERT OR IGNORE INTO {entry['table']} ({cols}) VALUES ({marks})", list(data.values()))
        restored += cur.rowcount
    db().execute("DELETE FROM trash WHERE id = ?", (trash_id,))
    return item, restored
