# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
import csv
import hashlib
import json
from pathlib import Path
import re
import sync
CACHE_NAME = 'verified_index.json'
SCHEMA = 1

def record(run, snapshot, snapshot_hash, indexes, save):
    server, version = (snapshot.get('server_id'), snapshot.get('version'))
    if not isinstance(server, str) or not server or type(version) is not int:
        return
    save(run.parent / CACHE_NAME, {'schema': SCHEMA, 'run': run.name, 'snapshot_hash': snapshot_hash, 'server': server, 'version': version, 'indexes': indexes})

def load(run, client):
    from library_resume import safe_path
    try:
        receipt = json.loads((run.parent / CACHE_NAME).read_bytes())
        if not isinstance(receipt, dict) or receipt.get('schema') != SCHEMA or (not re.fullmatch('\\d{8}_\\d{6}_[0-9a-f]{6}', receipt['run'])) or (not isinstance(receipt['server'], str)) or (not receipt['server']) or (type(receipt['version']) is not int) or (not isinstance(receipt['indexes'], dict)):
            return None
        if client.library_revision() != (receipt['server'], receipt['version']):
            return None
        path = safe_path(run.parent, receipt['run'] + '/snapshot.json')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt['snapshot_hash']:
            return None
        snapshot = json.loads(raw)
        if (snapshot['server_id'], snapshot['version']) != (receipt['server'], receipt['version']):
            return None
        return (receipt, snapshot)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None

def matching_rows(library, snapshot):
    reg, atts, _ = sync._index_zotero(snapshot['items'], snapshot['collections'])
    storage = sync.zotero_data_dir() / 'storage'
    try:
        with (library / 'indexes' / 'status.csv').open(encoding='utf-8-sig', newline='') as file:
            records = list(csv.DictReader(file))
        rows = {row['citekey']: row for row in records}
        if len(rows) != len(records) or len(rows) != sum((bool(d.get('citationKey')) for d in reg.values())):
            return None
        for key, data in reg.items():
            ck = data.get('citationKey')
            if not ck:
                continue
            row = rows[ck]
            folder = library / 'papers' / ck
            lang_zh = sync.chinese_full_text(data, folder, ck)
            has = sync.paper_files_present(folder, ck, lang_zh)
            pdf = sync.primary_pdf(key, ck, atts, storage=storage)
            fields = {'zotero_key': key, 'lang': 'zh' if lang_zh else 'en', 'pdf': str(bool(pdf)), 'full': str(has['_FULL']), 'note': str(has['_Note']), 'zh': str(has['_ZH'])}
            if any((row.get(name) != value for name, value in fields.items())):
                return None
        return rows
    except (KeyError, OSError, UnicodeError, csv.Error):
        return None
