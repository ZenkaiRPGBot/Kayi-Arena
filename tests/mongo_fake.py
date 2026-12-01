"""Deterministic Mongo subset for unit tests ONLY, not a server contract proof."""
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
from pymongo.errors import DuplicateKeyError


class FakeCollection:
    def __init__(self):
        self.docs = {}
        self.auto_seq = 0

    def create_index(self, *args, **kwargs):
        return "fixture_index"

    def _matches(self, doc, query):
        for key, expected in query.items():
            if key == "$or":
                if not any(self._matches(doc, q) for q in expected): return False
                continue
            if key == "$and":
                if not all(self._matches(doc, q) for q in expected): return False
                continue
            actual = doc.get(key)
            if isinstance(expected, dict) and any(k.startswith("$") for k in expected):
                for op, value in expected.items():
                    if op == "$in": ok = actual in value
                    elif op == "$nin": ok = actual not in value
                    elif op == "$ne": ok = actual != value
                    elif op == "$exists": ok = (key in doc) == value
                    elif op == "$gt": ok = actual is not None and actual > value
                    elif op == "$gte": ok = actual is not None and actual >= value
                    elif op == "$lt": ok = actual is not None and actual < value
                    elif op == "$lte": ok = actual is not None and actual <= value
                    else: raise NotImplementedError(op)
                    if not ok: return False
            elif actual != expected: return False
        return True

    def find_one(self, query, **kwargs):
        return next((deepcopy(d) for d in self.docs.values() if self._matches(d, query)), None)

    def find(self, query, projection=None, **kwargs):
        return [deepcopy(d) for d in self.docs.values() if self._matches(d, query)]

    def insert_one(self, doc, **kwargs):
        self.auto_seq += 1
        item = deepcopy(doc)
        key = item.setdefault("_id", f"auto_{self.auto_seq}")
        if key in self.docs: raise DuplicateKeyError("duplicate fixture ID")
        self.docs[key] = item
        return SimpleNamespace(inserted_id=key)

    def replace_one(self, query, doc, upsert=False, **kwargs):
        old = self.find_one(query)
        if old is not None:
            item = deepcopy(doc)
            item.setdefault("_id", old["_id"])
            self.docs[old["_id"]] = item
            return SimpleNamespace(matched_count=1, modified_count=int(old != item), upserted_id=None)
        if upsert:
            item = deepcopy(doc)
            item.setdefault("_id", query.get("_id"))
            key = self.insert_one(item).inserted_id
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=key)
        return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)

    def update_one(self, query, update, upsert=False, **kwargs):
        old = self.find_one(query)
        if old is None and not upsert:
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)
        item = deepcopy(old) if old else {k:v for k,v in query.items() if not k.startswith("$") and not isinstance(v,dict)}
        for op, values in update.items():
            if op == "$set" or (op == "$setOnInsert" and old is None): item.update(deepcopy(values))
            elif op == "$inc":
                for k,v in values.items(): item[k] = item.get(k,0) + v
            elif op == "$unset":
                for k in values: item.pop(k,None)
            elif op != "$setOnInsert": raise NotImplementedError(op)
        if old is None:
            key = self.insert_one(item).inserted_id
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=key)
        self.docs[old["_id"]] = item
        return SimpleNamespace(matched_count=1, modified_count=int(old != item), upserted_id=None)

    def delete_many(self, query, **kwargs):
        keys = [k for k,d in self.docs.items() if self._matches(d,query)]
        for k in keys: del self.docs[k]
        return SimpleNamespace(deleted_count=len(keys))

    def count_documents(self, query, **kwargs):
        return len(self.find(query))


class FakeMongoDatabase:
    def __init__(self):
        self._cols = {}
        self._lock = RLock()
        self.client = self

    def __getitem__(self, name):
        return self._cols.setdefault(name, FakeCollection())

    def command(self, *args, **kwargs):
        return {"ok": 1}

    def start_session(self):
        db = self
        class Session:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def with_transaction(self, callback, **kwargs):
                with db._lock:
                    snapshot = {n:deepcopy(c.docs) for n,c in db._cols.items()}
                    try: return callback(self)
                    except BaseException:
                        for n,c in db._cols.items(): c.docs = snapshot.get(n,{})
                        raise
        return Session()
