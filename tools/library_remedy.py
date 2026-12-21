# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from __future__ import annotations
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import library_sync as s
from library_names import renamed_paper
from library_qa import issue_evidence, request_issues
from library_resume import safe_path
from library_issues import CATEGORIES, classify_log, classify_qa, classify_reasons, load as load_issues, record_disposition, save as save_issues, undo_disposition
KEY_RX = re.compile('[A-Z0-9]{8}\\Z')
LOG_LINES = 60
LOG_CHARS = 8000
PUBLISH_SCOPE = {'repair_zh': ('ZH',), 'retranslate_zh': ('ZH',), 'publish_review': ('ZH',), 'remove_empty_headings': ('EN', 'ZH'), 'recover_paper': ('EN', 'MD', 'ZH'), 'retry_qc': ('EN', 'MD'), 'reparse_source': ('*',), 'migrate_metadata': ('ZH',)}
WORKER_ACTIONS = {'repair_zh': ('zh',), 'retranslate_zh': ('zh',), 'recover_paper': ('qc', 'zh'), 'retry_qc': ('qc',), 'reparse_source': ('folders', 'md', 'qc')}
ACTION_RX = re.compile('[a-z_]{1,32}\\Z')

def _read(path):
    from library_resume import read_json
    return read_json(path)

def _clean(text, limit=300):
    from library_progress import _clean as progress_clean
    return progress_clean(text, limit)

def _paper_folder(citekey):
    if not isinstance(citekey, str) or not re.fullmatch('[^<>:"/\\\\|?*\\x00-\\x1f]+', citekey) or citekey in ('.', '..') or citekey.endswith(('.', ' ')):
        return None
    return safe_path(s.LIBRARY, 'papers/' + citekey)

def _find_paper(runs, run_id, key):
    from library_progress import _run_id, _read_json
    _run_id(run_id)
    if not KEY_RX.fullmatch(key):
        raise ValueError('invalid item key')
    seen = set()
    current = run_id
    failed_attempt = None
    while current and current not in seen:
        seen.add(current)
        state = _read_json(Path(runs) / current / 'state.json')
        if state is not None:
            evidence = list(state.get('papers', []))
            evidence.extend((row for row in state.get('deferred', []) if row.get('intake_run_id') == current))
            for row in state.get('needs_action', []):
                if row.get('key') != key:
                    continue
                if isinstance(row.get('paper'), dict):
                    evidence.append(row['paper'])
                elif failed_attempt is None and any((str(r).startswith(('恢复产物验收未通过', '恢复 worker 退出码')) for r in row.get('reasons', []))):
                    failed_attempt = (state, row, current)
            for paper in evidence:
                if isinstance(paper, dict) and paper.get('key') == key:
                    if failed_attempt:
                        state, row, current = failed_attempt
                        reasons = row['reasons']
                        codes = []
                        for reason in reasons:
                            match = re.match('恢复产物验收未通过：([a-z_,0-9]+)', reason)
                            if match:
                                codes.extend(match[1].split(','))
                        paper = {**paper, 'exit_code': None, 'progress_phase': 'failed', 'qc_log': [], 'log': str(Path(runs) / current / (key + '.log')), 'qa': {'ok': False, 'errors': [{'code': c, 'message': '来自恢复任务的验收记录'} for c in codes]}}
                    return (state, _effective_paper(runs, current, paper), current)
            current = state.get('worker_resume_of') or state.get('recovered_from') or state.get('resume_of')
        else:
            current = None
    state = _read_json(Path(runs) / run_id / 'state.json') or {}
    for paper in state.get('planned_papers', []):
        if isinstance(paper, dict) and paper.get('key') == key:
            return (state, renamed_paper(runs, dict(paper)), run_id)
    raise RuntimeError('该任务不包含此文献；请核对任务与条目')

def _effective_paper(runs, run_id, paper, library=None):
    path = Path(runs) / run_id / f'remedy_baseline_{paper['key']}.json'
    saved = _read(path) if path.is_file() else {}
    paper = renamed_paper(runs, paper)
    baseline = renamed_paper(runs, saved.get('paper', {}))
    if baseline and all((baseline.get(k) == paper.get(k) for k in ('key', 'citekey', 'primary_pdf', 'source_sha256'))):
        folder = Path(library) / 'papers' / paper['citekey'] if library else _paper_folder(paper.get('citekey', ''))
        primary = Path(baseline['primary_pdf'])
        if not primary.is_file() or s.sha256(primary) != baseline['source_sha256'] or any((not (folder / name).is_file() or s.sha256(folder / name) != digest for name, digest in _known_hashes(baseline).items())):
            return {**paper, **baseline, 'exit_code': None, 'progress_phase': 'failed', 'qa': {'ok': False, 'errors': [{'code': 'modified_after_remedy', 'message': '产物在最近一次验收后发生变化，请复查'}], 'metrics': baseline['qa'].get('metrics', {})}}
        return {**paper, **baseline, 'qc_log': [], 'blocked': []}
    return paper

def matching_index_run(row, run_id, paper, hashes):
    from library_progress import RUN_ID
    if not row or row.get('status') != 'complete':
        return None
    evidence = row.get('evidence') or {}
    if evidence.get('source_run', row.get('run_id')) != run_id or evidence.get('citekey', row.get('citekey')) != paper.get('citekey'):
        return None
    index_run = evidence.get('index_run')
    if evidence.get('sync_status') == 'indexed' and isinstance(index_run, str) and RUN_ID.fullmatch(index_run) and paper.get('source_sha256') and (evidence.get('source_sha256') == paper['source_sha256']) and hashes and (evidence.get('content_sha256') == hashes):
        return index_run
    return None

def registered_paper(runs, run_id, paper, ledger_row, library, verified_hashes=None):
    evidence = (ledger_row or {}).get('evidence') or {}
    paper = renamed_paper(runs, paper)
    index_run = matching_index_run(ledger_row, run_id, paper, evidence.get('content_sha256'))
    if not index_run:
        if not paper.get('index') or not paper.get('primary_pdf') or (not paper.get('source_sha256')) or (not (paper.get('qa') or {}).get('ok')) or ((ledger_row or {}).get('status') == 'manual'):
            return (None, None)
        state_file = Path(runs) / run_id / 'state.json'
        state = _read(state_file) if state_file.is_file() else {}
        saved = next((p for p in state.get('papers', []) if p.get('key') == paper['key']), {})
        saved = renamed_paper(runs, saved)
        if state.get('id') != run_id or not state.get('published_indexes') or state.get('finalize_phase') not in ('indexes_published', 'library_commit_started', 'finalized') or (not saved.get('index')) or (not (saved.get('qa') or {}).get('ok')) or (saved.get('exit_code') != 0) or (not saved.get('primary_key')) or any((saved.get(k) != paper.get(k) for k in ('citekey', 'primary_key', 'source_sha256', 'primary_pdf'))):
            return (None, None)
        receipt = saved.get('index_receipt')
        if receipt and (receipt.get('run') != run_id or any((receipt.get(k) != saved.get(k) for k in ('key', 'primary_key', 'source_sha256')))):
            return (None, None)
        if not receipt and state.get('finalize_phase') != 'finalized':
            return (None, None)
        folder = safe_path(Path(library) / 'papers', paper['citekey'])
        primary = Path(paper['primary_pdf'])
        if verified_hashes is None:
            files = [folder / (paper['citekey'] + '_' + ext + '.md') for ext in ('EN', 'MD', 'ZH', 'Note')]
            verified_hashes = {f.name: s.sha256(f) for f in files if f.is_file()}
        if not verified_hashes or verified_hashes != _known_hashes(saved) or (not primary.is_file()) or (s.sha256(primary) != paper['source_sha256']):
            return (None, None)
        return ({**paper, 'exit_code': 0, 'qa': saved['qa']}, run_id)
    path = Path(runs) / index_run / 'closeout_state.json'
    if not path.is_file():
        return (None, None)
    receipt = _read(path)
    if receipt.get('id') != index_run or receipt.get('source_run') != run_id or receipt.get('status') != 'completed' or (receipt.get('finalize_phase') != 'finalized') or receipt.get('manual_maintained'):
        return (None, None)
    saved = next((p for p in receipt.get('papers', []) if p.get('key') == paper['key']), {})
    saved = renamed_paper(runs, saved)
    identity = ('citekey', 'source_sha256', 'primary_pdf', 'primary_key')
    if any((saved.get(k) != paper.get(k) for k in identity)) or not (saved.get('qa') or {}).get('ok') or _known_hashes(saved) != evidence['content_sha256']:
        return (None, None)
    folder = safe_path(Path(library) / 'papers', paper['citekey'])
    primary = Path(paper['primary_pdf'])
    if not primary.is_file() or s.sha256(primary) != paper['source_sha256']:
        return (None, None)
    if verified_hashes is None:
        inputs = [folder / (paper['citekey'] + suffix) for suffix in ('_EN.md', '_MD.md', '_ZH.md', '_Note.md')]
        verified_hashes = {p.name: s.sha256(p) for p in inputs if p.is_file()}
    if verified_hashes != evidence['content_sha256']:
        return (None, None)
    return ({**paper, 'qa': saved['qa'], 'exit_code': 0, 'progress_phase': 'validated', 'qc_log': [], 'blocked': []}, index_run)

def _log_tail(paper):
    path = paper.get('log')
    if not isinstance(path, str):
        return ''
    resolved = Path(path)
    if resolved.resolve().is_relative_to(s.RUNS.resolve()) and resolved.is_file():
        try:
            lines = resolved.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return ''
        return _clean('\n'.join(lines[-LOG_LINES:]), LOG_CHARS)
    return ''

def _artifacts(paper):
    citekey = paper.get('citekey')
    if not isinstance(citekey, str) or not citekey or any((c in citekey for c in '\\"/:*?<>|')) or ('..' in citekey):
        return {'files': [], 'qc_marked': False}
    try:
        folder = _paper_folder(citekey)
        files = [suffix for suffix in ('EN', 'MD', 'ZH', 'Note') if folder and safe_path(folder, f'{citekey}_{suffix}.md').is_file()]
        qc = False
        for suffix in ('EN', 'MD'):
            if suffix not in files:
                continue
            path = safe_path(folder, f'{citekey}_{suffix}.md')
            if path.is_file():
                try:
                    qc = not s._fulltext_lacks_qc(path)
                except Exception:
                    qc = False
                if qc:
                    break
        return {'files': files, 'qc_marked': qc}
    except (OSError, ValueError):
        return {'files': [], 'qc_marked': False}

def _needs_action_reasons(state, key):
    for row in state.get('needs_action', []) or []:
        if isinstance(row, dict) and row.get('key') == key:
            return [str(x) for x in row.get('reasons', [])]
    return []

def _fulltext_present(files):
    return 'EN' in files or 'MD' in files

def _translation_required(paper):
    try:
        return bool(paper.get('require_translation', True)) and bool(paper.get('translate', True))
    except Exception:
        return True

def _worker_remedies(paper, categories, artifacts):
    names = {row['category'] for row in categories}
    files = artifacts.get('files', [])
    has_full = _fulltext_present(files)
    missing_zh = 'EN' in files and 'ZH' not in files and _translation_required(paper)
    remedies = []
    remedies.append({'id': 'recover_paper', 'kind': 'worker', 'roles': ('qc', 'zh'), 'label': '补齐本篇失败步骤（质检 → 缺失中文 → 完整验收；不重新解析 PDF）', 'available': bool(has_full and (not (paper.get('qa') or {}).get('ok')) and (not artifacts.get('qc_marked') or ('EN' in files and 'ZH' not in files))), 'reason': '已有成果完整或没有可恢复的原文'})
    remedies.append({'id': 'repair_zh', 'kind': 'worker', 'roles': ('qc', 'zh'), 'label': '定向修复译文（本地确定性修订优先，必要时仅重译问题单元；隔离候选、验收通过才写入）', 'available': bool(has_full and 'ZH' in files and ('translation' in names)), 'reason': '' if has_full and 'ZH' in files else '需要已有原文与译文'})
    remedies.append({'id': 'retranslate_zh', 'kind': 'worker', 'roles': ('zh',), 'label': '仅重新翻译中文（从核验过的当前 EN 生成全新 ZH 候选；先完整验收，再备份+原子替换；不重解析 PDF，不动 Note 与你的其它修改）', 'available': bool(has_full and 'EN' in files and artifacts.get('qc_marked') and _translation_required(paper)), 'reason': '' if has_full and 'EN' in files else '需要英文全文（MD 中文原文无需重译）'})
    remedies.append({'id': 'retry_qc', 'kind': 'worker', 'roles': ('qc',), 'label': '重跑英文质检（QC）步骤（隔离候选；验收通过才写回原文标记）', 'available': bool(has_full and (not missing_zh) and ('english_qc' in names or 'legacy_format' in names)), 'reason': '本篇还缺中文，请选择“补齐本篇失败步骤”' if missing_zh else '' if has_full else '缺少原文全文，先在 Zotero 补齐正本'})
    remedies.append({'id': 'reparse_source', 'kind': 'worker', 'roles': ('qc', 'zh'), 'explicit_only': True, 'label': '重新解析 PDF（保留笔记，先验收候选）', 'available': bool(paper.get('primary_key') and paper.get('primary_pdf')), 'reason': '' if paper.get('primary_key') else '缺少正本附件记录'})
    return remedies

def _local_remedies(paper, categories, artifacts):
    names = {row['category'] for row in categories}
    files = artifacts.get('files', [])
    has_full = _fulltext_present(files)
    translation_satisfied = 'MD' in files or 'ZH' in files or (not _translation_required(paper))
    complete = bool(has_full and 'Note' in files and translation_satisfied)
    return [{'id': 'manual_maintain', 'kind': 'local', 'label': '保留当前版本，转为人工维护（保留正文、批注和截图；停止自动修复，可撤销）', 'available': complete, 'reason': '需要原文、Note 和按需中译；来源身份仍须核实'}, {'id': 'finalize_paper', 'kind': 'local', 'label': '只完成本篇登记与索引（不重做内容，不提交你的笔记修改）', 'available': complete, 'reason': '需要完整产物；未验收内容需先处理或明确转为人工维护'}, {'id': 'adopt_existing', 'kind': 'local', 'label': '采纳现有产物（仅核验身份与完整质检后记账；不调用模型）', 'available': bool(('valid_existing' in names or not names) and complete), 'reason': '' if complete else '产物不齐（原文/笔记/按需译文），不能按完成采纳'}, {'id': 'migrate_metadata', 'kind': 'local', 'label': '旧版元数据/格式迁移（确定性修复派生文件元数据；预览差异后写入）', 'available': bool('legacy_format' in names), 'reason': '' if 'legacy_format' in names else '未检测到可确定性迁移的元数据/格式问题'}]

def _instruction_remedies(categories, blocked_reasons):
    names = {row['category'] for row in categories}
    remedies = []
    if 'missing_pdf' in names:
        remedies.append({'id': 'fix_missing_pdf', 'kind': 'instruction', 'label': '缺少正本 PDF：请先在 Zotero 中为该条目补齐/修复 PDF 附件（正本须为无批注全文），保存待 Zotero 完成导入后，点击“复查此条目”。此问题不会用模型重试解决。', 'available': True, 'reason': ''})
    if 'identity' in names:
        remedies.append({'id': 'resolve_identity', 'kind': 'instruction', 'label': '身份/来源冲突：请在 Zotero 选中该条目及其唯一正本 PDF，用面板“重新检测/更换全文 PDF”流程显式选择并预演（按附件身份核验，不按标题猜测），确认后再执行。', 'available': True, 'reason': ''})
    if 'api' in names:
        remedies.append({'id': 'api_settings', 'kind': 'instruction', 'label': 'API/鉴权/超时/限流：请先到“设置”页核对并保存可用的模型配置与密钥，再对失败步骤选择“重跑英文质检”“定向修复译文”或“仅重新翻译中文”。', 'available': True, 'reason': ''})
    if any(('用户' in str(x) for x in blocked_reasons)) or 'user_modified' in names:
        remedies.append({'id': 'user_modified', 'kind': 'instruction', 'label': '产物包含用户修改：默认保留你的版本。可先对比差异；如需生成候选，请使用“定向修复译文”或“仅重新翻译中文”（隔离候选 + 先备份当前字节，验收通过才替换）。', 'available': True, 'reason': ''})
    if 'legacy_format' in names:
        remedies.append({'id': 'provenance_manual', 'kind': 'instruction', 'label': '旧全文来源不明时须人工核实：元数据迁移只对齐派生文件的可验证字段，不凭当前 PDF 文件名推断旧全文的来源正确性。', 'available': True, 'reason': ''})
    return remedies

def _ledger_remedies(ledger_row):
    dispositions = ledger_row.get('dispositions', []) if isinstance(ledger_row, dict) else []
    return [{'id': 'recheck', 'kind': 'ledger', 'label': '复查此条目（只读重新检测准备与产物；不调用模型，不写 Zotero）', 'available': True, 'reason': ''}, {'id': 'defer', 'kind': 'ledger', 'label': '暂缓本篇（记录原因，之后可撤销）', 'available': True, 'reason': ''}, {'id': 'exclude', 'kind': 'ledger', 'label': '排除本篇（自动发现不再选中；保留到你自己撤销）', 'available': True, 'reason': ''}, {'id': 'undo', 'kind': 'ledger', 'label': '撤销上一次处置', 'available': bool(dispositions), 'reason': '' if dispositions else '尚无可撤销的处置记录'}]

def diagnose(runs, run_id, key):
    state, paper, found_run = _find_paper(runs, run_id, key)
    ledger_row = _ledger_row(runs, key)
    registered, index_run = registered_paper(runs, found_run, paper, ledger_row, s.LIBRARY)
    if registered:
        paper = registered
    artifacts = _artifacts(paper)
    qa = paper.get('qa') if isinstance(paper.get('qa'), dict) else None
    latest_path = Path(runs) / found_run / f'remedy_latest_{key}.json'
    latest = _read(latest_path) if latest_path.is_file() else {}
    result = latest.get('result') or {}
    checked = not registered and latest.get('action') in ('recheck', 'remove_empty_headings') and ('current_qa' in result)
    if checked:
        qa = result['current_qa']
    categories = classify_qa(qa) + ([] if checked else classify_log(paper.get('qc_log', [])))
    blocked = list(result.get('blocked', [])) if checked else ([] if qa and qa.get('ok') else _needs_action_reasons(state, key)) + [str(x) for x in paper.get('blocked') or []]
    if blocked:
        categories = categories + classify_reasons(blocked, s.LIBRARY, paper.get('citekey', ''))
    if not categories and (paper.get('progress_phase') == 'paused' or paper.get('exit_code') == 75):
        categories = categories + [{'category': 'pending_paused', 'label': CATEGORIES['pending_paused'], 'evidence': [{'code': 'paused', 'message': '本篇在步骤边界暂停；继续任务即补缺失步骤'}]}]
    merged = []
    for row in categories:
        if row['category'] not in [m['category'] for m in merged]:
            merged.append(row)
        else:
            next((m for m in merged if m['category'] == row['category']))['evidence'].extend(row['evidence'])
    folder = _paper_folder(paper.get('citekey', ''))
    manual = bool(ledger_row and ledger_row.get('status') == 'manual')
    accepted = bool(qa and qa.get('ok') is True and (result.get('ok') if checked else paper.get('exit_code') == 0))
    changed = bool(accepted and folder and any((_user_edit_conflict({**paper, 'qa': qa}, folder, suffix) for suffix in ('EN', 'MD', 'ZH') if (folder / f'{paper['citekey']}_{suffix}.md').is_file())))
    expected_files = set(_known_hashes({**paper, 'qa': qa}))
    present_files = {f'{paper['citekey']}_{suffix}.md' for suffix in artifacts['files']}
    if accepted and expected_files - present_files:
        changed = True
    content_status = '人工维护（保留当前版本，非自动验收）' if manual else '文件已修改，保留当前版本' if changed else '结构验收通过' if accepted else '需要处理'
    sync_status = (ledger_row or {}).get('evidence', {}).get('sync_status')
    if index_run == found_run:
        registration = '本批索引已完成' + ('（Git 已提交）' if state.get('library_commit') else '（Git 单独记录）')
    elif index_run or (sync_status == 'indexed' and manual):
        registration = '索引已完成（未提交 Git）'
    elif sync_status == 'indexed':
        registration = '此前已登记，当前版本待核对'
    elif paper.get('index') or (ledger_row or {}).get('status') == 'complete':
        registration = '有历史索引记录，当前版本待核对'
    elif manual or accepted:
        registration = '待登记/索引收尾'
    else:
        registration = '尚未通过内容验收'
    remedies = _worker_remedies(paper, merged, artifacts) + _local_remedies(paper, merged, artifacts) + _instruction_remedies(merged, blocked) + _ledger_remedies(ledger_row)
    evidence = [] if manual else issue_evidence(folder, paper.get('citekey'), qa)
    paired = evidence and len(evidence) == len((qa or {}).get('errors', [])) and all((e['code'] == 'paired_empty_heading' and len(e['snippets']) == 2 for e in evidence))
    if paired:
        for item in remedies:
            if item['id'] in ('repair_zh', 'retranslate_zh'):
                item.update(available=False, reason='这一处的中英文均为空标题，单独改译文无法补全原文。')
        remedies.append({'id': 'remove_empty_headings', 'kind': 'local', 'available': True, 'label': '预览并移除中英文对应的空标题', 'reason': ''})
    finalizer = next((r for r in remedies if r['id'] == 'finalize_paper'))
    finalizer['available'] = bool(finalizer['available'] and (manual or (accepted and (not changed))) and (not registration.startswith('索引已完成')))
    if manual:
        for item in remedies:
            if item['id'] not in ('undo', 'finalize_paper'):
                item.update(available=False, reason='人工维护保护中；先撤销后才能自动处理')
    files = artifacts.get('files', [])
    documents = [{'kind': kind, 'path': str(safe_path(folder, f'{paper['citekey']}_{kind}.md'))} for kind in files] if folder else []
    can_review = bool(not manual and folder and paper.get('primary_pdf') and ({'EN', 'ZH'} <= set(files)))
    available = {r['id'] for r in remedies if r.get('available')}
    names = {row['category'] for row in merged}
    from library_control import pdf_failure
    page_error = '' if manual or accepted or _fulltext_present(files) else pdf_failure(paper.get('qc_log') or [])
    candidate_failed = bool(latest.get('status') == 'failed' and latest.get('action') in WORKER_ACTIONS)
    if manual or (accepted and (not changed)):
        next_action = 'finalize_paper' if finalizer['available'] else ''
    elif names.intersection({'missing_pdf', 'identity'}) or any(('author' in x.lower() or '作者' in x for x in blocked)):
        next_action = 'zotero'
    elif 'reparse_source' in available and (not _fulltext_present(files)) and (not changed) and folder:
        next_action = 'reparse_source'
    elif 'recover_paper' in available and (not changed) and (not blocked) and (not names.intersection({'translation', 'legacy_format'})) and (result.get('paused') or any((isinstance(line, str) and 'qc failed' in line and ('empty_content' in line or 'finish_reason=length' in line) for line in paper.get('qc_log') or []))):
        next_action = 'recover_paper'
    elif 'api' in names and (not (can_review and 'translation' in names)):
        next_action = 'settings'
    elif changed:
        next_action = 'recheck'
    elif paired:
        next_action = 'remove_empty_headings'
    elif can_review and ('translation' in names or candidate_failed):
        next_action = 'review'
    elif 'recover_paper' in available and (not candidate_failed) and (not blocked) and ('api' not in names):
        next_action = 'recover_paper'
    else:
        next_action = 'recheck'
    worker_issues = [] if checked or accepted or manual else request_issues(paper.get('qc_log'), paper.get('citekey'))
    import library_qc
    qc = library_qc.progress(Path(runs) / found_run, key, details=True)
    attempt = result.get('run')
    if isinstance(attempt, str) and re.fullmatch('\\d{8}_\\d{6}_[a-f0-9]{6}', attempt):
        qc = library_qc.progress(Path(runs) / attempt, key, details=True) or qc
    if qc:
        changes = sorted(qc.pop('changes', []), key=lambda x: (not x.get('reason'), x.get('line', 0)))
        qc.pop('blocks', None)
        qc['changes'] = []
        qc['candidate_only'] = bool(qc.get('report') and Path(qc['report']).parent.name != found_run and (not result.get('ok')))
        for c in changes[:24]:
            a, b = (c['before'], c['after'])
            pos = max(0, next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b))) - 160)
            qc['changes'].append({**c, 'before': _clean(a[pos:], 520), 'after': _clean(b[pos:], 520)})
    try:
        hints = library_qc.reading_hints(folder, paper)
    except (OSError, ValueError, RuntimeError, ImportError, TypeError, KeyError):
        hints = []
    return {'pdf_problem': _clean(page_error, 420), 'qc_hints': hints, 'qc_detail': qc, 'request_evidence': issue_evidence(folder, paper.get('citekey'), {'errors': worker_issues}), 'run_id': found_run, 'key': key, 'citekey': _clean(paper.get('citekey', ''), 120), 'title': _clean(paper.get('title', ''), 300), 'phase': paper.get('progress_phase') or ('validated' if qa and qa.get('ok') else 'unknown'), 'accepted': accepted and (not manual) and (not changed), 'content_status': content_status, 'can_review': can_review, 'next_action': next_action, 'documents': documents, 'evidence': evidence, 'evidence_origin': '最近一次复查' if checked else '任务验收', 'issue_count': len((qa or {}).get('errors', [])), 'sync_status': registration, 'exit_code': paper.get('exit_code'), 'classification': [] if manual or (accepted and (not changed)) else [{**row, 'evidence': row['evidence'][:12]} for row in merged[:6]], 'qa': {'ok': qa.get('ok'), 'errors': [{'code': _clean(e.get('code'), 60), 'message': _clean(e.get('message'), 300), **({'file': _clean(e.get('file'), 120)} if e.get('file') else {}), **({'unit': e.get('unit')} if e.get('unit') is not None else {})} for e in qa.get('errors', [])[:24]]} if qa and (not manual) else None, 'historical_failure': {'run_id': found_run, 'report': _clean(state.get('report'), 500)}, 'artifacts': artifacts, 'log_tail': _log_tail({'log': latest['result']['log']}) if latest.get('result', {}).get('log') else _log_tail(paper), 'latest_attempt': latest or {'run_id': found_run, 'exit_code': paper.get('exit_code'), 'progress_phase': paper.get('progress_phase'), 'finished': state.get('finished')}, 'paths': {'report': _clean(state.get('report'), 500), 'log': _clean(paper.get('log'), 500), 'paper_folder': str(folder) if folder else '', 'paper_folder_relative': f'papers/{paper['citekey']}' if folder else '', 'zotero_uri': f'zotero://select/library/items/{key}'}, 'ledger': {'status': '内容通过，待索引收尾' if accepted and (not changed) and (not manual) and (ledger_row.get('status') != 'complete') else ledger_row.get('status'), 'historical_status': ledger_row.get('status'), 'reasons': [_clean(x, 200) for x in ledger_row.get('reasons', [])][:6], 'updated': ledger_row.get('updated'), 'dispositions': len(ledger_row.get('dispositions', []))} if isinstance(ledger_row, dict) else None, 'remedies': remedies}

def _ledger_row(runs, key):
    return (load_issues(runs).get('items', {}) or {}).get(key)

def _guard_idle():
    if s.active_controller():
        raise RuntimeError('已有同步任务运行；请等待或暂停当前任务后再执行处置动作')
    s.assert_idle()

def _identity_check(client, paper):
    from library_resume import verify_identity
    family = client.parent_children(paper['key'])
    family_items = [family['parent'], *family['children']]
    verify_identity({'items': family_items}, [paper])
    current = client.file_path(paper['primary_key'])
    if Path(current).resolve() != Path(paper['primary_pdf']).resolve():
        raise RuntimeError('Zotero 正本路径已变化；请先通过“更换全文 PDF”流程重新核验')
    s.assert_hashes({paper['primary_pdf']: paper['source_sha256']}, 'Remedy primary')
    return family_items

def _known_hashes(paper):
    known = {}
    qa = paper.get('qa') if isinstance(paper.get('qa'), dict) else {}
    metrics = qa.get('metrics', {}) if isinstance(qa.get('metrics', {}), dict) else {}
    for name, digest in (metrics.get('input_sha256') or {}).items():
        known[str(name)] = digest
    return known

def _folder_hashes(folder, citekey):
    if folder is None or not folder.is_dir():
        return {}
    return {p.relative_to(folder).as_posix(): s.sha256(p) for p in sorted(folder.rglob('*')) if p.is_file() and (not p.name.startswith('.sync_'))}

def _user_edit_conflict(paper, folder, suffix):
    if folder is None:
        return None
    path = folder / f'{paper['citekey']}_{suffix}.md'
    if not path.is_file():
        return None
    known = _known_hashes(paper)
    if path.name not in known:
        return f'{path.name} 没有可验证的历史内容指纹（可能包含你的修改，默认保留）；如确认替换，需要显式同意备份后替换'
    if path.name in known and known[path.name] != s.sha256(path):
        return f'{path.name} 的当前字节与任务记录不同（疑似你的修改，默认保留）；如确认用流水线候选替换，请勾选“覆盖我的修改”（原字节会先备份）'
    return None

def binding(client, runs, run_id, key, action):
    _, paper, found_run = _find_paper(runs, run_id, key)
    folder = _paper_folder(paper.get('citekey', ''))
    from model_api import load_config, validate_config
    saved = load_config() if action in WORKER_ACTIONS else None
    model = None
    if saved is not None:
        model = validate_config(saved)
    return {'key': key, 'run': found_run, 'action': action, 'citekey': paper.get('citekey', ''), 'primary': s.sha256(Path(paper['primary_pdf'])) if paper.get('primary_pdf') and Path(paper['primary_pdf']).is_file() else None, 'primary_path': paper.get('primary_pdf'), 'identity': paper.get('primary_key'), 'ledger': _ledger_row(runs, key), 'files': _folder_hashes(folder, paper['citekey']), 'model': model}

def _model_config_for(steps):
    from model_api import load_config, validate_config
    saved = load_config()
    if saved is None:
        raise RuntimeError('尚未保存模型配置；请先到设置页保存（处置动作不会退回默认模型）')
    roles = tuple((role for role, needed in (('qc', 'qc' in steps), ('zh', 'zh' in steps)) if needed)) or ('qc',)
    config = validate_config(saved, require_credentials=True, required_roles=roles)
    summary = '; '.join((f'{role}={config[role]['provider']}/{config[role]['model']}(effort={config[role]['reasoning_effort']})' for role in roles))
    return (config, summary)

def _worker_steps(action, paper, folder):
    if action == 'reparse_source':
        return WORKER_ACTIONS[action] + (('zh',) if _translation_required(paper) else ())
    if action != 'recover_paper':
        return WORKER_ACTIONS[action]
    steps = []
    full = next((folder / f'{paper['citekey']}_{suffix}.md' for suffix in ('EN', 'MD') if (folder / f'{paper['citekey']}_{suffix}.md').is_file()), None)
    if full is None:
        raise RuntimeError('缺少已有全文；本操作不会重新解析 PDF')
    if s._fulltext_lacks_qc(full):
        steps.append('qc')
    if full.name.endswith('_EN.md') and _translation_required(paper) and (not (folder / f'{paper['citekey']}_ZH.md').is_file()):
        steps.append('zh')
    if not steps:
        raise RuntimeError('没有待补齐步骤；请复查或采纳现有产物')
    return tuple(steps)

def _stage_folder(runs, paper, folder, action):
    from library_control import new_attempt
    attempt = new_attempt()
    staged_library = s.CACHE / 'remedy_staging' / attempt / 'Library'
    staged = staged_library / 'papers' / paper['citekey']
    staged.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, staged, ignore=shutil.ignore_patterns('.sync_*.lock'))
    if action == 'retranslate_zh':
        (staged / f'{paper['citekey']}_ZH.md').unlink(missing_ok=True)
    if action == 'reparse_source':
        for suffix in ('EN', 'MD', 'ZH'):
            (staged / f'{paper['citekey']}_{suffix}.md').unlink(missing_ok=True)
        shutil.rmtree(staged / 'assets', ignore_errors=True)
    return (attempt, staged_library, staged)

def _dispatch_staged(client, runs, paper, folder, action, family_items, pdf_mode='local'):
    steps = _worker_steps(action, paper, folder)
    attempt, staged_library, staged = _stage_folder(runs, paper, folder, action)
    run = Path(runs) / attempt
    run.mkdir(parents=True, exist_ok=False)
    snapshot = s.live_snapshot({'time': dt.datetime.now().isoformat(timespec='seconds'), 'items': family_items, 'collections': []})
    s.save_json(run / 'snapshot.json', snapshot)
    s.save_json(run / 'remedy_state.json', {'kind': 'remedy', 'key': paper['key'], 'citekey': paper['citekey'], 'action': action, 'steps': list(steps), 'staged': str(staged), 'created': dt.datetime.now().isoformat(timespec='seconds')})
    config, _ = _model_config_for(steps)
    s.save_json(run / 'model_config.json', config)
    logfile = run / (paper['key'] + '.log')
    env = os.environ.copy()
    env.update(PYTHONUTF8='1', QC_PARALLEL='1', ZH_PARALLEL='1', GLM_MAX_CONCURRENCY='2')
    args = ['--only', paper['citekey'], '--snapshot', str(run / 'snapshot.json'), '--steps', ','.join(steps), '--apply', '--api-config', str(run / 'model_config.json'), '--worker-id', 'remedy_' + paper['key']]
    if action == 'reparse_source':
        args += ['--fresh-source', '--retry-failed']
        if pdf_mode in ('hybrid', 'vision'):
            args += ['--pdf-mode', pdf_mode]
    elif action == 'recover_paper':
        args += ['--retry-failed']
    if action in ('recover_paper', 'retry_qc'):
        import library_qc
        env['LIBRARY_SYNC_PAUSE_FILE'] = str(run / 'pause_request.json')
        with library_qc.single(run, paper, action):
            code = s.run_sync(args, logfile, env, library_root=staged_library)
        if code == 0 and (run / 'pause_request.json').exists():
            code = 75
    else:
        code = s.run_sync(args, logfile, env, library_root=staged_library)
    return (code, logfile, run, staged)

def _qa_staged(staged, paper):
    from library_qa import validate_paper
    return validate_paper(staged, paper['citekey'], paper['primary_pdf'], require_qc=True, require_translation=_translation_required(paper))

def _publish(staged, folder, citekey, action, expected_originals=None):
    scope = PUBLISH_SCOPE[action]
    if scope == ('*',):
        allowed = {f'{citekey}_{suffix}.md' for suffix in ('EN', 'MD', 'ZH')}
        targets = [p for p in staged.rglob('*') if p.is_file() and (p.relative_to(staged).as_posix() in allowed or p.relative_to(staged).parts[0] == 'assets')]
    else:
        targets = [p for p in (staged / f'{citekey}_{suffix}.md' for suffix in scope) if p.is_file()]
    changes = []
    for staged_file in targets:
        live = folder / staged_file.relative_to(staged)
        if expected_originals is not None and (s.sha256(live) if live.is_file() else None) != expected_originals.get(str(live)):
            raise RuntimeError('正式文件已变化，请重新预览')
        if live.is_file() and s.sha256(live) == s.sha256(staged_file):
            continue
        changes.append((staged_file, live))
    if not changes:
        return {'published': [], 'backup': None, 'backup_pairs': []}
    backup_root = s.CACHE / 'remedy_backups' / citekey
    backup_root.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='publish_', dir=backup_root))
    pairs = []
    originals = {str(live): expected_originals.get(str(live)) if expected_originals is not None else s.sha256(live) if live.is_file() else None for _, live in changes}
    for _, live in changes:
        if live.is_file():
            saved = backup / live.relative_to(folder)
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(live, saved)
            pairs.append((str(saved), str(live)))
    result = {'published': [str(live) for _, live in changes], 'backup': str(backup), 'backup_pairs': pairs, 'touched': [], 'written': {str(live): s.sha256(candidate) for candidate, live in changes}, 'created': [str(live) for _, live in changes if not live.exists()]}
    s.save_json(backup / 'transaction.json', {**result, 'status': 'prepared'})
    try:
        for staged_file, live in changes:
            current = s.sha256(live) if live.is_file() else None
            if current != originals[str(live)]:
                raise RuntimeError('发布期间文件被外部修改；请重新预览')
            live.parent.mkdir(parents=True, exist_ok=True)
            tmp = live.with_name(f'.{live.name}.{os.getpid()}.tmp')
            try:
                shutil.copyfile(staged_file, tmp)
                result['touched'].append(str(live))
                s.save_json(backup / 'transaction.json', {**result, 'status': 'publishing'})
                if (s.sha256(live) if live.is_file() else None) != originals[str(live)] or s.sha256(tmp) != result['written'][str(live)]:
                    raise RuntimeError('替换前原稿或候选已变化，保留现场')
                os.replace(tmp, live)
            finally:
                tmp.unlink(missing_ok=True)
        s.save_json(backup / 'transaction.json', {**result, 'status': 'published'})
    except Exception as error:
        rolled = _rollback(result)
        raise RuntimeError('发布失败；' + ('已回滚为原字节' if rolled else '回滚未完成，请从备份恢复：' + str(backup))) from error
    return result

def _rollback(publish_result):
    ok = True

    def unchanged(live):
        expected = publish_result.get('written', {}).get(live)
        if expected and Path(live).is_file() and (s.sha256(Path(live)) == expected):
            return True
        publish_result.setdefault('conflicts', []).append(live)
        return False
    for saved, live in reversed(publish_result.get('backup_pairs', [])):
        if 'touched' in publish_result and live not in publish_result['touched']:
            continue
        try:
            temporary = Path(live).with_name('.' + Path(live).name + '.rollback.tmp')
            shutil.copyfile(saved, temporary)
            if not unchanged(live):
                if Path(live).is_file() and s.sha256(Path(live)) == s.sha256(Path(saved)):
                    continue
                ok = False
                continue
            os.replace(temporary, live)
        except OSError:
            ok = False
        finally:
            if 'temporary' in locals():
                temporary.unlink(missing_ok=True)
    for live in publish_result.get('created', []):
        if 'touched' in publish_result and live not in publish_result['touched']:
            continue
        try:
            if Path(live).exists() and (not unchanged(live)):
                ok = False
                continue
            Path(live).unlink(missing_ok=True)
        except OSError:
            ok = False
    if publish_result.get('backup'):
        try:
            s.save_json(Path(publish_result['backup']) / 'transaction.json', {**publish_result, 'status': 'rolled_back' if ok else 'recovery_required'})
        except OSError:
            ok = False
    return ok

def _record_ledger(runs, key, *, action, status, reasons=(), release_hold=False, evidence=None, run_report=None, run_id=None):
    ledger = load_issues(runs)
    if key not in ledger.get('items', {}) and run_id:
        from library_issues import record_result
        state = _read(Path(runs) / run_id / 'state.json') if run_id else {}
        if isinstance(state, dict):
            record_result(ledger, state)
    record_disposition(ledger, key, action=action, resulting_status=status, reasons=reasons, release_hold=release_hold, evidence=evidence)
    if run_report:
        ledger['items'][key]['run_report'] = str(run_report)
    save_issues(runs, ledger)
    return ledger['items'][key]

def _mark_discovery_complete(runs, key, citekey, run_id):
    path = Path(runs) / 'discovery.json'
    if not path.is_file():
        return
    from library_discovery import timestamp
    ledger = _read(path)
    entry = ledger.setdefault('entries', {}).setdefault(key, {})
    state = _read(Path(runs) / run_id / 'state.json') or {}
    if entry.get('run_started') and timestamp(entry['run_started']) > timestamp(state.get('started') or entry['run_started']):
        return
    entry.update(status='completed', citekey=citekey, run_id=run_id, run_started=state.get('started', entry.get('run_started', '')), reason='')
    s.save_json(path, ledger)

def _fingerprints(paper):
    from library_issues import _fingerprints as fingerprints
    return fingerprints(paper)

def _assert_live_unchanged(paper, folder, before):
    if s.sha256(Path(paper['primary_pdf'])) != before['primary']:
        raise RuntimeError('正本在处置期间发生变化；已停止，请重新预览')
    if _folder_hashes(folder, paper['citekey']) != before['files']:
        raise RuntimeError('真实产物在处置期间被外部修改；请重新预览后再处置')

def _worker_remedy(client, runs, run_id, key, action, params, *, confirm):
    state, paper, found_run = _find_paper(runs, run_id, key)
    if not paper.get('primary_key') or not paper.get('primary_pdf'):
        raise RuntimeError('该条目在本任务中没有正本附件记录；请先重新预演或使用复查/暂缓')
    folder = _paper_folder(paper['citekey'])
    if folder is None or not folder.is_dir():
        raise RuntimeError('citekey 无效或论文目录不存在')
    steps = _worker_steps(action, paper, folder)
    if (paper.get('qa') or {}).get('ok') is True and action == 'recover_paper':
        raise RuntimeError('本篇已验收；不重复执行模型步骤')
    guard_suffixes = ['EN', 'MD']
    if action in ('repair_zh', 'retranslate_zh', 'reparse_source'):
        guard_suffixes.append('ZH')
    conflicts = [message for message in (_user_edit_conflict(paper, folder, suffix) for suffix in guard_suffixes) if message]
    before = {'primary': s.sha256(Path(paper['primary_pdf'])), 'files': _folder_hashes(folder, paper['citekey'])}
    if not confirm:
        _, summary = _model_config_for(steps)
        return {'preview': True, 'action': action, 'steps': list(steps), 'key': key, 'citekey': paper['citekey'], 'will_run_in': '隔离候选目录（真实文献目录不会被 worker 直接改动）', 'will_backup': sorted(before['files']), 'model_settings': f'当前已保存的模型配置（显式选择，不用冻结旧配置）：{summary}', 'user_edit_conflicts': conflicts, 'notes': ['候选先在隔离目录完整验收，通过才逐文件发布到真实目录', '发布前重新核验源文件/正本/Note 未变化；失败不发布任何字节', '正本与附件身份将先核验，不一致则拒绝执行']}
    if conflicts and params.get('overwrite') != 'user_edited_confirmed':
        raise RuntimeError('；'.join(conflicts))
    _guard_idle()
    family_items = _identity_check(client, paper)
    late = [message for message in (_user_edit_conflict(paper, folder, suffix) for suffix in guard_suffixes) if message]
    if late and params.get('overwrite') != 'user_edited_confirmed':
        raise RuntimeError('；'.join(late))
    options = {}
    if action == 'reparse_source' and params.get('pdf_mode', 'local') != 'local':
        if params.get('pdf_mode') not in ('hybrid', 'vision'):
            raise ValueError('无效的识别模式')
        options['pdf_mode'] = params['pdf_mode']
    code, logfile, run, staged = _dispatch_staged(client, runs, paper, folder, action, family_items, **options)
    outcome = {'action': action, 'key': key, 'citekey': paper['citekey'], 'run': run.name, 'exit_code': code, 'log': str(logfile)}
    if code == 75 and action in ('recover_paper', 'retry_qc'):
        _assert_live_unchanged(paper, folder, before)
        outcome.update(ok=False, paused=True, published=[], message='单篇已暂停，保留分块缓存。正式文件未动。用同一配置选择继续，复核后仅发送未缓存的请求。')
        return outcome
    if code != 0:
        _assert_live_unchanged(paper, folder, before)
        import library_qc
        from library_control import pdf_failure
        detail = (pdf_failure(logfile.read_text(encoding='utf8', errors='replace').splitlines()) if action == 'reparse_source' and logfile.is_file() else '') or library_qc.failure(library_qc.progress(run, key))
        _record_ledger(runs, key, action=f'remedy:{action}:failed', status='needs_repair', reasons=[detail or f'处置 worker 退出码 {code}（仅作用于隔离候选；真实产物字节未变）'], run_report=state.get('report'), run_id=found_run)
        outcome.update(ok=False, published=[], message=detail or f'处置步骤退出码 {code}；候选未完成执行。真实产物字节已核验未变，请查看日志。')
        return outcome
    qa = _qa_staged(staged, paper)
    if qa.get('ok') is not True:
        codes = sorted({str(e.get('code')) for e in qa.get('errors', []) if e.get('code')})
        import library_qc
        from library_control import pdf_failure
        detail = (pdf_failure(logfile.read_text(encoding='utf8', errors='replace').splitlines()) if action == 'reparse_source' and logfile.is_file() else '') or library_qc.failure(library_qc.progress(run, key))
        _assert_live_unchanged(paper, folder, before)
        _record_ledger(runs, key, action=f'remedy:{action}:qa_failed', status='needs_repair', reasons=[detail or '候选完整验收未通过：' + ','.join(codes) + '；未发布任何字节'], run_report=state.get('report'), run_id=found_run)
        outcome.update(ok=False, published=[], candidate_evidence=issue_evidence(staged, paper['citekey'], qa, limit=8), message=detail or '隔离候选未通过完整验收（' + ','.join(codes) + '）；未发布任何字节，真实产物保持原样。请查看诊断与日志。')
        return outcome
    _assert_live_unchanged(paper, folder, before)
    return _publish_verified(runs, found_run, state, paper, folder, staged, action, outcome, {str(folder / name): value for name, value in before['files'].items()})

def _publish_verified(runs, found_run, state, paper, folder, staged, action, outcome, expected_originals=None):
    key = paper['key']
    published = _publish(staged, folder, paper['citekey'], action, expected_originals)
    working = dict(paper)
    working.pop('qa', None)
    try:
        s.validate_completed_paper(working)
        live_ok = working.get('qa', {}).get('ok') is True
    except Exception as error:
        live_ok = False
        outcome['post_error'] = f'{type(error).__name__}: {error}'
    if not live_ok:
        rolled = _rollback(published)
        codes = sorted({str(e.get('code')) for e in working.get('qa', {}).get('errors', []) if isinstance(e, dict) and e.get('code')})
        _record_ledger(runs, key, action=f'remedy:{action}:publish_rollback', status='needs_repair', reasons=['发布后复验未通过' + ('：' + ','.join(codes) if codes else '') + ('；已回滚为原字节' if rolled else '；回滚失败，请从备份恢复：' + str(published.get('backup')))], run_report=state.get('report'), run_id=found_run)
        outcome.update(ok=False, published=[], message='发布后复验未通过；' + ('已回滚为原字节。' if rolled else '回滚失败，原字节备份于 ' + str(published.get('backup'))))
        return outcome
    _record_ledger(runs, key, action=f'remedy:{action}', status='incomplete', reasons=[f'处置动作 {action} 候选通过完整验收并发布'], release_hold=True, evidence={**_fingerprints(working), 'sync_status': 'pending'}, run_report=state.get('report'), run_id=found_run)
    message = '候选已通过完整验收并发布，原文件备份于 ' + str(published['backup']) if published['published'] else '当前文件与候选一致，已通过完整验收'
    outcome.update(ok=True, published=published['published'], backup=published['backup'], message=message + '。接下来可完成单篇登记与索引。')
    if action == 'remove_empty_headings':
        outcome['current_qa'] = working['qa']
    return outcome

def _remove_empty_headings(client, runs, run_id, key, *, confirm):
    state, paper, found_run = _find_paper(runs, run_id, key)
    _identity_check(client, paper)
    ck = paper['citekey']
    folder = _paper_folder(ck)
    current = _qa_staged(folder, paper)
    evidence = issue_evidence(folder, ck, current)
    if not evidence or len(evidence) != len(current['errors']) or any((e['code'] != 'paired_empty_heading' or len(e['snippets']) != 2 for e in evidence)):
        raise RuntimeError('当前文件中的问题无法用确定的两行空标题修复，请复查本篇。')
    notes = ['请对照 PDF 确认此处应为空行。若原文有标题，请保留并手动补全。']
    changes, original_hashes = ({}, {})
    for suffix in ('EN', 'ZH'):
        path = folder / f'{ck}_{suffix}.md'
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != current['metrics']['input_sha256'].get(path.name):
            raise RuntimeError('验收后文件发生变化，请重新预览')
        original_hashes[str(path)] = digest
        lines = raw.splitlines(keepends=True)
        remove = set()
        for row in evidence:
            hits = [s for s in row['snippets'] if Path(s['path']) == path]
            if len(hits) != 1:
                raise RuntimeError('中英文之间无法唯一定位，请手动核对')
            number, marker = (hits[0]['line'], hits[0]['text'])
            if lines[number - 1].rstrip(b'\r\n \t') != marker.encode('ascii'):
                raise RuntimeError('文件行已变化，请重新预览')
            remove.add(number)
            prev = next((v.strip()[-140:] for v in reversed(lines[:number - 1]) if v.strip()), b'')
            after = next((v.strip()[:140] for v in lines[number:] if v.strip()), b'')
            notes.append(f'{path} 第 {number} 行，移除 {marker}\n上文 …{prev.decode('utf8', 'ignore')}\n下文 {after.decode('utf8', 'ignore')}…')
        changes[path.name] = b''.join((line for n, line in enumerate(lines, 1) if n not in remove))
    action = 'remove_empty_headings'
    outcome = {'action': action, 'key': key, 'citekey': ck, 'preview': not confirm, 'model_calls': 0, 'notes': notes, 'will_backup': list(changes)}
    if not confirm:
        return outcome
    _, _, staged = _stage_folder(runs, paper, folder, action)
    for name, candidate in changes.items():
        (staged / name).write_bytes(candidate)
    qa = _qa_staged(staged, paper)
    if not qa['ok']:
        return {**outcome, 'ok': False, 'published': [], 'candidate_evidence': issue_evidence(staged, ck, qa), 'message': '移除空标题后仍有验收错误，原文件已保留。'}
    _identity_check(client, paper)
    return _publish_verified(runs, found_run, state, paper, folder, staged, action, outcome, original_hashes)

def _adopt_remedy(client, runs, run_id, key, *, confirm):
    state, paper, found_run = _find_paper(runs, run_id, key)
    _identity_check(client, paper)
    working = copy.deepcopy(paper)
    from library_qa import validate_paper
    folder = _paper_folder(paper['citekey'])
    qa = validate_paper(folder, paper['citekey'], paper['primary_pdf'], require_qc=True, require_translation=_translation_required(working))
    working['qa'] = qa
    result = {'action': 'adopt_existing', 'key': key, 'citekey': paper['citekey'], 'qa_ok': qa.get('ok') is True, 'errors': [{'code': _clean(e.get('code'), 60), 'message': _clean(e.get('message'), 300)} for e in qa.get('errors', [])[:16]], 'model_calls': 0}
    if not confirm:
        result['preview'] = True
        result['notes'] = ['身份核验：Zotero 条目/正本路径/正本字节与本任务记录一致', '不调用模型；仅当上方错误列表为空（完整验收通过）时确认才会生效']
        return result
    if qa.get('ok') is not True:
        raise RuntimeError('现有产物未通过完整验收；不能按完成采纳。请先处理上方列出的问题。')
    _record_ledger(runs, key, action='adopt_existing', status='incomplete', reasons=['现有产物通过身份核验与完整验收，按完成采纳（未调用模型）'], release_hold=True, evidence={**_fingerprints(working), 'sync_status': 'pending'}, run_report=state.get('report'), run_id=found_run)
    result['ok'] = True
    result['message'] = '现有内容验收通过；请点击只完成本篇登记与索引（无模型调用）。'
    return result

def _front_matter_fields(text):
    from sync import front_matter
    fm, _, body = front_matter(text)
    return (fm, body)

def _migrate_targets(paper, folder):
    full = next((folder / f'{paper['citekey']}_{kind}.md' for kind in ('EN', 'MD') if (folder / f'{paper['citekey']}_{kind}.md').is_file()), None)
    if full is None:
        raise RuntimeError('缺少原文全文；无可迁移目标')
    full_fm, _ = _front_matter_fields(full.read_text(encoding='utf-8-sig'))
    changes = {}
    zh = folder / f'{paper['citekey']}_ZH.md'
    if zh.is_file():
        zh_text = zh.read_text(encoding='utf-8-sig')
        zh_fm, _ = _front_matter_fields(zh_text)
        new_fm = dict(zh_fm)
        touched = []
        for field in ('zotero_key', 'doi', 'title', 'citekey'):
            if str(zh_fm.get(field, '')) != str(full_fm.get(field, '')):
                new_fm[field] = full_fm.get(field, '')
                touched.append({'field': field, 'old': str(zh_fm.get(field, ''))[:120], 'new': str(full_fm.get(field, ''))[:120]})
        if not str(zh_fm.get('source', '')).strip():
            new_fm['source'] = 'legacy-migrated by library-remedy (beta.15)'
            touched.append({'field': 'source', 'old': '', 'new': new_fm['source']})
        if touched:
            changes[zh.name] = {'file': zh.name, 'fields': touched, 'candidate': _rewrite_front_matter(zh_text, new_fm)}
    return changes

def _rewrite_front_matter(text, new_fm):
    header = re.compile('---\\r?\\n(.*?)\\r?\\n---\\r?\\n?', re.S)
    match = header.match(text)
    if not match:
        raise RuntimeError('文件缺少 front matter；不能做元数据迁移')
    inner = match.group(1)
    for field, value in new_fm.items():
        scalar = _yaml_scalar(value)
        pattern = re.compile('(?m)^(' + re.escape(field) + ':)[ \\t]*.*$')
        if pattern.search(inner):
            inner = pattern.sub(lambda m: m.group(1) + ' ' + scalar, inner, count=1)
        else:
            inner = inner.rstrip('\r\n') + '\n' + f'{field}: {scalar}'
    return text[:match.start(1)] + inner + text[match.end(1):]

def _yaml_scalar(value):
    text = str(value)
    special = ''.join((chr(c) for c in (58, 34, 39, 123, 125, 91, 93, 44, 38, 42, 63, 124, 62)))
    if not text or text != text.strip() or any((c in text for c in special)) or (text.lower() in ('true', 'false', 'null', 'yes', 'no')):
        return json.dumps(text, ensure_ascii=False)
    return text

def _migrate_remedy(client, runs, run_id, key, *, confirm):
    state, paper, found_run = _find_paper(runs, run_id, key)
    _identity_check(client, paper)
    folder = _paper_folder(paper['citekey'])
    initial = {'primary': s.sha256(Path(paper['primary_pdf'])), 'files': _folder_hashes(folder, paper['citekey'])}
    changes = _migrate_targets(paper, folder)
    result = {'action': 'migrate_metadata', 'key': key, 'citekey': paper['citekey'], 'changes': [{'file': row['file'], 'fields': row['fields']} for row in changes.values()], 'ambiguous_provenance': True}
    if not confirm:
        result['preview'] = True
        result['notes'] = ['仅确定性修复派生文件（ZH）的元数据字段对齐与来源标记；正文一字不改', '旧全文的 source_pdf 不凭当前 PDF 文件名改写；来源不明请人工核实', '候选先在临时目录过完整验收，通过才备份并原子替换；失败则原字节保持不变']
        return result
    if not changes:
        raise RuntimeError('没有可确定性迁移的元数据问题；请人工审阅')
    stage_root = s.CACHE / 'remedy_preview'
    stage_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage_root) as temporary:
        stage = Path(temporary) / folder.name
        shutil.copytree(folder, stage, ignore=shutil.ignore_patterns('.sync_*.lock'))
        for name, row in changes.items():
            (stage / name).write_text(row['candidate'], encoding='utf-8')
        from library_qa import validate_paper
        qa = validate_paper(stage, paper['citekey'], paper['primary_pdf'], require_qc=True, require_translation=_translation_required(paper))
        if qa.get('ok') is not True:
            codes = sorted({str(e.get('code')) for e in qa.get('errors', []) if e.get('code')})
            raise RuntimeError('迁移候选未通过完整验收（' + ','.join(codes) + '）；未写入任何字节，请人工审阅')
        _assert_live_unchanged(paper, folder, initial)
        published = _publish(stage, folder, paper['citekey'], 'migrate_metadata')
        backup = published['backup']
        working = copy.deepcopy(paper)
        working.pop('qa', None)
        try:
            s.validate_completed_paper(working)
            if working.get('qa', {}).get('ok') is not True:
                raise RuntimeError('迁移后完整验收未通过')
        except Exception as error:
            rolled = _rollback(published)
            raise RuntimeError('迁移后复验失败；' + ('已回滚为原字节' if rolled else '回滚未完成，请从备份恢复：' + str(backup))) from error
    _record_ledger(runs, key, action='migrate_metadata', status='incomplete', reasons=['旧版元数据已确定性迁移并通过完整验收'], release_hold=True, evidence=_fingerprints(working), run_report=state.get('report'), run_id=found_run)
    return {**result, 'ok': True, 'backup': str(backup), 'message': '迁移完成：候选通过完整验收后写入，原字节备份于 ' + str(backup)}

def _recheck_remedy(client, runs, run_id, key, *, confirm):
    from library_intake import plan_item
    state, paper, _ = _find_paper(runs, run_id, key)
    plan = plan_item(client, key)
    blocked = [str(x) for x in plan.get('blocked', [])]
    categories = classify_reasons(blocked, s.LIBRARY, plan.get('citekey', ''))
    names = {row['category'] for row in categories}
    qa_summary, qa_ok, qa = ([], None, None)
    folder = _paper_folder(plan.get('citekey', ''))
    if folder is not None and folder.is_dir():
        from library_qa import validate_paper
        primary = paper.get('primary_pdf') if paper.get('primary_pdf') and Path(paper['primary_pdf']).is_file() else plan.get('primary_pdf', f'{plan.get('citekey', '')}.pdf')
        qa = validate_paper(folder, plan.get('citekey', ''), primary, require_qc=True, require_translation=_translation_required(paper))
        qa_ok = qa.get('ok') is True
        qa_summary = sorted({str(e.get('code')) for e in qa.get('errors', []) if e.get('code')})[:8]
    if blocked:
        status = 'missing_pdf' if 'missing_pdf' in names else 'needs_repair'
        reasons, release = (blocked, False)
        message = '复查仍未通过准备：' + '；'.join(blocked[:4])
    elif qa_ok is False:
        status, release = ('needs_repair', False)
        reasons = ['准备已通过，但产物完整验收未通过：' + ','.join(qa_summary)] if qa_summary else ['准备已通过，但产物完整验收未通过']
        message = reasons[0] + '。不能据此宣称已修好；可用预演/处置动作继续处理。'
    else:
        status, release = ('new', True)
        reasons = ['复查通过：准备核验通过' + ('、产物完整验收通过' if qa_ok else '（无既有产物可验收）') + '；条目回到可预演状态']
        message = '复查通过：该条目可重新预演（未写入任何内容；完成采纳需另行确认）。'
    if confirm:
        _record_ledger(runs, key, action='recheck', status=status, reasons=reasons, release_hold=release, run_id=run_id)
    return {'action': 'recheck', 'key': key, 'preview': not confirm, 'blocked': blocked[:8], 'classification': categories, 'qa_ok': qa_ok, 'qa_errors': qa_summary, 'current_qa': {'ok': qa_ok, 'errors': qa['errors'][:48], 'metrics': {'input_sha256': qa['metrics'].get('input_sha256', {})}} if qa else None, 'ok': not blocked and qa_ok is not False, 'message': message if confirm else '复查结果（只读；未改动）：' + ('通过' if not blocked and qa_ok is not False else '未通过')}

def _reading_identity(client, paper):
    family = _identity_check(client, paper)
    folder = _paper_folder(paper['citekey'])
    if folder is None or not folder.is_dir():
        raise RuntimeError('缺少文献目录')
    frozen = s.paper_fingerprint(paper)
    fulls = [x for x in ('EN', 'MD') if (folder / f'{paper['citekey']}_{x}.md').is_file()]
    if len(fulls) != 1:
        raise RuntimeError('需要唯一的 EN 或 MD 原文')
    kinds = fulls + ['Note']
    if fulls == ['EN'] and _translation_required(paper):
        kinds.append('ZH')
    for kind in kinds:
        path = folder / f'{paper['citekey']}_{kind}.md'
        if not path.is_file():
            raise RuntimeError('缺少文件：' + path.name)
        fm, body = _front_matter_fields(path.read_text(encoding='utf-8-sig'))
        if not body.strip() or fm.get('citekey') != paper['citekey'] or fm.get('zotero_key') != paper['key']:
            raise RuntimeError('文件身份不一致或正文为空：' + path.name)
        if kind in fulls and fm.get('source_pdf') != Path(paper['primary_pdf']).name:
            raise RuntimeError('原文 source_pdf 与正本不一致；须先核实来源')
    if s.paper_fingerprint(paper) != frozen:
        raise RuntimeError('文件发生变化；请重新预览')
    return (family, frozen)

def _reading_remedy(client, runs, run_id, key, action, params, *, confirm):
    state, paper, found_run = _find_paper(runs, run_id, key)
    family, frozen = _reading_identity(client, paper)
    if confirm and action == 'finalize_paper' and ('review_zh' in params):
        folder = _paper_folder(paper['citekey'])
        if any((s.sha256(folder / (paper['citekey'] + '_' + suffix + '.md')) != params.get('review_' + suffix.lower()) for suffix in ('EN', 'ZH'))):
            raise RuntimeError('对话后正式文件发生变化，请基于正式文件重新核验后登记')
    manual = (_ledger_row(runs, key) or {}).get('status') == 'manual'
    notes = ['保留全部原文、译文、Note、截图；不修改任何文献文件，不调用模型。', '仅核实文件身份与完整性；人工维护不代表自动 QA 通过。', '检测新增不再选择本篇；自动修复被禁用，之后可从历史任务撤销。'] if action == 'manual_maintain' else ['只刷新索引并登记本篇；失败的其他文献不阻碍本篇，不重做正文或翻译。', '自动模式核验当前结构；人工维护模式只核验身份和文件完整性。', '不会提交 Git，也不会提交你已有的笔记修改。索引步骤失败时不会登记为完成。']
    result = {'action': action, 'key': key, 'citekey': paper['citekey'], 'model_calls': 0, 'notes': notes, 'preview': not confirm}
    if not confirm:
        return result
    if action == 'manual_maintain':
        if params.get('accept_manual') is not True:
            raise RuntimeError('请明确确认保留当前版本并转为人工维护')
        if manual:
            return {**result, 'ok': True, 'message': '本篇已处于人工维护状态。'}
        _record_ledger(runs, key, action=action, status='manual', release_hold=True, reasons=['用户确认保留当前版本，人工维护；不是自动 QA 通过'], evidence={'manual_sha256': frozen, 'sync_status': 'pending'}, run_report=state.get('report'), run_id=found_run)
        return {**result, 'ok': True, 'status': 'manual', 'message': '已保留当前版本并转为人工维护；可撤销，尚未刷新索引。'}
    working = copy.deepcopy(paper)
    if not manual:
        working.pop('qa', None)
        s.validate_completed_paper(working)
        if working.get('qa', {}).get('ok') is not True:
            raise RuntimeError('当前内容未通过结构验收；若已手工修订，请先选择保留当前版本并转为人工维护')
    else:
        working['qa'] = None
        working['manual_maintained'] = True
    if s.paper_fingerprint(paper) != frozen:
        raise RuntimeError('核验期间文件已变化；请重新预览')
    from library_control import new_attempt
    from library_resume import verify_identity
    s.assert_unstaged()
    before_index = s.index_fingerprint()
    dirty = s.dirty_paths(s.LIBRARY)
    if any((path.startswith('indexes/') for path in dirty)):
        from library_resume import verified_dirty_indexes
        if not before_index or not verified_dirty_indexes(before_index, dirty):
            raise RuntimeError('索引存在未提交修改；保留现有索引，请先检查后再收尾')
    run = Path(runs) / new_attempt()
    run.mkdir(parents=True, exist_ok=False)
    closeout = {'id': run.name, 'papers': [working], 'status': 'running', 'warnings': [], 'source_run': found_run, 'requested': [key], 'manual_maintained': manual, 'before_index': before_index}

    def checkpoint():
        s.save_json(run / 'closeout_state.json', closeout)
    checkpoint()
    try:
        s.finalize(client, closeout, run, frozen=frozen, before_index=before_index, before=frozen, owned=[], source_map={key: family[0]}, dirty=dirty, commit=False, env=None, checkpoint=checkpoint, reuse_indexes=True, verify_snapshot=lambda snapshot: verify_identity(snapshot, [paper]))
        _record_ledger(runs, key, action=action, status='manual' if manual else 'complete', reasons=['人工维护；索引已刷新' if manual else '当前内容验收通过；单篇索引已刷新'], release_hold=True, evidence={'sync_status': 'indexed', 'index_run': run.name, 'source_run': found_run, 'citekey': working['citekey'], **({} if manual else _fingerprints(working))}, run_report=state.get('report'), run_id=found_run)
        mode = closeout.get('index_mode', 'rebuilt')
        detail = {'reused': '已核对库版本和本地文件状态，复用现有索引。', 'cached_snapshot': '复用已核验的 Zotero 快照，已按当前本地文件刷新索引。', 'rebuilt': '已取得完整 Zotero 快照并刷新索引。'}[mode]
        timing = closeout.get('index_timing_seconds', {})
        if timing:
            detail += f'快照读取与核对 {timing['snapshot']:.1f} 秒，索引核验与收尾 {sum((v for k, v in timing.items() if k not in ('snapshot', 'preflight', 'zotero'))):.1f} 秒。'
        return {**result, 'ok': True, 'status': 'manual' if manual else 'complete', 'index_run': run.name, 'index_mode': mode, 'index_timing_seconds': timing, 'message': '本篇登记完成。' + detail}
    except Exception as error:
        closeout.update(status='failed', error=_clean(str(error), 1000))
        raise
    finally:
        checkpoint()

def _execute_remedy(client, runs, run_id, key, action, params=None, *, confirm=False):
    if not isinstance(action, str) or not ACTION_RX.fullmatch(action):
        raise RuntimeError('未知处置动作：' + str(action)[:80])
    manual = (_ledger_row(runs, key) or {}).get('status') == 'manual'
    if manual and action not in ('undo', 'finalize_paper', 'manual_maintain'):
        raise RuntimeError('本篇由你人工维护；请先撤销人工维护，再选择自动检查或修复')
    if action in ('manual_maintain', 'finalize_paper'):
        return _reading_remedy(client, runs, run_id, key, action, params or {}, confirm=confirm)
    if action == 'remove_empty_headings':
        return _remove_empty_headings(client, runs, run_id, key, confirm=confirm)
    if action == 'publish_review':
        from library_paper_review import publication
        return publication(client, runs, run_id, key, params or {}, confirm)
    if action in WORKER_ACTIONS:
        if action == 'reparse_source' and (params or {}).get('explicit_fresh_parse') is not True and confirm:
            raise RuntimeError('全新解析必须显式选择（费用高）；请先在预览中勾选确认')
        return _worker_remedy(client, runs, run_id, key, action, params or {}, confirm=confirm)
    if action == 'adopt_existing':
        return _adopt_remedy(client, runs, run_id, key, confirm=confirm)
    if action == 'migrate_metadata':
        return _migrate_remedy(client, runs, run_id, key, confirm=confirm)
    if action == 'recheck':
        return _recheck_remedy(client, runs, run_id, key, confirm=confirm)
    if action in ('defer', 'exclude'):
        reason = str((params or {}).get('reason', '') or ('用户暂缓本篇' if action == 'defer' else '用户排除本篇'))
        if not confirm:
            return {'action': action, 'key': key, 'preview': True, 'notes': ['defer=暂缓并释放占用（之后可撤销）；exclude=自动发现不再选中（保留到你撤销）'], 'resulting_status': 'incomplete' if action == 'defer' else 'excluded'}
        row = _record_ledger(runs, key, action=action, run_id=run_id, status='incomplete' if action == 'defer' else 'excluded', reasons=[reason[:300]], release_hold=True)
        return {'action': action, 'key': key, 'ok': True, 'status': row.get('status'), 'message': '已记录处置（可撤销）。'}
    if action == 'undo':
        if not confirm:
            return {'action': 'undo', 'key': key, 'preview': True, 'notes': ['撤销最近一次显式处置，恢复其之前的状态']}
        ledger = load_issues(runs)
        undo_disposition(ledger, key)
        save_issues(runs, ledger)
        return {'action': 'undo', 'key': key, 'ok': True, 'status': ledger['items'][key].get('status'), 'message': '已撤销最近一次处置。'}
    raise RuntimeError('未知处置动作：' + str(action)[:80])

def remedy(client, runs, run_id, key, action, params=None, *, confirm=False, expected_binding=None):
    if not confirm:
        return _execute_remedy(client, runs, run_id, key, action, params, confirm=False)
    with s.workflow_lock():
        _guard_idle()
        if expected_binding is not None and binding(client, runs, run_id, key, action) != expected_binding:
            raise RuntimeError('预览已过期：输入在等待执行期间发生变化；请重新预览')
        _, paper, found_run = _find_paper(runs, run_id, key)
        from library_control import new_attempt
        attempt = new_attempt()
        record_path = Path(runs) / found_run / f'remedy_latest_{key}.json'
        attempt_dir = Path(runs) / attempt
        attempt_dir.mkdir(parents=True, exist_ok=False)
        record = {'run_id': attempt, 'source_run': found_run, 'key': key, 'action': action, 'status': 'running', 'started': dt.datetime.now().isoformat(timespec='seconds')}

        def persist():
            s.save_json(attempt_dir / 'remedy_state.json', record)
            s.save_json(record_path, record)
        persist()
        try:
            result = _execute_remedy(client, runs, run_id, key, action, params, confirm=True)
            record.update(status='paused' if result.get('paused') else 'completed' if result.get('ok') else 'failed', result=result, exit_code=75 if result.get('paused') else 0 if result.get('ok') else 1)
            baseline_path = Path(runs) / found_run / f'remedy_baseline_{key}.json'
            if result.get('ok') and (action in (*WORKER_ACTIONS, 'adopt_existing', 'remove_empty_headings', 'migrate_metadata', 'publish_review') or (action == 'finalize_paper' and result.get('status') != 'manual' and (not baseline_path.exists()))):
                baseline = copy.deepcopy(paper)
                baseline.pop('qa', None)
                s.validate_completed_paper(baseline)
                if baseline.get('qa', {}).get('ok') is not True:
                    raise RuntimeError('处置结果记录前完整验收未通过；请复查当前文件')
                baseline.update(exit_code=0, progress_phase='validated', qc_log=[], blocked=[])
                record['qa'] = baseline['qa']
                s.save_json(baseline_path, {'attempt': attempt, 'paper': baseline})
            return result
        except Exception as error:
            record.update(status='failed', exit_code=1, error=_clean(str(error), 1000))
            raise
        finally:
            record['finished'] = dt.datetime.now().isoformat(timespec='seconds')
            persist()
