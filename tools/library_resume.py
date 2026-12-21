# Library Sync standalone export; LicensePending. See release/BUILD.md.
from __future__ import annotations
import copy
import datetime as dt
import json
import os
from pathlib import Path, PurePosixPath
import re
import uuid
import library_sync as s
LEGACY_RUN = None
LEGACY_PAPERS = {}
SAFE_PHASES = {None, 'preflight', 'snapshot', 'index_stage'}
SHA = re.compile('[0-9a-f]{64}\\Z')
RUN_ID = re.compile('[0-9]{8}_[0-9]{6}_[0-9a-f]{6}\\Z')

def read_json(path):

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key}')
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=unique)

def safe_path(root, relative):
    if not isinstance(relative, str) or not relative or '\\' in relative or (':' in relative) or any((ord(c) < 32 for c in relative)):
        raise ValueError('Invalid relative path')
    parts = relative.split('/')
    if any((not p or p in ('.', '..') or p.endswith(('.', ' ')) for p in parts)):
        raise ValueError('Non-canonical relative path')
    if PurePosixPath(relative).is_absolute():
        raise ValueError('Absolute paths are forbidden')
    root = Path(root)
    target = root.joinpath(*parts)
    cursor = root
    for part in parts:
        cursor /= part
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise ValueError('Symlink/junction paths are forbidden')
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('Path escapes its root')
    return target

def source_record(run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('Invalid original RUN_ID')
    path = safe_path(s.RUNS, run_id + '/state.json')
    digest = s.sha256(path)
    state = read_json(path)
    if state.get('id') != run_id or state.get('status') != 'blocked' or state.get('resume_of'):
        raise RuntimeError('Only an original blocked run can be finalized')
    s.translation_enabled(state)
    if state.get('library_commit') or state.get('tools_commit') or state.get('index_backup') or (state.get('finalize_phase') not in SAFE_PHASES):
        raise RuntimeError('Original run may have published/committed; manual reconciliation required')
    papers = state.get('papers', [])
    if not papers or len({p['key'] for p in papers}) != len(papers):
        raise RuntimeError('Missing/duplicate original paper receipts')
    if len({p['citekey'] for p in papers}) != len(papers):
        raise RuntimeError('Duplicate original citekeys')
    if set(state.get('requested', [])) != {p['key'] for p in papers}:
        raise RuntimeError('Original requested batch is not fully successful')
    legacy = 'baseline' not in state
    if legacy and (run_id != LEGACY_RUN or {p['key']: (p['citekey'], p.get('primary_key')) for p in papers} != LEGACY_PAPERS):
        raise RuntimeError('Missing ownership baseline; legacy recovery is not supported in this distribution')
    for p in papers:
        if not re.fullmatch('[^<>:"/\\\\|?*\\x00-\\x1f]+', p['citekey']):
            raise RuntimeError('Invalid citekey path component')
        safe_path(s.LIBRARY, 'papers/' + p['citekey'])
        if not re.fullmatch('[A-Z0-9]{8}', p['key']) or not re.fullmatch('[A-Z0-9]{8}', p.get('primary_key', '')) or p.get('status') != 'applied' or (p.get('exit_code') != 0) or (type(p.get('exit_code')) is not int) or p.get('blocked') or p.get('redo_required') or (p.get('qa', {}).get('ok') is not True) or p['qa'].get('errors') or (not SHA.fullmatch(p.get('source_sha256', ''))):
            raise RuntimeError('Original paper is not a successful QA/exit-zero receipt')
        hashes = p['qa'].get('metrics', {}).get('input_sha256', {})
        required = {f'{p['citekey']}_Note.md'}
        kind = p['qa'].get('metrics', {}).get('fulltext_kind')
        if kind not in ('EN', 'MD'):
            raise RuntimeError('Missing original fulltext kind')
        required.add(f'{p['citekey']}_{kind}.md')
        zh_name = f'{p['citekey']}_ZH.md'
        if s.paper_translation_required(p):
            required.add(zh_name)
        if not required <= set(hashes) <= required | {zh_name} or not all((isinstance(h, str) and SHA.fullmatch(h) for h in hashes.values())):
            raise RuntimeError('Invalid original QA hashes')
    s.assert_hashes({str(path): digest}, 'Original receipt')
    return (state, {str(path): digest}, legacy)

def assert_no_previous_attempt(run_id, current_id=None):
    for path in s.RUNS.glob('*/state.json'):
        previous = read_json(path)
        if previous.get('resume_of') != run_id or previous.get('id') == current_id:
            continue
        if previous.get('status') != 'blocked' or previous.get('finalize_phase') not in SAFE_PHASES or previous.get('library_commit') or previous.get('index_backup'):
            raise RuntimeError('Previous finalize attempt completed or has uncertain/partial publication; refusing replay')

def reviewed_hashes(path, original, original_hashes):
    expected = dict(original_hashes)
    if path is None:
        return (expected, {}, None)
    path = Path(path).resolve(strict=True)
    guard = {str(path): s.sha256(path)}
    receipt = read_json(path)
    if set(receipt) != {'schema', 'run_id', 'files'} or type(receipt['schema']) is not int or receipt['schema'] != 1 or (receipt['run_id'] != original['id']) or (not isinstance(receipt['files'], list)) or (not receipt['files']):
        raise ValueError('Invalid reviewed-changes schema/run_id/files')
    allowed = {f'papers/{p['citekey']}/{p['citekey']}_{suffix}.md' for p in original['papers'] for suffix in ('EN', 'ZH')}
    seen = set()
    for entry in receipt['files']:
        if not isinstance(entry, dict) or set(entry) != {'path', 'before_sha256', 'after_sha256'}:
            raise ValueError('Invalid reviewed-changes file fields')
        target = safe_path(s.LIBRARY, entry['path'])
        relative = entry['path']
        if relative not in allowed or relative in seen or str(target) not in original_hashes:
            raise ValueError('Only unique original batch EN/ZH paths can be reviewed')
        seen.add(relative)
        before, after = (entry['before_sha256'], entry['after_sha256'])
        if not isinstance(before, str) or not isinstance(after, str) or (not SHA.fullmatch(before)) or (not SHA.fullmatch(after)) or (before == after) or (before != original_hashes[str(target)]) or (not target.is_file()) or (s.sha256(target) != after):
            raise RuntimeError('Reviewed change before/after SHA256 mismatch')
        expected[str(target)] = after
    s.assert_hashes(guard, 'Reviewed manifest')
    return (expected, guard, receipt)

def verify_identity(snapshot, papers):
    items = snapshot['items']
    by_key = {p['key']: p for p in items}
    if len(by_key) != len(items):
        raise RuntimeError('Duplicate live Zotero keys')
    for p in papers:
        parent = by_key.get(p['key'], {}).get('data', {})
        primary = by_key.get(p['primary_key'], {}).get('data', {})
        candidates = [x['key'] for x in items if not x['data'].get('deleted') and x['data'].get('parentItem') == p['key'] and (x['data'].get('itemType') == 'attachment') and (x['data'].get('contentType') == 'application/pdf') and (x['data'].get('filename') == p['citekey'] + '.pdf')]
        if parent.get('deleted') or parent.get('citationKey') != p['citekey'] or parent.get('itemType') in (None, 'attachment', 'annotation', 'note') or primary.get('deleted') or (primary.get('itemType') != 'attachment') or (primary.get('parentItem') != p['key']) or (primary.get('contentType') != 'application/pdf') or (primary.get('filename') != p['citekey'] + '.pdf') or (candidates != [p['primary_key']]):
            raise RuntimeError('Live Zotero citekey/primary PDF identity changed or missing')
    return by_key

def prepare(client, run_id, reviewed_changes=None, current_id=None):
    s.assert_idle()
    assert_no_previous_attempt(run_id, current_id)
    original, guards, legacy = source_record(run_id)
    s.assert_unstaged()
    dirty, tools_dirty = (s.dirty_paths(s.LIBRARY), s.dirty_paths(s.state_repo()))
    if any((p.startswith('indexes/') for p in dirty)):
        raise RuntimeError('indexes has user dirty files; refusing publication')
    before_index = s.index_fingerprint()
    snapshot_path = safe_path(s.RUNS, run_id + '/snapshot.json')
    guards[str(snapshot_path)] = s.sha256(snapshot_path)
    source_map = verify_identity(read_json(snapshot_path), original['papers'])
    original_hashes, owned = ({}, [])
    for p in original['papers']:
        folder = safe_path(s.LIBRARY, 'papers/' + p['citekey'])
        for suffix in ('EN', 'MD', 'ZH', 'Note'):
            doc = safe_path(s.LIBRARY, f'papers/{p['citekey']}/{p['citekey']}_{suffix}.md')
            owned.append(doc)
            original_hashes[str(doc)] = p['qa']['metrics']['input_sha256'].get(doc.name)
        if legacy:
            summaries = [json.loads(line.split('SUMMARY ', 1)[1].split(' pending_', 1)[0]) for line in p.get('qc_log', []) if line.startswith('SUMMARY ')]
            if len(summaries) != 1 or any((summaries[0].get(k) != 1 for k in ('md', 'qc', 'zh', 'note'))):
                raise RuntimeError('Legacy receipt does not prove new EN/QC/ZH/Note creation')
            note = folder / f'{p['citekey']}_Note.md'
            if not s.pristine_note(note, source_map[p['key']]):
                raise RuntimeError('Legacy Note is not pristine; ownership cannot be proved')
        family = client.parent_children(p['key'])
        verify_identity({'items': [family['parent'], *family['children']]}, [p])
        current_pdf = client.file_path(p['primary_key'])
        if Path(current_pdf).resolve() != Path(p['primary_pdf']).resolve():
            raise RuntimeError('Live primary PDF path changed')
        s.assert_hashes({str(Path(p['primary_pdf'])): p['source_sha256']}, 'Primary PDF')
    expected, receipt_guard, receipt = reviewed_hashes(reviewed_changes, original, original_hashes)
    guards.update(receipt_guard)
    s.assert_hashes(expected, 'Original QA/reviewed paper')
    existing = {p.relative_to(s.LIBRARY).as_posix() for p in owned if original_hashes[str(p)] is not None}
    untracked = set(filter(None, s.git(s.LIBRARY, 'ls-files', '--others', '--exclude-standard', '-z', '--', *sorted(existing)).split('\x00')))
    if legacy:
        if not existing <= untracked:
            raise RuntimeError('Legacy paper docs must all be untracked, including Note')
        before, baseline_dirty = ({}, dirty - existing)
    else:
        baseline = original['baseline']
        if baseline.get('schema') != 1 or set(baseline.get('owned', [])) != {str(p) for p in owned}:
            raise RuntimeError('Invalid ownership baseline')
        before = baseline['before']
        if not isinstance(before, dict) or not set(before) <= {str(p) for p in owned}:
            raise RuntimeError('Invalid baseline file paths')
        baseline_dirty = set(baseline['library_dirty'])
        if not set(before) <= set(original_hashes) or any((not SHA.fullmatch(h) for h in before.values())):
            raise RuntimeError('Invalid baseline hashes')
        newly_created = {p.relative_to(s.LIBRARY).as_posix() for p in owned if str(p) not in before and original_hashes[str(p)] is not None}
        if not newly_created <= untracked:
            raise RuntimeError('New batch files became tracked since original QA; review required')
        if before_index != baseline['before_index']:
            raise RuntimeError('Indexes changed since original baseline')
        historical_frozen = dict(original.get('qa_frozen', {}))
        if not historical_frozen or any((historical_frozen.get(k) != v for k, v in original_hashes.items())):
            raise RuntimeError('Missing/inconsistent original frozen receipt')
        historical_frozen.update(expected)
        s.assert_hashes(historical_frozen, 'Original frozen input')
    papers, frozen = (copy.deepcopy(original['papers']), {})
    for p in papers:
        p['original_qa'] = copy.deepcopy(p['qa'])
        frozen.update(s.validate_completed_paper(p))
        if p['qa']['ok'] is not True:
            raise RuntimeError('Resume deterministic QA failed')
        note = str(s.LIBRARY / 'papers' / p['citekey'] / f'{p['citekey']}_Note.md')
        if note in before and before[note] != frozen[note]:
            raise RuntimeError('Existing Note changed; refusing recovery')
    if not legacy and set(frozen) != set(original['qa_frozen']):
        raise RuntimeError('Files added/removed since original QA')
    s.assert_hashes(expected, 'Original QA/reviewed paper')
    s.assert_hashes(guards, 'Recovery receipts')
    s.assert_indexes(before_index)
    s.assert_idle()
    return dict(original=original, papers=papers, frozen=frozen, before=before, owned=owned, source_map=source_map, dirty=baseline_dirty, tools_dirty=tools_dirty, before_index=before_index, guards=guards, receipt=receipt)

def assert_workflow_available():
    import msvcrt
    path = s.RUNS / 'workflow.lock'
    if not path.exists():
        return
    with path.open('rb') as stream:
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError('Another workflow holds the lock; recovery preview stopped') from error
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)

def resume_finalize(client, run_id, *, apply=False, reviewed_changes=None, attempt_id=None):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('Invalid original RUN_ID')
    original_path = safe_path(s.RUNS, run_id + '/state.json')
    candidate = read_json(original_path)
    if candidate.get('control_schema') == 1 and candidate.get('published_indexes'):
        if reviewed_changes:
            raise RuntimeError('索引发布后有人工修改需另行审查；不自动替换已发布哈希')
        from library_control import resume_published
        return resume_published(client, run_id, apply=apply, attempt=attempt_id)
    if not apply:
        assert_workflow_available()
        prepared = prepare(client, run_id, reviewed_changes)
        verify_identity(s.live_snapshot(client.stable_snapshot()), prepared['papers'])
        for p in prepared['papers']:
            if any((prepared['frozen'].get(k) != v for k, v in s.paper_fingerprint(p).items())):
                raise RuntimeError('Paper changed during recovery preview')
        s.assert_hashes(prepared['frozen'], 'Preview QA inputs')
        s.assert_hashes(prepared['guards'], 'Recovery receipts')
        s.assert_indexes(prepared['before_index'])
        s.assert_unstaged()
        s.assert_idle()
        assert_workflow_available()
        print(f'仅预览恢复收尾 {run_id}：{len(prepared['papers'])} 篇已通过复验；将只重建索引、选择性提交和通知。未写入状态、报告或台账。')
        return 0
    attempt = attempt_id or dt.datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:6]
    if not RUN_ID.fullmatch(attempt):
        raise ValueError('Invalid recovery attempt id')
    if (s.RUNS / attempt / 'state.json').exists():
        raise RuntimeError('恢复 attempt 已执行，禁止覆盖历史')
    with s.controller_lock(attempt):
        run = safe_path(s.RUNS, attempt)
        run.mkdir(parents=True, exist_ok=True)
        report = s.REPORTS / f'library_sync_{attempt}.md'
        state = {'id': attempt, 'resume_of': run_id, 'started': dt.datetime.now().isoformat(timespec='microseconds'), 'status': 'running', 'finalize_phase': 'preflight', 'papers': [], 'requested': [], 'warnings': [], 'deferred': [], 'chunk_parallel': 1, 'report': str(report), 'controller': s.progress.process_identity(os.getpid()), 'monitor_done': False}
        tools_dirty, ledger = (set(), None)

        def checkpoint():
            s.progress_checkpoint(state, run)
        try:
            checkpoint()
            prepared = prepare(client, run_id, reviewed_changes, attempt)
            tools_dirty = prepared['tools_dirty']
            if (s.RUNS / 'discovery.json').exists():
                from library_discovery import load
                ledger = load(s.RUNS)
            state.update(papers=prepared['papers'], requested=[p['key'] for p in prepared['papers']], reviewed_changes=prepared['receipt'], original_receipts=prepared['guards'], qa_frozen=prepared['frozen'])
            checkpoint()
            s.finalize(client, state, run, **{k: prepared[k] for k in ('frozen', 'before_index', 'before', 'owned', 'source_map', 'dirty')}, commit=True, env=os.environ.copy(), checkpoint=checkpoint, verify_snapshot=lambda snap: verify_identity(snap, prepared['papers']), extra_guard=lambda: s.assert_hashes(prepared['guards'], 'Recovery receipts'))
        except Exception as error:
            state.update(status='blocked', error=f'{type(error).__name__}: {error}')
        return s.finish(state, run, report, commit=True, tools_dirty=tools_dirty, discovery_ledger=ledger)
