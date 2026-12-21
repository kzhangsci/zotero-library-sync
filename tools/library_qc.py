# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from __future__ import annotations
import contextlib
import contextvars
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from glm_concurrency import atomic_json, _digest
CURRENT = contextvars.ContextVar('qc_progress', default=None)
_SINGLE = {}
_SINGLE_LOCK = threading.RLock()

@contextlib.contextmanager
def single(run, paper, action):
    with _SINGLE_LOCK:
        if _SINGLE:
            raise RuntimeError('单篇质检正在运行，请勿重复提交')
        _SINGLE.update(run=run, key=paper['key'], citekey=paper['citekey'], action=action)
    try:
        yield
    finally:
        with _SINGLE_LOCK:
            _SINGLE.clear()

def single_status():
    with _SINGLE_LOCK:
        if not _SINGLE:
            return None
        run = _SINGLE['run']
        return {**_SINGLE, 'run': run.name, 'qc': progress(run, _SINGLE['key']), 'pause_requested': (run / 'pause_request.json').exists()}

def pause_single(run_id, stop):
    with _SINGLE_LOCK:
        if not _SINGLE or _SINGLE['run'].name != run_id:
            raise RuntimeError('单篇任务已结束或已切换，请刷新状态')
        atomic_json(_SINGLE['run'] / 'pause_request.json', {'intent': 'stop_keep_progress' if stop else 'pause'})
        return dict(run_id=run_id, status='pause_requested', message='已请求暂停单篇处理，等待在途请求完成。')

class Paused(Exception):
    pass

def progress(run, key, *, details=False):
    if not re.fullmatch('[A-Z0-9]{8}', key or ''):
        return {}
    try:
        path = Path(run) / f'qc_{key}.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('key') != key or data.get('schema') != 1:
            return {}
        if data.get('state') == 'running' and data.get('started'):
            data['elapsed'] = round(max(0, time.time() - data['started']), 1)
        if details:
            return data
        return {k: data[k] for k in ('total', 'completed', 'cached', 'requests', 'inflight', 'state', 'accepted', 'rejected', 'omitted', 'error', 'failed', 'updated', 'started', 'retries', 'start_line', 'reason', 'elapsed', 'splits', 'report') if k in data}
    except (OSError, ValueError, TypeError):
        return {}

@contextlib.contextmanager
def tracking(key, src, text, body, pdf):
    request = os.environ.get('LIBRARY_SYNC_PAUSE_FILE')
    if not request or not re.fullmatch('[A-Z0-9]{8}', key):
        yield None
        return
    session = Session(Path(request), key, src, text, body, pdf)
    token = CURRENT.set(session)
    try:
        yield session
    except Paused:
        session.save(state='paused')
        raise
    except Exception as exc:
        session.save(state='failed', error=error_label(exc))
        raise
    finally:
        CURRENT.reset(token)

def reading_hints(folder, paper):
    if not folder or not paper.get('primary_pdf'):
        return []
    import qc_glm as qc
    ck = paper['citekey']
    english = folder / (ck + '_EN.md')
    chinese = folder / (ck + '_ZH.md')
    if not english.is_file():
        return []
    lines = english.read_text(encoding='utf-8-sig').splitlines()
    pattern = '\\b([A-Za-z]{2,}?)(?:fi|fl){8,} ([a-z]{2,})\\b'
    hits = [(n, line, m) for n, line in enumerate(lines, 1) if re.search('(?:fi|fl){8,}', line) for m in re.finditer(pattern, line)][:8]
    if not hits:
        return []
    pdf = Path(paper['primary_pdf'])
    if not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != paper.get('source_sha256'):
        return []
    import fitz
    with fitz.open(str(pdf)) as doc:
        pages = [qc.norm(p.get_text()) for p in doc]
    zh = chinese.read_text(encoding='utf-8-sig').splitlines() if chinese.is_file() else []
    results = []
    for n, line, m in hits:
        proposed = m[1] + m[2]
        candidate = line[:m.start()] + proposed + line[m.end():]
        anchor = qc.norm(qc.clean(line[:m.start()]))[-24:] + qc.norm(proposed)
        if qc.verified_ligature(line, candidate, ''.join(pages)) != candidate:
            continue
        page = [i for i, p in enumerate(pages, 1) if anchor in p]
        if len(page) != 1:
            continue
        loc = [i for i, z in enumerate(zh, 1) if z.lstrip().startswith('>') and m[0] in z]
        results.append({'en': n, 'zh': loc[0] if len(loc) == 1 else None, 'page': page[0], 'before': m[0], 'after': proposed})
    return results

def failure(data):
    if not data.get('error'):
        return ''
    return f'英文质检完成 {data.get('completed', 0)}/{data.get('total', 0)} 块。第 {data.get('failed', '?')} 块从英文第 {data.get('start_line', '?')} 行开始。{data['error']}。质检未完成，本轮未启动后续翻译。'

def error_label(exc):
    if type(exc).__name__ == 'QCProtocolError':
        return '质检回复段号不符，或替换位置无法唯一确定，已保留原文'
    if getattr(exc, 'code', '') == 'empty_content':
        return '模型没有返回可用正文（empty_content）'
    if getattr(exc, 'finish_reason', '') == 'length':
        return '模型回复被截断（finish_reason=length）'
    return str(getattr(exc, 'code', None) or type(exc).__name__)[:80]

class Session:

    def __init__(self, request, key, src, text, body, pdf):
        self.request = request
        self.path = request.parent / f'qc_{key}.json'
        self.offset = text[:len(text) - len(body)].count('\n') if text.endswith(body) else text[:max(0, text.find(body))].count('\n')
        self.lock = threading.RLock()
        self.data = dict(schema=1, key=key, file=str(src), pdf=str(pdf or ''), report=str(self.path), input_hash=hashlib.sha256(text.encode()).hexdigest(), state='running', started=time.time(), completed=0, cached=0, requests=0, retries=0, splits=0, inflight=[], accepted=0, rejected=0, omitted=0, changes=[], blocks=[])
        self.extra = 0

    def save(self, **kw):
        with self.lock:
            self.data.update(kw, updated=time.time(), elapsed=round(time.time() - self.data['started'], 1))
            atomic_json(self.path, self.data)

    def check(self):
        if self.request.is_file():
            raise Paused()

    def bump(self, field):
        with self.lock:
            self.data[field] += 1
            self.save()

    def plan(self, groups, lines):
        self.save(total=len(groups), blocks=[dict(number=n, lines=lines[n - 1], digest=_digest(g), state='waiting') for n, g in enumerate(groups, 1)])

    def event(self, n, action):
        if action == 'check':
            self.check()
            return
        with self.lock:
            block = self.data['blocks'][n]
            if action in ('request', 'http_retry'):
                self.check()
                if action == 'http_retry':
                    self.data['retries'] += 1
                block['requests'] = block.get('requests', 0) + 1
                self.data['requests'] += 1
                block['sent'] = time.time()
            elif action == 'cache':
                block['hits'] = block.get('hits', 0) + 1
            self.save()

    def run(self, n, work):
        self.check()
        with self.lock:
            row = self.data['blocks'][n]
            row.update(state='running', started=time.time())
            self.data['inflight'].append(n + 1)
            self.save()
        try:
            result = work()
        except Paused:
            with self.lock:
                row.update(state='paused')
            raise
        except Exception as exc:
            with self.lock:
                row.update(state='failed', error=error_label(exc))
                self.data.update(failed=n + 1, start_line=row['lines'][0], error=row['error'])
            raise
        else:
            with self.lock:
                row.update(state='cached' if not row.get('requests') and row.get('hits') else 'answered')
                if row['state'] == 'cached':
                    self.data['cached'] += 1
                self.data['completed'] += 1
            return result
        finally:
            with self.lock:
                row['elapsed'] = round(time.time() - row['started'], 1)
                self.data['inflight'].remove(n + 1)
                self.save()

    def change(self, n, idx, old, new, reason):
        with self.lock:
            line = self.data['blocks'][n]['lines'][idx - 1]
            self.data['changes'].append(dict(block=n + 1, paragraph=idx, line=line, before=old, after=new, reason=reason, decision='rejected' if reason else 'candidate'))

    def ready(self, accepted, rejected):
        self.save(state='checked', accepted=accepted, rejected=max(rejected, sum((1 for c in self.data['changes'] if c['reason']))), omitted=sum((1 for c in self.data['changes'] if c['reason'] == 'chunk dropped')))

    def additional(self, count):
        with self.lock:
            self.check()
            if self.extra + count > 8:
                return False
            self.extra += count
            return True

def schedule(groups, ask, width, session):
    results = [None] * len(groups)
    if width <= 1 or len(groups) <= 1:
        for n, g in enumerate(groups):
            results[n] = ask(n, g)
        return results
    with ThreadPoolExecutor(max_workers=width) as pool:
        pending, next_group = ({}, 0)
        while pending or next_group < len(groups):
            while len(pending) < width and next_group < len(groups):
                if session:
                    session.check()
                pending[pool.submit(ask, next_group, groups[next_group])] = next_group
                next_group += 1
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                results[pending.pop(future)] = future.result()
    return results

def _parts(group):
    if len(group) > 1:
        mid = min(range(1, len(group)), key=lambda i: abs(2 * sum(map(len, group[:i])) - sum(map(len, group))))
        return (group[:mid], group[mid:])
    text = group[0]
    if len(text) < 600 or re.search('[\\n\\r\\x60|<>\\[\\]\\\\{}]', text):
        return None
    cuts = [m.start() for m in re.finditer('(?<=[.!?]) (?=[A-Z])', text) if text[:m.start()].count('$') % 2 == 0 and text[m.start():].count('$') % 2 == 0 and (100 < m.start() < len(text) - 100)]
    if not cuts:
        return None
    cut = min(cuts, key=lambda i: abs(2 * i - len(text)))
    return ([text[:cut]], [text[cut + 1:]])

def recover(group, be, cache, session, n, depth=0):
    import qc_glm as qc
    session.check()
    old_prompt = qc.PROMPT + '\n\n'.join((f'[{i}]\n{p}' for i, p in enumerate(group, 1)))
    marker = cache / ('split-' + _digest([cache.name, be.cache_identity, old_prompt]) + '.json')
    parts = _parts(group) if depth < 3 else None
    if not (parts and marker.is_file()):
        full = False
        for attempt in range(2):
            try:
                session.check()
                return qc.request_changes(group, be, cache, lambda action: session.event(n, action), **{'full': True} if full else {})
            except Exception as exc:
                empty = getattr(exc, 'code', '') == 'empty_content'
                cutoff = getattr(exc, 'code', '') == 'incomplete_completion' and getattr(exc, 'finish_reason', None) == 'length'
                protocol = isinstance(exc, qc.QCProtocolError)
                if not (empty or cutoff or protocol):
                    raise
                if (empty or protocol) and (not attempt) and session.additional(1):
                    full = protocol
                    session.bump('retries')
                    continue
                if not parts or not session.additional(2):
                    raise
                atomic_json(marker, {'schema': 1, 'type': 'length' if cutoff else 'protocol' if protocol else 'empty_content'})
                break
    session.bump('splits')
    left, right = parts
    a = recover(left, be, cache, session, n, depth + 1)
    b = recover(right, be, cache, session, n, depth + 1)
    if len(group) == 1:
        return {1: a.get(1, left[0]) + ' ' + b.get(1, right[0])} if a or b else {}
    return {**a, **{i + len(left): p for i, p in b.items()}}
