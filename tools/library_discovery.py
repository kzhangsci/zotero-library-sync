# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from __future__ import annotations
import copy
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

def timestamp(value):
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.astimezone(dt.timezone.utc)

def utc(value):
    return timestamp(value).isoformat()

def revision(runs):
    path = Path(runs) / 'discovery.json'
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None

def history(runs):
    states = []
    for path in sorted(Path(runs).glob('*/state.json')):
        try:
            state = json.loads(path.read_text(encoding='utf-8'))
            timestamp(state['started'])
            states.append(state)
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f'同步历史损坏，未扩大扫描范围：{path}') from exc
    return sorted(states, key=lambda s: timestamp(s['started']))

def apply_result(ledger, state):
    result = copy.deepcopy(ledger)
    papers = {p['key']: p for p in state.get('papers', [])}
    isolated = {p['key']: p for p in state.get('deferred', []) if p.get('intake_run_id') == state['id']}
    requested = dict.fromkeys([*state.get('requested', list(papers)), *isolated])
    for key in requested:
        if not re.fullmatch('[A-Z0-9]{8}', key):
            raise RuntimeError('历史条目 key 无效，未改动待办')
        old = result['entries'].get(key, {})
        if old.get('run_started') and timestamp(old['run_started']) > timestamp(state['started']):
            continue
        paper = papers.get(key) or isolated.get(key, {})
        complete = state.get('status') == 'completed' or (state.get('status') == 'partial' and state.get('workflow_complete') is True)
        complete = (complete or bool(paper.get('index_receipt') and state.get('published_indexes'))) and paper.get('qa', {}).get('ok') is True and bool(paper.get('index'))
        reason = '; '.join(paper.get('blocked', [])) or paper.get('error')
        if not reason and state.get('phase') == 'intake':
            reason = '附件准备已完成，等待正文处理' if paper.get('status') == 'applied' else '本批尚未执行，保留待办'
        result['entries'][key] = {**old, 'status': 'completed' if complete else 'pending', 'citekey': paper.get('citekey', old.get('citekey', '')), 'run_started': state['started'], 'run_id': state['id'], 'reason': '' if complete else reason or state.get('error', '尚未通过完整收尾')}
    return result

def load(runs, *, seed_since=None):
    path = Path(runs) / 'discovery.json'
    states = history(runs)
    if path.exists():
        try:
            ledger = json.loads(path.read_text(encoding='utf-8'))
            if ledger['schema'] != 1 or not isinstance(ledger['entries'], dict):
                raise ValueError('schema')
            timestamp(ledger['since'])
            for key, entry in ledger['entries'].items():
                if not re.fullmatch('[A-Z0-9]{8}', key) or entry.get('status') not in ('pending', 'completed'):
                    raise ValueError('entry')
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError('新增发现台账损坏；请检查 discovery.json，不能退回扫描历史库') from exc
    else:
        completed = [s for s in states if s.get('status') == 'completed']
        if completed:
            since = utc(completed[0]['started'])
        elif seed_since:
            dt.date.fromisoformat(seed_since)
            since = utc(seed_since)
        else:
            raise RuntimeError('没有可靠的新增起点；首次请用 -Since YYYY-MM-DD 预览并确认，绝不自动处理历史积压')
        ledger = {'schema': 1, 'since': since, 'entries': {}}
    for state in states:
        ledger = apply_result(ledger, state)
    return ledger

def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else None

def issue_changed(library, row, *, accepted=False):
    if not isinstance(row, dict):
        return False
    citekey = row.get('citekey')
    if isinstance(citekey, str) and re.fullmatch('[^<>:"/\\\\|?*\\x00-\\x1f]+', citekey) and (citekey not in ('.', '..')):
        folder = Path(library) / 'papers' / citekey
        recorded = row.get('evidence', {}).get('content_sha256') if isinstance(row.get('evidence'), dict) else None
        if isinstance(recorded, dict) and recorded:
            current = {f'{citekey}_{suffix}.md': _sha(folder / f'{citekey}_{suffix}.md') for suffix in ('EN', 'MD', 'ZH', 'Note')}
            for name, digest in recorded.items():
                if current.get(name) != digest:
                    if accepted:
                        from mineru_images import verified_document_change
                        if verified_document_change(library, citekey, name, digest, current.get(name)):
                            continue
                    return True
    reasons = row.get('reasons') if isinstance(row.get('reasons'), list) else []
    for reason in reasons:
        match = re.search('missing attachment file: (.+)$', str(reason))
        if match and Path(match.group(1).strip().rstrip('》。；;,.')).is_file():
            return True
    return False

def _preflight_only(reasons, issue, source_paper):
    from library_issues import substantive_reasons
    dispositions = issue.get('dispositions') or []
    released = not dispositions or (dispositions[-1].get('action') == 'recheck' and dispositions[-1].get('release_hold') is True)
    if issue.get('status') in ('needs_repair', 'missing_pdf') and (not issue.get('evidence', {}).get('content_sha256')) and (source_paper.get('exit_code') is None) and (not source_paper.get('qa')) and released:
        if issue.get('read_only_recheck') is True:
            return True
        if source_paper.get('intake_recheck') is True and reasons == [r[:300] for r in substantive_reasons(source_paper.get('blocked', []))]:
            return True
        error = 'IntakeBlocked: children changed while waiting for BBT: unrelated attachment fields'
        if source_paper.get('status') == 'failed' and source_paper.get('error') == error and (source_paper.get('metadata_restore') in ('restored', 'unchanged')) and (not source_paper.get('blocked')) and (reasons == ['附件/元数据准备失败：' + error]):
            return True
    if len(reasons) == 1 and reasons[0].startswith('MissingCreator: '):
        return issue.get('status') == 'needs_repair' and (not issue.get('dispositions')) and (not issue.get('evidence', {}).get('content_sha256')) and (not (source_paper.get('qa') or source_paper.get('exit_code') is not None))
    return issue.get('status') in ('needs_repair', 'missing_pdf') and (not (source_paper or issue.get('evidence') or issue.get('dispositions'))) and bool(reasons) and any((reason.startswith('IntakeBlocked: ') for reason in reasons)) and all((reason.startswith(('IntakeBlocked: missing/unmapped publicationTitle:', 'IntakeBlocked: ambiguous attachment role:')) or re.fullmatch('IntakeBlocked: unsupported linked attachment: [A-Z0-9]{8}', reason) or reason in ('IntakeBlocked: no PDF', 'a clean primary is required') for reason in reasons))

def _legacy_queue_only(issue, reasons):
    if issue.get('status') != 'needs_repair' or not issue.get('reasons') or reasons:
        return False
    dispositions = issue.get('dispositions', [])
    evidence = issue.get('evidence', {})
    if not dispositions:
        return not evidence
    last = dispositions[-1] if isinstance(dispositions, list) else None
    return isinstance(last, dict) and last.get('action') == 'recheck' and (last.get('status') == 'new') and (last.get('release_hold') is True) and (issue.get('hold_released') is True) and (evidence in ({}, {'source_sha256': '', 'content_sha256': {}}))

def discover(client, runs, limit=0, library=None):
    from library_paths import BASELINE_DATE
    if library is None:
        from library_paths import LIBRARY as library
    ledger = load(runs, seed_since=BASELINE_DATE)
    from library_issues import load as load_issues, substantive_reasons
    issues = load_issues(runs).get('items', {})
    latest = {}
    for state in history(runs):
        for paper in state.get('planned_papers', []):
            if isinstance(paper, dict) and paper.get('key'):
                latest.setdefault(paper['key'], (state, paper))
        for paper in state.get('papers', []):
            if isinstance(paper, dict) and paper.get('key'):
                latest[paper['key']] = (state, paper)
        for row in state.get('deferred', []):
            if row.get('intake_run_id') == state['id']:
                latest[row['key']] = (state, row)
        for row in state.get('needs_action', []):
            key = row.get('key')
            if key and (row.get('paper') or any((str(r).startswith(('恢复产物验收未通过', '恢复 worker 退出码')) for r in row.get('reasons', [])))):
                latest[key] = (state, row.get('paper') or {'key': key, 'citekey': row.get('citekey', '')})
    items = client.list_all('items/top')
    candidates, attention, reopened, visible = ({}, [], [], set())
    for item in items:
        d, key = (item['data'], item['key'])
        if d.get('deleted') or d.get('itemType') in ('attachment', 'annotation', 'note'):
            continue
        visible.add(key)
        issue = issues.get(key, {})
        issue_status = issue.get('status') if isinstance(issue, dict) else None
        if issue_status in ('complete', 'excluded', 'manual'):
            continue
        previous = ledger['entries'].get(key, {})
        if previous.get('status') == 'completed':
            continue
        evidence = issue.get('evidence', {}) if isinstance(issue, dict) else {}
        source_state, source_paper = latest.get(key, ({}, {}))
        if source_state and source_paper:
            from library_remedy import _effective_paper
            source_paper = _effective_paper(runs, source_state.get('id', ''), source_paper, library=library)
        if (source_paper.get('qa') or {}).get('ok') is True:
            fingerprints = source_paper.get('qa', {}).get('metrics', {}).get('input_sha256', {})
            changed = issue_changed(library, {'citekey': source_paper.get('citekey'), 'evidence': {'content_sha256': fingerprints}}, accepted=True) if fingerprints else False
            attention.append({'key': key, 'citekey': source_paper.get('citekey') or d.get('citationKey', ''), 'title': d.get('title', ''), 'dateAdded': d['dateAdded'], 'run_id': source_state.get('id'), 'discovery_status': 'user_modified' if changed else 'closeout', 'blocked': ['此前单篇验收通过；当前文件已有修改，保留批注与修订，请人工决定是否复查/采纳' if changed else '此前单篇验收通过；请选择只完成本篇登记与索引，不重做内容']})
            continue
        try:
            recent = timestamp(d['dateAdded']) >= timestamp(ledger['since'])
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f'{key} 的添加日期无效，不能可靠判断是否新增') from exc
        reasons = substantive_reasons(issue.get('reasons', []))
        queue_only = _legacy_queue_only(issue, reasons)
        preflight_ready = False
        if _preflight_only(reasons, issue, source_paper):
            from library_intake import plan_item
            fresh = plan_item(client, key)
            if fresh['blocked']:
                attention.append({'key': key, 'citekey': d.get('citationKey', ''), 'title': d.get('title', ''), 'dateAdded': d['dateAdded'], 'issue_status': issue_status, 'discovery_status': 'attention', 'run_id': source_state.get('id'), 'blocked': fresh['blocked'], 'blocker_code': fresh.get('blocker_code', ''), 'unmapped_publication_title': fresh.get('unmapped_publication_title', '')})
                continue
            reopened.append(key)
            preflight_ready = True
        elif issue_status in ('needs_repair', 'missing_pdf', 'incomplete') and (not queue_only):
            changed = issue_changed(library, issue)
            content_changed = changed and bool(evidence.get('content_sha256'))
            if changed and (not content_changed):
                reopened.append(key)
            else:
                attention.append({'key': key, 'citekey': d.get('citationKey', ''), 'title': d.get('title', ''), 'dateAdded': d['dateAdded'], 'issue_status': issue_status, 'run_id': source_state.get('id'), 'discovery_status': 'user_modified' if content_changed else 'attention', 'blocked': ['当前文件与历史记录不同，可能含手工批注或修订；默认保留，请显式复查后决定处置'] if content_changed else (reasons or ['此前未完成；等待处置动作或显式复查'])[:4] + ['指纹未变化；检测新增不会自动重发模型']})
                continue
        if recent or previous.get('status') == 'pending' or preflight_ready:
            citekey = d.get('citationKey', '')
            safe_key = isinstance(citekey, str) and re.fullmatch('[^<>:"/\\\\|?*\\x00-\\x1f]+', citekey) and (citekey not in ('.', '..'))
            if safe_key and (Path(library) / 'papers' / citekey / f'{citekey}_ZH.md').is_file():
                attention.append({'key': key, 'citekey': citekey, 'title': d.get('title', ''), 'dateAdded': d['dateAdded'], 'run_id': source_state.get('id'), 'discovery_status': 'attention', 'blocked': ['已有中文笔记，但缺少可靠的完整收尾记录；保留已有内容与批注，不自动修订。请先复查/采纳；无历史任务时可在 Zotero 明确选择该篇再预演']})
                continue
            candidates[key] = {'key': key, 'citekey': d.get('citationKey', ''), 'title': d.get('title', ''), 'dateAdded': d['dateAdded']}
    ordered = sorted(candidates.values(), key=lambda p: (ledger['entries'].get(p['key'], {}).get('last_reviewed', ''), timestamp(p['dateAdded']), p['key']))
    cap = min(limit or 25, 25)
    selected, deferred = (ordered[:cap], [])
    for p in ordered[cap:]:
        deferred.append({**p, 'discovery_status': 'backlog', 'blocked': ['超出本批上限；保留到下次确认']})
    for key, entry in ledger['entries'].items():
        if entry['status'] == 'pending' and key not in visible and (key not in issues):
            deferred.append({'key': key, 'citekey': entry.get('citekey', ''), 'blocked': ['条目不在当前有效库中；保留待办，请人工核对']})
    return {'mode': 'automatic', 'since': ledger['since'], 'seed_since': BASELINE_DATE, 'revision': revision(runs), 'observed': ordered, 'deferred': deferred, 'attention': attention, 'reopened': reopened, 'selected': [p['key'] for p in selected]}

def begin(runs, plan):
    discovery = plan['discovery']
    if discovery['revision'] != revision(runs):
        raise RuntimeError('预览后新增发现台账已变化，请重新预览；没有重复启动')
    ledger = load(runs, seed_since=discovery.get('seed_since'))
    if utc(ledger['since']) != utc(discovery['since']):
        raise RuntimeError('新增发现起点变化，请重新预览')
    for p in discovery['observed']:
        old = ledger['entries'].get(p['key'], {})
        ledger['entries'][p['key']] = {**old, 'citekey': p.get('citekey', ''), 'status': old.get('status', 'pending')}
    for p in plan.get('deferred', []):
        if p.get('discovery_status') == 'attention' and p.get('intake_run_id'):
            continue
        old = ledger['entries'].get(p['key'], {})
        ledger['entries'][p['key']] = {**old, 'citekey': p.get('citekey', ''), 'status': 'pending', 'reason': '; '.join(p.get('blocked', []))}
    for p in plan['items']:
        old = ledger['entries'].get(p['key'], {})
        ledger['entries'][p['key']] = {**old, 'status': 'pending', 'reason': '用户已确认，等待完整收尾'}
    for key in discovery.get('selected', [p['key'] for p in plan['items']]):
        if key in ledger['entries']:
            ledger['entries'][key]['last_reviewed'] = utc(plan['created'])
    return ledger
