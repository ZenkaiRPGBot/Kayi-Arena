"""Revalidate pinned candidates in disposable, inactive staging; never publish.

Run: python scripts/verify_one_piece_remediation.py
Optional real Mongo: KAYI_TEST_MONGO_URI must identify a loopback replica set.
Only aggregate evidence is printed; candidate rows are never written to disk.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import uuid4
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.database import CharacterDatabase, MongoCharacterDatabase, import_catalogue_batch, import_evaluation_batch
from app.scoring import RatingInput, score_record, classify_rarity_v02
BLOB = '162c4c9:data/audit/one_piece_audited_candidate_dataset.json'
SHA256 = 'd5ff3a8846eff6075fb096d7deb4c13f2c0f545e8b7cd60a47eaa2977e71999b'

def require(condition, message='Staging validation failed'):
    if not condition:
        raise RuntimeError(message)

def verify(db, payload):
    universe = payload['universe_id']
    db.create_universe(universe, 'Isolated candidate verification', active=False)
    rows = payload['evaluations']
    catalogue = {'format_version': payload['format_version'], 'batch_type': 'catalogue', 'universe_id': universe, 'characters': rows}
    catalogue_result = import_catalogue_batch(db, catalogue)
    evaluation_result = import_evaluation_batch(db, payload)
    require(catalogue_result.imported_count == 178)
    require(evaluation_result.imported_count == 178)
    entries = db.list_characters(universe)
    require(len(entries) == 178 and (not db.list_eligible_universes()))
    require(all((entry.status.value == 'draft' for entry in entries)))
    require(all((entry.power == row['power'] and dict(entry.fit) == row['fit'] for row in rows for entry in [db.get_character_entry(row['character_id'])])))
    return {'catalogue_imported': catalogue_result.imported_count, 'evaluations_imported': evaluation_result.imported_count, 'drafts': len(entries), 'eligible_universes': 0, 'published': 0}

def main():
    raw = subprocess.check_output(['git', 'show', BLOB], cwd=ROOT)
    require(hashlib.sha256(raw).hexdigest() == SHA256)
    payload = json.loads(raw)
    rows = payload['evaluations']
    require(len(rows) == len({row['character_id'] for row in rows}) == 178)
    for row in rows:
        scores = score_record(RatingInput(character_id=row['character_id'], power=row['power'], fit=row['fit'])).scores
        require(classify_rarity_v02(power=row['power'], role_fits=row['fit'], role_scores=scores).final_rarity == row['rarity'])
    result = {'candidate_sha256': SHA256, 'rarity_mismatches': 0}
    with CharacterDatabase() as db:
        result['sqlite'] = verify(db, payload)
        require(db._conn.execute('SELECT count(*) FROM published_datasets').fetchone()[0] == 0)
    uri = os.environ.get('KAYI_TEST_MONGO_URI')
    if uri:
        from pymongo import MongoClient
        parsed = urlsplit(uri)
        require(parsed.scheme == 'mongodb' and parsed.hostname in {'localhost', '127.0.0.1', '::1'})
        require(parsed.username is None and parsed.password is None and (',' not in parsed.netloc))
        name = 'kayi_staging_' + uuid4().hex
        with MongoClient(uri, serverSelectionTimeoutMS=5000, directConnection=True) as client:
            hello = client.admin.command('hello')
            require(hello.get('setName') and hello.get('isWritablePrimary'))
            try:
                result['mongo'] = verify(MongoCharacterDatabase(database=client[name]), payload)
                require(client[name].published_datasets.count_documents({}) == 0)
            finally:
                client.drop_database(name)
    else:
        result['mongo'] = 'not requested'
    print(json.dumps(result, sort_keys=True))
if __name__ == '__main__':
    main()
