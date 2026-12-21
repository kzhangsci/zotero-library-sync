# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fix_latex_spacing
import qc_glm
from common import REPORTS, add_common_args, year_of, zotero_data_dir, sha256
API = 'http://127.0.0.1:23119/api/users/0'
import library_qa
from library_qa import label_image_paragraph
from library_paths import LIBRARY as LIB, GLOSSARY
SUFFIXES = ('_ZH', '_EN', '_MD', '_Note')
CJK = re.compile('[一-鿿]')
KANA = re.compile('[\\u3041-\\u3096\\u30a1-\\u30fa]')
CACHE = REPORTS / '_cache'
SNAPSHOT = CACHE / 'zotero_snapshot.json'
FAIL_MEMO = CACHE / 'sync_failures.json'
CODEX_FLAG = CACHE / '_codex_exhausted.txt'
QC_TRASH = LIB / '.trash' / f'qc_glm_{dt.date.today().strftime('%Y%m%d')}'
STOP_FILE = CACHE / 'sync_stop.txt'
NO_TRANSLATE_LIST = REPORTS / 'sync_no_translate.txt'
FALLBACK_MODEL = 'bigmodel/glm-5.3-flash'
STALE_LOCK_HOURS = {'md': 2.0, 'zh': 12.0, 'qc': 6.0}
MAX_FAILS = 3

def api_all(path: str, params: dict | None=None) -> list:
    out, start = ([], 0)
    while True:
        q = {'limit': 100, 'start': start, **(params or {})}
        with urllib.request.urlopen(API + path + '?' + urllib.parse.urlencode(q), timeout=120) as r:
            batch, total = (json.load(r), int(r.headers.get('Total-Results', '0') or 0))
        out.extend(batch)
        start += len(batch)
        if not batch or start >= total:
            break
    return out

def load_zotero(log=print, snapshot_max_age: int=0) -> tuple[dict, dict, dict]:
    if snapshot_max_age > 0 and SNAPSHOT.is_file() and (time.time() - SNAPSHOT.stat().st_mtime < snapshot_max_age * 60):
        snap = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
        items, cols_raw = (snap['items'], snap['collections'])
        log(f'- Zotero snapshot from {snap.get('time')} (younger than {snapshot_max_age} min)')
        return _index_zotero(items, cols_raw)
    try:
        items = api_all('/items')
        cols_raw = api_all('/collections')
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            tmp = SNAPSHOT.with_suffix(f'.{os.getpid()}.tmp')
            tmp.write_text(json.dumps({'time': dt.datetime.now().isoformat(timespec='seconds'), 'items': items, 'collections': cols_raw}), encoding='utf-8')
            os.replace(tmp, SNAPSHOT)
        except OSError:
            pass
    except Exception as e:
        if not SNAPSHOT.is_file():
            raise
        snap = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
        log(f'!! Zotero API unavailable ({str(e)[:80]}); using snapshot from {snap.get('time')}')
        items, cols_raw = (snap['items'], snap['collections'])
    return _index_zotero(items, cols_raw)

def _index_zotero(items: list, cols_raw: list) -> tuple[dict, dict, dict]:
    cols = {c['key']: c['data'] for c in cols_raw if not c['data'].get('deleted')}
    reg = {x['key']: x['data'] | {'_parsedDate': (x.get('meta') or {}).get('parsedDate') or ''} for x in items if not x['data'].get('deleted') and x['data']['itemType'] not in ('attachment', 'note', 'annotation')}
    atts: dict[str, list] = defaultdict(list)
    for x in items:
        d = x['data']
        if not d.get('deleted') and d['itemType'] == 'attachment' and (d.get('parentItem') in reg):
            atts[d['parentItem']].append(d | {'key': x['key']})
    return (reg, atts, cols)

def col_path(cols: dict, key: str) -> str:
    parts = []
    while key:
        c = cols.get(key)
        if not c:
            break
        parts.append(c['name'])
        key = c.get('parentCollection') or ''
    return '/'.join(reversed(parts))

def primary_pdf(item_key: str, ck: str, atts: dict, *, storage=None) -> Path | None:
    if storage is None:
        storage = zotero_data_dir() / 'storage'
    pdfs = [a for a in atts.get(item_key, []) if a.get('contentType') == 'application/pdf' and a.get('linkMode') in ('imported_file', 'imported_url') and a.get('filename')]
    if not pdfs:
        return None
    secondary = re.compile('_annotated|_preprint|_supplement|_lowres|_translation|_superseded_|moesm|\\besm\\b|supp|\\bsi\\.pdf$|supplementary', re.I)
    pdfs.sort(key=lambda a: (a['filename'] != f'{ck}.pdf', bool(secondary.search(a['filename'])), a['filename']))
    for a in pdfs:
        if a['filename'] != f'{ck}.pdf' and (secondary.search(a['filename']) or '_manuscript' in a['filename'].lower()):
            continue
        p = storage / a['key'] / a['filename']
        if p.is_file():
            return p
    return None

def chinese_full_text(data, folder, ck):
    title = data.get('title') or ''
    return (data.get('language') or '').lower().startswith('zh') or (bool(CJK.search(title)) and (not KANA.search(title))) or (folder / f'{ck}_MD.md').is_file()

def paper_files_present(folder, ck, lang_zh):
    has = {suffix: (folder / f'{ck}{suffix}.md').is_file() for suffix in SUFFIXES}
    has['_FULL'] = has['_MD' if lang_zh else '_EN']
    return has

def front_matter(text: str) -> tuple[dict, str, str]:
    m = re.match('---\\r?\\n(.*?)\\r?\\n---\\r?\\n?', text, re.S)
    if not m:
        return ({}, '', text)
    fm = {}
    for line in m.group(1).splitlines():
        mm = re.match('^([A-Za-z_][\\w-]*):\\s*(.*)$', line)
        if mm:
            v = mm.group(2).strip()
            if v.startswith('"') and v.endswith('"'):
                try:
                    v = json.loads(v)
                except Exception:
                    v = v[1:-1]
            fm[mm.group(1)] = v
    return (fm, m.group(1), text[m.end():])

def yaml_block(fields: dict) -> str:
    lines = []
    for k, v in fields.items():
        if isinstance(v, list):
            lines.append(f'{k}:')
            lines += [f'  - {json.dumps(x, ensure_ascii=False)}' for x in v]
        elif isinstance(v, str) and re.search('[:#\\"\'\\[\\]{}]', v):
            lines.append(f'{k}: {json.dumps(v, ensure_ascii=False)}')
        else:
            lines.append(f'{k}: {v}')
    return '---\n' + '\n'.join(lines) + '\n---\n'

def scan_library() -> dict[str, Path]:
    out: dict[str, Path] = {}
    for folder in (LIB / 'papers').iterdir() if (LIB / 'papers').is_dir() else []:
        if not folder.is_dir():
            continue
        for md in folder.glob('*.md'):
            fm, _, _ = front_matter(md.read_text(encoding='utf-8', errors='ignore')[:4000])
            zk = fm.get('zotero_key')
            if zk:
                out[zk] = folder
                break
    return out

def creators_str(cr: list[dict]) -> str:
    return '; '.join(((c.get('lastName') or c.get('name') or '') + (', ' + c['firstName'] if c.get('firstName') else '') for c in cr))

def info_callout(d: dict, ck: str, key: str) -> str:
    pub = d.get('publicationTitle') or d.get('proceedingsTitle') or d.get('bookTitle') or d.get('university') or d.get('repository') or ''
    vol = ' '.join((x for x in (d.get('volume') and f'{d['volume']}', d.get('issue') and f'({d['issue']})', d.get('pages') and f'{d['pages']}') if x))
    doi = d.get('DOI') or ''
    return f'> [!info] 论文信息\n> **citekey**：{ck}\n> **题名**：{d.get('title', '')}\n> **作者**：{creators_str(d.get('creators', []))}\n> **年份 / 来源**：{year_of(d)} / {pub} {vol}\n> **DOI**：{doi}\n> **Zotero**：[打开条目](zotero://select/library/items/{key})\n'

def lock_path(folder: Path, step: str) -> Path:
    return folder / f'.sync_{step}.lock'
_windows_locks = {}

def acquire(folder: Path, step: str, worker: str) -> bool:
    folder.mkdir(parents=True, exist_ok=True)
    p = lock_path(folder, step)
    if os.name == 'nt' or sys.platform == 'darwin':
        from library_sync import guarded_file, release_legacy_paper_lock
        for attempt in range(2):
            handle = guarded_file(p, writable=True, create=True, delete_on_close=True)
            try:
                stream = handle.__enter__()
            except (FileExistsError, PermissionError):
                if attempt == 0 and release_legacy_paper_lock(p, own_pid=os.getpid()):
                    continue
                return False
            try:
                payload = f'{worker} {dt.datetime.now().isoformat(timespec='seconds')}'.encode()
                if sys.platform == 'darwin':
                    from library_progress import process_identity
                    payload = json.dumps({'schema': 1, 'kind': 'library-sync-step-lock', 'worker': worker, 'owner': process_identity(os.getpid())}).encode('utf-8')
                stream.write(payload)
                stream.flush()
                _windows_locks[p] = (worker, handle)
            except BaseException:
                handle.__exit__(*sys.exc_info())
                raise
            return True
    for _ in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f'{worker} {dt.datetime.now().isoformat(timespec='seconds')}'.encode('utf-8'))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age_h = (time.time() - p.stat().st_mtime) / 3600
            except FileNotFoundError:
                continue
            if age_h <= STALE_LOCK_HOURS.get(step, 2.0):
                return False
            try:
                p.unlink()
            except OSError:
                return False
    return False

def release(folder: Path, step: str, worker: str) -> None:
    p = lock_path(folder, step)
    if os.name == 'nt' or sys.platform == 'darwin':
        entry = _windows_locks.get(p)
        if entry and entry[0] == worker:
            del _windows_locks[p]
            entry[1].__exit__(None, None, None)
        return
    try:
        if p.read_text(encoding='utf-8', errors='ignore').split(' ', 1)[0] == worker:
            p.unlink()
    except OSError:
        pass

def load_fails() -> dict:
    try:
        return json.loads(FAIL_MEMO.read_text(encoding='utf-8')) if FAIL_MEMO.is_file() else {}
    except (OSError, ValueError):
        return {}

def fail_count(fails: dict, ck: str, step: str) -> int:
    return int((fails.get(f'{ck}:{step}') or {}).get('count', 0))

def record_fail(ck: str, step: str, err: object) -> None:
    fails = load_fails()
    e = fails.get(f'{ck}:{step}') or {'count': 0}
    e.update({'count': int(e.get('count', 0)) + 1, 'last': str(err)[:300], 'time': dt.datetime.now().isoformat(timespec='seconds')})
    fails[f'{ck}:{step}'] = e
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = FAIL_MEMO.with_suffix(f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(fails, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(tmp, FAIL_MEMO)
    except OSError:
        pass

def load_glossary() -> list[tuple[str, str]]:
    if not GLOSSARY.is_file():
        return []
    rows = []
    for line in GLOSSARY.read_text(encoding='utf-8', errors='ignore').splitlines():
        if line.startswith('|') and (not re.match('^\\|\\s*-', line)) and ('英文' not in line):
            cells = [c.strip() for c in line.strip('|').split('|')]
            if len(cells) >= 2 and cells[0] and cells[1]:
                rows.append((cells[0], cells[1]))
    return rows

def glossary_for(text: str, rows: list[tuple[str, str]], cap: int=150) -> str:
    low = text.lower()
    hits = []
    for en, zh in rows:
        terms = [t.strip().lower() for t in re.split('/|,|\\(|\\)', en) if len(t.strip()) >= 4]
        if any((t in low for t in terms)):
            hits.append(f'{en} → {zh}')
        if len(hits) >= cap:
            break
    return '\n'.join(hits)

class BackendError(RuntimeError):
    pass

class Backend:

    def __init__(self, model: str | None, codex_effort: str, log, claude_effort: str='high'):
        self.model, self.codex_effort, self.log, self.claude_effort = (model, codex_effort, log, claude_effort)
        self.used_run: set[str] = set()
        self.used_paper: set[str] = set()
        self.codex_fail = 0
        if self.is_codex and CODEX_FLAG.is_file():
            log(f'!! codex flagged exhausted ({CODEX_FLAG.name}); this run uses {FALLBACK_MODEL}')
            self.model = FALLBACK_MODEL

    @property
    def is_codex(self) -> bool:
        return bool(self.model and self.model.startswith('codex/'))

    @property
    def is_claude(self) -> bool:
        return bool(self.model and self.model.startswith('claude/'))

    def _mark(self, m: str) -> None:
        self.used_run.add(m)
        self.used_paper.add(m)

    def ask(self, prompt: str) -> str:
        if self.is_claude:
            from claude_client import ClaudeError, ask as claude_ask
            try:
                text, _ = claude_ask(prompt, self.model.split('/', 1)[1] or 'claude-opus-4-6', self.claude_effort)
            except ClaudeError as e:
                raise BackendError(str(e)) from e
            self._mark(self.model)
            return text
        if self.is_codex:
            from codex_client import CodexError, CodexQuotaError, ask as codex_ask
            try:
                text, _ = codex_ask(prompt, self.model.split('/', 1)[1] or 'gpt-6-astra', self.codex_effort)
                self.codex_fail = 0
                self._mark(self.model)
                return text
            except CodexQuotaError as e:
                CODEX_FLAG.parent.mkdir(parents=True, exist_ok=True)
                CODEX_FLAG.write_text(f'{dt.datetime.now().isoformat(timespec='seconds')} {e}', encoding='utf-8')
                self.log(f'!! codex quota exhausted -> rest of this run uses {FALLBACK_MODEL}: {str(e)[:200]}')
                self.model = FALLBACK_MODEL
            except CodexError as e:
                self.codex_fail += 1
                self.log(f'!! codex error #{self.codex_fail}: {str(e)[:200]}')
                if self.codex_fail < 3:
                    raise
                self.log(f'!! codex failing repeatedly -> rest of this run uses {FALLBACK_MODEL}')
                self.model = FALLBACK_MODEL
        from glm_client import ask
        text, _ = ask(prompt, model=self.model)
        self._mark(self.model or 'zcode-default')
        return text

def select_backends(args, log):
    steps = set(getattr(args, 'steps', 'qc,zh').split(','))
    if 'md' in steps and getattr(args, 'pdf_mode', 'local') in ('hybrid', 'vision'):
        steps.add('qc')
    roles = tuple((role for role in ('qc', 'zh') if role in steps))
    if not roles:
        return (None, None)
    if args.api_config:
        from model_api import create_backend, validate_config
        config = validate_config(json.loads(args.api_config.read_text(encoding='utf-8')), require_credentials=True, required_roles=roles)
        backends = {role: create_backend(config[role], role, log) for role in roles}
        log('- API backends: ' + ', '.join((f'{role}={backends[role].model}' for role in roles)) + '; no provider fallback')
        return (backends.get('qc'), backends.get('zh'))
    legacy = Backend(args.model, args.codex_effort, log, args.claude_effort)
    return (legacy if 'qc' in roles else None, legacy if 'zh' in roles else None)

def backend_stop_kind(backend):
    identity = getattr(backend, 'cache_identity', None)
    if isinstance(identity, dict) and identity.get('provider') in {'glm', 'deepseek', 'tongji'}:
        return identity['provider']
    return 'codex' if backend.is_codex else 'claude' if backend.is_claude else 'glm'

def split_paragraphs(body: str, max_chars: int=3500) -> list[list[str]]:
    paras = [p.strip() for p in re.split('\\n\\s*\\n', body) if p.strip()]
    chunks, cur, n = ([], [], 0)
    for p in paras:
        if n + len(p) > max_chars and cur:
            chunks.append(cur)
            cur, n = ([], 0)
        cur.append(p)
        n += len(p)
    if cur:
        chunks.append(cur)
    return chunks
ENVELOPE_OPEN, ENVELOPE_CLOSE = ('⟦', '⟧')
ENVELOPE_LINE = re.compile('(?m)^[ \\t]*⟦[ \\t]*(\\d+)[ \\t]*⟧[ \\t]*')
BRACKET_LINE = re.compile('(?m)^[ \\t]*(?:\\[(\\d+)\\]|【(\\d+)】)[ \\t]*')
NUMERIC_LINE = re.compile('(?m)^[ \\t]*(\\d+)[.)][ \\t]+')

def translate_chunk(paras: list[str], glossary: str, be: Backend) -> list[str]:
    numbered = '\n\n'.join((f'{ENVELOPE_OPEN}{i + 1}{ENVELOPE_CLOSE}\n{p}' for i, p in enumerate(paras)))
    src = '日文' if len(KANA.findall(numbered)) >= 0.05 * max(1, len(numbered)) else '英文'
    prompt = f'你是物理海洋学与海洋地球物理领域的学术译者。把下面编号的{src}段落逐段译成简体中文，要求：\n1. 严格一一对应，输出与输入相同数量的段落，每段先单独一行给出同样的编号 {ENVELOPE_OPEN}n{ENVELOPE_CLOSE}，再换行给译文，不合并、不拆分、不省略；不要用 [n] 当编号（[n] 是文献原有的引用编号，只能按原样保留在译文正文里）；\n2. 图片链接 ![](...)、公式（$...$ / $$...$$）、表格结构、引用标记（如 (Smith et al., 2020)、[12]）原样保留；图注和表注要译成中文（Fig. 1 译作 图 1）；Markdown 标题保留井号；\n3. 术语按下列对照表翻译，表外术语按学界通行译法，首次出现可括注英文；\n4. 只输出译文，不加解释。\n\n术语表：\n' + (glossary or '（无）') + f'\n\n{src}段落：\n' + numbered

    def parse(text: str) -> list[str] | None:
        expected = list(range(1, len(paras) + 1))
        for regex in (ENVELOPE_LINE, BRACKET_LINE, NUMERIC_LINE):
            markers = list(regex.finditer(text))
            if not markers:
                continue
            numbers = [int(next((g for g in m.groups() if g))) for m in markers]
            if numbers != expected:
                return None
            blocks = []
            for k, marker in enumerate(markers):
                end = markers[k + 1].start() if k + 1 < len(markers) else len(text)
                blocks.append(text[marker.end():end].strip())
            return blocks if all(blocks) else None
        return None

    def parse_one(text: str) -> str:
        t = re.sub(f'(?m)^\\s*(?:{ENVELOPE_OPEN}1{ENVELOPE_CLOSE}|\\[1\\]|【1】|1[.)]\\s)\\s*', '', text.strip(), count=1).strip()
        return '' if len(t) < 400 and STALL_RE.search(t) else t
    raw_dir = CACHE / 'glm_raw'
    raw_dir.mkdir(parents=True, exist_ok=True)
    last_err, backend_errs = ('', 0)
    for attempt in range(3):
        p = prompt + (f'\n\n（上一次回复没有按编号 {ENVELOPE_OPEN}n{ENVELOPE_CLOSE} 逐段给出可解析的译文。附件/上文已经是全部待译文本，不要核对或读取任何文件，不要说稍后给出：现在就输出全部译文，从 {ENVELOPE_OPEN}1{ENVELOPE_CLOSE} 到 {ENVELOPE_OPEN}{len(paras)}{ENVELOPE_CLOSE} 每段一行编号，一段不落；[n]、(n) 这类文献原有编号只出现在译文正文里。）' if attempt else '')
        try:
            text = be.ask(p)
        except Exception as e:
            if getattr(e, 'stop_workflow', False):
                raise
            last_err = f'backend error (attempt {attempt + 1}): {str(e)[:200]}'
            backend_errs += 1
            continue
        (raw_dir / f'{time.time_ns()}_{os.getpid()}_{attempt}.txt').write_text(text, encoding='utf-8')
        res = parse(text)
        src_len = sum((len(x) for x in paras))
        if res and (not (len(text) < 400 and STALL_RE.search(text))):
            return res
        last_err = f'translation missing paragraphs or unparseable envelopes (attempt {attempt + 1}, {len(text)} chars for {src_len} source chars)'
    if backend_errs >= 3:
        be.log(f'!! chunk of {len(paras)} paragraphs refused 3x by the backend ({last_err[:120]}); falling back to per-paragraph')
        head = prompt.split(f'{src}段落：')[0] + f'{src}段落：\n{ENVELOPE_OPEN}1{ENVELOPE_CLOSE}\n'
        out = []
        for p in paras:
            if p.startswith('![') or p.startswith('<table') or p.startswith('$$') or (len(p) < 20):
                out.append(p)
                continue
            try:
                one = be.ask(head + p)
                r1 = parse_one(one)
                out.append(r1 if r1 else '*（此段模型拒绝翻译，见上方原文）*')
            except Exception as e:
                be.log(f'   paragraph kept in English ({str(e)[:80]})')
                out.append('*（此段模型拒绝翻译，见上方原文）*')
        return out
    raise RuntimeError(last_err)
from library_qa import STALL as STALL_RE
IMG_LINK = re.compile('!\\[[^\\]]*\\]\\([^)]+\\)')
REF_HEADING = re.compile('^#{1,6}\\s*\\**\\s*(references?( and notes| cited)?|reference list|bibliography|literature cited|works cited|notes and references|参\\s*考\\s*文\\s*献|引\\s*用\\s*文\\s*献)\\s*\\**\\s*$', re.I | re.M)
NEXT_HEADING = re.compile('(?m)^#{1,6}\\s+\\S')
REF_LIKE = re.compile('references?|reference list|bibliography|literature cited|works cited|参\\s*考\\s*文\\s*献|引\\s*用\\s*文\\s*献|^#+\\s*notes\\s*$|further reading', re.I)

def split_reference_block(en_body: str) -> list[tuple[str, bool]]:
    m = REF_HEADING.search(en_body)
    if not m:
        return [(en_body, True)]
    segs = [(en_body[:m.start()], True)]
    pos = m.end()
    while True:
        nxt = NEXT_HEADING.search(en_body, pos)
        if not nxt:
            segs.append((en_body[m.start():], False))
            return segs
        line = en_body[nxt.start():en_body.find('\n', nxt.start()) if en_body.find('\n', nxt.start()) > 0 else len(en_body)]
        if REF_LIKE.search(line):
            pos = nxt.end()
            continue
        segs.append((en_body[m.start():nxt.start()], False))
        segs.append((en_body[nxt.start():], True))
        return segs

def failed_request_location(error, source_text, source_path, role):
    anchor = getattr(error, 'request_anchor', '')
    if not isinstance(anchor, str) or not anchor.strip():
        return ''
    pos = source_text.find(anchor)
    if pos < 0 or source_text.find(anchor, pos + 1) >= 0:
        return ''
    line = source_text.count('\n', 0, pos) + 1
    original = source_text.splitlines()[line - 1]
    digest = hashlib.sha256(original.encode('utf-8')).hexdigest()
    return f'!! request_location {role} {line} {digest} {source_path.name}'

def build_zh(en_body: str, d: dict, ck: str, key: str, be: Backend, glossary_rows, *, parallel: int | None=None, chunk_cache: Path | bool | None=None) -> str:
    from concurrent.futures import ThreadPoolExecutor
    from glm_concurrency import positive_int, translate_cached
    workers = positive_int(parallel if parallel is not None else os.environ.get('ZH_PARALLEL') or 1, 'ZH_PARALLEL')
    if getattr(be, 'is_codex', False) or getattr(be, 'is_claude', False):
        workers = 1
    cache_dir = None if chunk_cache is False else Path(chunk_cache) if chunk_cache is not None else CACHE / 'zh_chunks'
    import threading
    lock = threading.Lock()
    remaining = 4

    def run_chunk(paras, depth=0):
        nonlocal remaining
        from glm_concurrency import atomic_json, _digest
        glossary = glossary_for('\n'.join(paras), glossary_rows)
        identity = getattr(be, 'cache_identity', None)
        marker = cache_dir / ('split-' + _digest(['zh-split-v1', identity, glossary, paras]) + '.json') if identity and cache_dir is not None else None
        if not (marker and depth < 3 and (len(paras) > 1) and marker.is_file()):
            try:
                return translate_cached(paras, glossary, be, translate_chunk, cache_dir, split_recovery=len(paras) > 1 and depth < 3)
            except Exception as exc:
                exc.request_anchor = paras[0]
                code = getattr(exc, 'code', '')
                recoverable = str(exc).startswith('translation missing paragraphs or unparseable envelopes') or code == 'empty_content' or (code == 'incomplete_completion' and getattr(exc, 'finish_reason', None) == 'length')
                with lock:
                    if not recoverable or depth >= 3 or len(paras) < 2 or (not remaining):
                        raise
                    remaining -= 1
                if marker:
                    atomic_json(marker, {'schema': 1, 'reason': code or 'paragraph_count'})
        mid = len(paras) // 2
        be.log(f'  zh: 分块未对齐或响应不完整，仅拆分本块重试（{mid} + {len(paras) - mid} 段）')
        return run_chunk(paras[:mid], depth + 1) + run_chunk(paras[mid:], depth + 1)

    def passthrough_panel(paragraph):
        return label_image_paragraph(paragraph) or library_qa.bare_panel_labels(paragraph)

    def emit(groups):
        keeps = [[p for p in group if not passthrough_panel(p)] for group in groups]
        todo = [keep for keep in keeps if keep]
        if workers > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as pool:
                answers = list(pool.map(run_chunk, todo))
        else:
            answers = [run_chunk(keep) for keep in todo]
        pairs, pos = ([], 0)
        for group, keep in zip(groups, keeps):
            if not keep:
                pairs.extend(((p, None) for p in group))
                continue
            zh = answers[pos]
            pos += 1
            k = 0
            for p in group:
                if passthrough_panel(p):
                    pairs.append((p, None))
                else:
                    pairs.append((p, zh[k]))
                    k += 1
        return pairs
    out = [f'# {d.get('title', ck)}', '', info_callout(d, ck, key), '']
    for seg, translate in split_reference_block(en_body):
        if not translate:
            if seg.strip():
                out += ['', seg.strip(), '']
            continue
        seg = re.sub('(?m)^(!\\[[^\\n]*\\)[ \\t]*)\\n(?=\\S)', '\\1\\n\\n', seg)
        for en, zh in emit(split_paragraphs(seg)):
            if en.startswith('#'):
                zh = fix_latex_spacing.fix_text(zh)[0]
                out += [zh if zh.startswith('#') else '#' + zh.lstrip('#'), '']
                continue
            if en.startswith('!['):
                out += [en, '']
                continue
            if en.startswith('$$') and en.rstrip().endswith('$$'):
                out += [en, '']
                continue
            if zh is None:
                out += [en, '']
                continue
            zh = fix_latex_spacing.fix_text(zh)[0]
            lost = [m for m in IMG_LINK.findall(en) if m not in zh]
            if lost:
                zh = zh.rstrip() + '\n\n' + '\n\n'.join(lost)
            q = '\n'.join(('> ' + l for l in en.splitlines()))
            out += ['> [!quote]- en', q, '', zh, '']
    return '\n'.join(out)
REPAIRABLE_QA_CODES = frozenset({'quote_source', 'translation_marker', 'structure_coverage', 'image_coverage', 'translation_empty', 'quote_coverage', 'translation_orphan'})
TRANSLATION_QA_CODES = REPAIRABLE_QA_CODES | frozenset({'zh_preamble', 'quote_format', 'translation_placeholder', 'references_changed', 'formula_mismatch', 'formula_unbalanced'})
CAPTION_SPLIT = re.compile('(?m)^(!\\[[^\\n]*\\)[ \\t]*)\\n(?=\\S)')
QA_MARKER = re.compile('^\\s*(?:#{1,6}\\s*)?(\\[\\d+\\]|【\\d+】|\\d+\\)|\\d+\\.(?!\\d))(?:[ \\t]*(.*))?$')
QA_SOURCE_BUDGET = re.compile('(?m)^[ \\t]*(?:#{1,6}[ \\t]*)?(\\[\\d+\\]|【\\d+】|\\d+\\)|\\d+\\.(?!\\d))')

def lock_owned(folder: Path, step: str, worker: str) -> bool:
    p = lock_path(folder, step)
    if os.name == 'nt' or sys.platform == 'darwin':
        entry = _windows_locks.get(p)
        return bool(entry and entry[0] == worker)
    try:
        return p.read_text(encoding='utf-8', errors='ignore').split(' ', 1)[0] == worker
    except OSError:
        return False

def zh_recheck(folder: Path, ck: str, full_name: str) -> list[str]:
    if not (folder / f'{ck}_ZH.md').is_file() or not (folder / full_name).is_file():
        return []
    result = library_qa.validate_paper(folder, ck, f'{ck}.pdf', require_qc=False, require_translation=True)
    return sorted({e['code'] for e in result['errors']} & REPAIRABLE_QA_CODES)

def _repair_norm(text: str) -> str:
    return re.sub('\\s+', '', text).replace('◦', '°')

def _short(text: str, n: int=40) -> str:
    return re.sub('\\s+', ' ', text)[:n]

def _strip_leaked_envelope(translation: str, src_para: str, chunk_position: int) -> str | None:
    lines = translation.splitlines()
    if not lines or not chunk_position:
        return None
    standalone = re.sub('^\\s*#{1,6}\\s*', '', lines[0]).strip()
    match = re.fullmatch('(?:\\[(\\d+)\\]|【(\\d+)】)', standalone)
    if not match or int(next((x for x in match.groups() if x))) != chunk_position:
        return None
    remaining = '\n'.join(lines[1:]).strip()
    if not remaining:
        return None
    source_budget = Counter((m.group(1) for m in QA_SOURCE_BUDGET.finditer(src_para)))
    actual_budget = Counter((m.group(1) for m in QA_SOURCE_BUDGET.finditer(remaining)))
    if actual_budget != source_budget:
        return None
    return remaining

def _drop_surplus_images(translation: str, src_para: str) -> str:
    src_count = Counter((library_qa._image_key(x) for x in library_qa._images(src_para)))
    lines = translation.splitlines()
    while lines:
        current = Counter((library_qa._image_key(x) for x in library_qa._images('\n'.join(lines))))
        surplus = [k for k, n in current.items() if src_count.get(k, 0) >= 1 and n > src_count[k]]
        last_images = library_qa._images(lines[-1]) if library_qa.image_only_line(lines[-1]) else []
        if not surplus or not last_images or library_qa._image_key(last_images[0]) != surplus[0]:
            break
        lines.pop()
    return '\n'.join(lines).rstrip()

def _repair_zh_alignment(en_body: str, zh_body: str) -> tuple[str, list[str], list[str]]:
    repairs, reasons = ([], [])
    src_norm: dict[str, list[str]] = defaultdict(list)
    ordered_src: list[str] = []
    chunk_pos: dict[int, int] = {}
    for seg, translate in split_reference_block(en_body):
        if not translate:
            continue
        seg = CAPTION_SPLIT.sub('\\1\\n\\n', seg)
        for group in split_paragraphs(seg):
            for idx, p in enumerate(group, 1):
                src_norm[_repair_norm(p)].append(p)
                ordered_src.append(p)
                chunk_pos[len(ordered_src) - 1] = idx
    src_index = {p: i for i, p in enumerate(ordered_src)}
    source_headings = [p for p in ordered_src if p.startswith('#')]
    heading_position = 0
    label_index = {_repair_norm(p): i for i, p in enumerate(ordered_src) if label_image_paragraph(p)}
    paras = [p for p in (x.strip() for x in re.split('\\n\\s*\\n', zh_body)) if p]
    out: list[str] = []
    covered_after: dict[int, int] = {}
    start = 0
    if paras and paras[0].splitlines()[0].startswith('# '):
        start = 2 if len(paras) > 1 and paras[1].startswith('> [!info]') else 1
    out.extend(paras[:start])
    i, in_refs = (start, False)
    while i < len(paras):
        p = paras[i]
        first = p.splitlines()[0]
        if REF_HEADING.match(first):
            in_refs = True
        elif in_refs and NEXT_HEADING.match(first) and (not REF_LIKE.search(first)):
            in_refs = False
        if in_refs or first != '> [!quote]- en':
            if not in_refs and p.startswith('#') and (heading_position < len(source_headings)):
                source_heading = source_headings[heading_position]
                stripped = _strip_leaked_envelope(p, source_heading, chunk_pos[src_index[source_heading]])
                if stripped is not None:
                    p = stripped
                    repairs.append('stripped leaked heading envelope')
                heading_position += 1
            norm = _repair_norm(p)
            if not in_refs and norm in label_index:
                covered_after[label_index[norm]] = len(out) + 1
            out.append(p)
            i += 1
            continue
        lines = p.splitlines()[1:]
        en = '\n'.join((re.sub('^> ?', '', l) for l in lines)).strip()
        cands = src_norm.get(_repair_norm(en), [])
        src = cands[0] if cands and len(set(cands)) == 1 else None
        if src is None:
            reasons.append(f'quote not uniquely aligned to a source paragraph ({_short(en)})')
        j, zh_parts, took_prose = (i + 1, [], False)
        if src is not None:
            source_images = set((library_qa._image_key(x) for x in library_qa._images(src)))
            while j < len(paras) and (not paras[j].startswith('>')):
                nxt = paras[j]
                images = [library_qa._image_key(x) for x in library_qa._images(nxt)]
                if library_qa._kind(nxt) == 'quote' and (not took_prose):
                    zh_parts.append(nxt)
                    took_prose = True
                    j += 1
                    continue
                if images and all((t in source_images for t in images)) and (library_qa.image_only_paragraph(nxt) or not zh_parts):
                    zh_parts.append(nxt)
                    j += 1
                    continue
                break
        if src is not None and label_image_paragraph(src):
            panel_translation = '\n\n'.join(zh_parts)
            panel_translation = _strip_leaked_envelope(panel_translation, src, chunk_pos.get(src_index[src], 0)) or panel_translation
            panel_lines = [line.strip() for line in panel_translation.splitlines() if line.strip()]
            if any((not library_qa.image_only_line(line) and (not library_qa.LABEL_LINE.fullmatch(line)) for line in panel_lines)):
                reasons.append(f'label+image unit has translated prose; kept as is ({_short(src)})')
                out.append(p)
                i += 1
                continue
            out.append(src)
            repairs.append(f'restored label+image unit from source ({_short(src)})')
            covered_after[src_index[src]] = len(out)
            i = j
            continue
        if src is not None and src != en:
            out.append('> [!quote]- en\n' + '\n'.join(('> ' + l for l in src.splitlines())))
            repairs.append(f'restored EN quote text from source ({_short(src)})')
        else:
            out.append(p)
        if zh_parts and src is not None:
            text = '\n\n'.join(zh_parts)
            if library_qa.LABEL_LINE.fullmatch(src.strip()):
                label_only = re.sub('(?m)^\\s*(?:\\[\\d+\\]|【\\d+】)\\s*$', '', text).strip()
                if label_only == src.strip():
                    text = src
                    zh_parts = [src]
                    repairs.append('restored standalone panel label')
            stripped = _strip_leaked_envelope(text, src, chunk_pos.get(src_index[src], 0))
            if stripped is not None:
                text, zh_parts = (stripped, [stripped])
                repairs.append(f'stripped leaked envelope marker ({_short(src)})')
            trimmed = _drop_surplus_images(text, src)
            if trimmed != text:
                zh_parts = [trimmed]
                repairs.append(f'removed surplus image copy ({_short(src)})')
        out.extend(zh_parts)
        if src is not None:
            covered_after[src_index[src]] = len(out)
        i = max(j, i + 1)
    out_norm = {_repair_norm(x) for x in out}
    insertions: dict[int, list[str]] = defaultdict(list)
    for k, para in enumerate(ordered_src):
        if not label_image_paragraph(para) or _repair_norm(para) in out_norm:
            continue
        prev = next((a for a in range(k - 1, -1, -1) if a in covered_after), None)
        nxt = next((b for b in range(k + 1, len(ordered_src)) if b in covered_after), None)
        if prev is None or nxt is None or any((a in covered_after for a in range(prev + 1, nxt))):
            reasons.append(f'missing label+image unit has no unique insertion point ({_short(para)})')
            continue
        insertions[covered_after[prev]].append(para)
        repairs.append(f'restored missing label+image unit from source ({_short(para)})')
    for pos in sorted(insertions):
        for para in reversed(insertions[pos]):
            out.insert(pos, para)
    return ('\n\n'.join(out) + '\n', repairs, reasons)

def _repair_translation_units(en_body, zh_body, title, backend_factory, glossary_rows):
    from glm_concurrency import translate_cached
    actual = library_qa._actual_units(zh_body, title, [], 'candidate')
    if any((unit['kind'] == 'orphan' for unit in actual)):
        raise ValueError('Unassociated translated prose requires review')
    quotes = defaultdict(list)
    headings = iter((unit for unit in actual if unit['kind'] == 'heading'))
    for unit in actual:
        if unit['kind'] == 'quote':
            quotes[_repair_norm(unit['text'])].append(unit['translation'])
    preamble = library_qa._paragraphs(zh_body)[:2]
    output = list(preamble)
    regenerated = 0
    for unit in library_qa._expected_units(en_body):
        kind, source = (unit['kind'], unit['text'])
        if kind not in ('quote', 'heading'):
            output.append(source)
            continue
        if kind == 'heading':
            old = next(headings, {}).get('text', '')
        else:
            available = quotes[_repair_norm(source)]
            old = available.pop(0) if available else ''
        errors = []
        library_qa._translation_checks(old, source, errors, [], 'candidate', 1)
        source_images = Counter(map(library_qa._image_key, library_qa._images(source)))
        old_images = Counter(map(library_qa._image_key, library_qa._images(old)))
        if errors or source_images != old_images:
            backend = backend_factory()
            glossary = glossary_for(source, glossary_rows)
            old = translate_cached([source], glossary, backend, translate_chunk, CACHE / 'zh_chunks')[0]
            old = fix_latex_spacing.fix_text(old)[0]
            regenerated += 1
        if kind == 'heading':
            output.append(old if old.startswith('#') else '# ' + old)
        else:
            output.append('> [!quote]- en\n' + '\n'.join(('> ' + line for line in source.splitlines())))
            output.append(old)
    return ('\n\n'.join(output) + '\n', regenerated)

def repair_zh(folder: Path, ck: str, full_name: str, codes, worker: str, backend_factory=None, glossary_rows=()) -> tuple[bool, str]:
    src, zh_path = (folder / full_name, folder / f'{ck}_ZH.md')
    zh_text = zh_path.read_text(encoding='utf-8', errors='ignore')
    en_digest, zh_digest = (sha256(src), sha256(zh_path))
    _, _, en_body = front_matter(src.read_text(encoding='utf-8', errors='ignore'))
    _, zh_fm_raw, zh_body = front_matter(zh_text)
    if not zh_fm_raw.strip():
        return (False, 'ZH has no front matter; refusing to rewrite it')
    if not zh_body.strip():
        return (False, 'ZH body is empty')
    new_body, repairs, reasons = _repair_zh_alignment(en_body, zh_body)
    if any((reason.startswith('quote not uniquely aligned') for reason in reasons)):
        return (False, 'unknown English quote difference; existing bytes retained')
    if not repairs and backend_factory is None:
        return (False, 'no understood repair for: ' + '; '.join(dict.fromkeys(reasons))[:300])
    candidate = zh_text[:len(zh_text) - len(zh_body)] + new_body
    preview_base = CACHE / 'zh_repair_preview'
    preview_base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=preview_base) as temporary:
        preview = Path(temporary) / ck
        shutil.copytree(folder, preview, ignore=shutil.ignore_patterns('.sync_*.lock'))
        (preview / zh_path.name).write_text(candidate, encoding='utf-8')
        result = library_qa.validate_paper(preview, ck, f'{ck}.pdf', require_qc=True, require_translation=True)
        remaining = sorted({e['code'] for e in result['errors']})
        if remaining and set(remaining) <= REPAIRABLE_QA_CODES and (backend_factory is not None):
            title = library_qa._front_matter(zh_text)[0].get('title', '')
            new_body, regenerated = _repair_translation_units(en_body, new_body, title, backend_factory, glossary_rows)
            candidate = zh_text[:len(zh_text) - len(zh_body)] + new_body
            (preview / zh_path.name).write_text(candidate, encoding='utf-8')
            result = library_qa.validate_paper(preview, ck, f'{ck}.pdf', require_qc=True, require_translation=True)
            remaining = sorted({e['code'] for e in result['errors']})
            repairs.append(f'retranslated {regenerated} invalid units')
    if remaining:
        return (False, f'repaired text still fails translation QA ({','.join(remaining)}); existing bytes kept')
    if sha256(src) != en_digest or sha256(zh_path) != zh_digest or (not lock_owned(folder, 'zh', worker)):
        return (False, 'EN/ZH changed during repair or lock lost; nothing published, retried next run')
    base = CACHE / 'zh_repair_backups' / ck / f'{dt.datetime.now():%Y%m%d_%H%M%S}_{zh_digest[:16]}'
    n = 0
    while (base / zh_path.name).exists():
        n += 1
        base = base.with_name(base.name + f'.{n}')
    try:
        base.mkdir(parents=True, exist_ok=False)
        shutil.copy2(zh_path, base / zh_path.name)
        (base / 'meta.json').write_text(json.dumps({'citekey': ck, 'worker': worker, 'time': dt.datetime.now().isoformat(timespec='seconds'), 'preimage_sha256': zh_digest, 'source_sha256': en_digest, 'repaired_sha256': hashlib.sha256(candidate.encode('utf-8')).hexdigest(), 'repairs': repairs, 'qa_codes_before': sorted(codes)}, ensure_ascii=False, indent=1), encoding='utf-8')
    except OSError as e:
        return (False, f'backup under {CACHE / 'zh_repair_backups'} failed ({e}); nothing published')
    if sha256(src) != en_digest or sha256(zh_path) != zh_digest or (not lock_owned(folder, 'zh', worker)):
        return (False, 'EN/ZH changed while backing up; nothing published')
    tmp = zh_path.with_name(f'.{zh_path.name}.{os.getpid()}.tmp')
    try:
        with tmp.open('w', encoding='utf-8', newline='\n') as stream:
            stream.write(candidate)
            stream.flush()
            os.fsync(stream.fileno())
        if sha256(src) != en_digest or sha256(zh_path) != zh_digest:
            return (False, 'EN/ZH changed before publication; existing bytes kept')
        os.replace(tmp, zh_path)
    finally:
        tmp.unlink(missing_ok=True)
    return (True, '; '.join(repairs))

def write_new_fulltext(target, text):
    with tempfile.NamedTemporaryFile('w', encoding='utf8', newline='\n', dir=target.parent, prefix='.parse-', suffix='.tmp', delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        if os.name == 'nt':
            os.rename(staged, target)
        else:
            os.link(staged, target)
    finally:
        staged.unlink(missing_ok=True)

def pause_boundary(apply, log):
    request = os.environ.get('LIBRARY_SYNC_PAUSE_FILE')
    if apply and request and Path(request).is_file():
        log('PAUSED: current step finished; no new step started')
        return True
    return False

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--collections', default='', help="comma-separated collection names or paths, e.g. 'SWOT,温盐阶梯,Eddy/0次表层涡旋' (sub-collections included; items are processed in this order); empty = whole library")
    ap.add_argument('--only', default='', help='single citekey')
    ap.add_argument('--only-list', default='', help='file of citekeys (one per line, # and blank lines ignored); restricts the run to them, like --only for many')
    ap.add_argument('--priority-list', default='', help='file of citekeys the qc step handles before the rest of its scope (same format as --only-list)')
    ap.add_argument('--steps', default='folders,md,qc,zh,note,indexes', help='user decision 2026-09-17: every new full text is proof-read (qc) before it is translated')
    ap.add_argument('--model', default='bigmodel/glm-5.3-flash', help="translation backend: zcode model (user decision 2026-09-10: glm-5.3-flash), 'codex/<model>' for the Codex CLI, or 'default' = zcode's configured main model")
    ap.add_argument('--api-config', type=Path, help='public GLM/DeepSeek per-role configuration; keys remain DPAPI-encrypted')
    ap.add_argument('--codex-effort', default='medium', help='reasoning effort for codex/<model> (translation does not need xhigh)')
    ap.add_argument('--claude-effort', default='high', help='effort for claude/<model> (Claude Code CLI: low, medium, high, xhigh, max)')
    ap.add_argument('--retry-failed', action='store_true', help='also take items that failed MAX_FAILS times (the fail memo is still updated); for a one-off retry with --only/--only-list')
    ap.add_argument('--pdf-mode', choices=('local', 'hybrid', 'vision'), default='local')
    ap.add_argument('--fresh-source', action='store_true', help='ignore historical pre-parsed exports for explicitly replaced source PDFs')
    ap.add_argument('--worker-id', default=f'w{os.getpid()}', help='name written into per-item lock files')
    ap.add_argument('--require-qc', action='store_true', default=True, help='translate only full texts that carry the `qc:` marker (default since 2026-09-17; a paper proof-read in this run is translated right after)')
    ap.add_argument('--no-require-qc', dest='require_qc', action='store_false', help='translate full texts that were never proof-read (old behaviour)')
    ap.add_argument('--snapshot-max-age', type=int, default=0, help='minutes; reuse reports/_cache/zotero_snapshot.json when younger than this instead of reading the API (0 = always read the API)')
    ap.add_argument('--snapshot', type=Path, help='explicit verified snapshot for this job; no API fallback or shared-cache overwrite')
    add_common_args(ap)
    a = ap.parse_args()
    steps = set(a.steps.split(','))
    if a.model == 'default':
        a.model = None
    only_list = None
    if a.only_list:
        only_list = {x.strip() for x in Path(a.only_list).read_text(encoding='utf-8').splitlines() if x.strip() and (not x.lstrip().startswith('#'))}
    if a.only or only_list is not None or a.collections:
        steps.discard('indexes')
    priority = set()
    if a.priority_list:
        priority = {x.strip() for x in Path(a.priority_list).read_text(encoding='utf-8').splitlines() if x.strip() and (not x.lstrip().startswith('#'))}
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S')
    log: list[str] = []
    L = lambda s: (log.append(s), print(s, flush=True))
    if pause_boundary(a.apply, L):
        return 75
    if a.snapshot:
        snap = json.loads(a.snapshot.read_text(encoding='utf-8'))
        if not isinstance(snap.get('items'), list) or not isinstance(snap.get('collections'), list):
            raise ValueError('invalid explicit Zotero snapshot')
        reg, atts, cols = _index_zotero(snap['items'], snap['collections'])
        L(f'- Explicit verified snapshot: {a.snapshot.name} ({snap.get('time')})')
    else:
        reg, atts, cols = load_zotero(L, a.snapshot_max_age)
    wanted, root_rank = (None, {})
    if a.collections:
        names = [n.strip() for n in a.collections.split(',') if n.strip()]
        root_rank = {}
        for k, c in cols.items():
            path = col_path(cols, k)
            for i, n in enumerate(names):
                if ('/' in n and path == n or ('/' not in n and c['name'] == n and (not c.get('parentCollection')))) and k not in root_rank:
                    root_rank[k] = i
        wanted = set(root_rank)
        changed = True
        while changed:
            changed = False
            for k, c in cols.items():
                p = c.get('parentCollection')
                if p in wanted and k not in wanted:
                    wanted.add(k)
                    root_rank[k] = root_rank[p]
                    changed = True
    targets = []
    for key, d in reg.items():
        ck = d.get('citationKey') or ''
        if not ck or d.get('deleted'):
            continue
        if a.only and ck != a.only:
            continue
        if only_list is not None and ck not in only_list:
            continue
        if wanted is not None and (not set(d.get('collections', [])) & wanted):
            continue
        rank = min((root_rank.get(c, 99) for c in d.get('collections', [])), default=99)
        targets.append((rank, key, d))
    targets.sort(key=lambda t: (t[0], t[2].get('citationKey', '')))
    rank_of = {k: r for r, k, _ in targets}
    targets = [(k, d) for _, k, d in targets]
    L(f'# sync {stamp}  mode={('APPLY' if a.apply else 'DRY-RUN')}  targets={len(targets)}  steps={sorted(steps)}  worker={a.worker_id}  model={('API profiles (see per-role backends)' if a.api_config else a.model or 'default')}' + (f'  only-list={Path(a.only_list).name} ({len(only_list)})' if only_list is not None else ''))
    folders = scan_library() if 'folders' in steps else {}
    storage = zotero_data_dir() / 'storage'
    glossary_rows = load_glossary() if 'zh' in steps else []
    skip_zh = {l.strip() for l in NO_TRANSLATE_LIST.read_text(encoding='utf-8').splitlines() if l.strip() and (not l.startswith('#'))} if 'zh' in steps and NO_TRANSLATE_LIST.is_file() else set()
    fails = load_fails() if steps.intersection({'md', 'qc', 'zh'}) else {}
    stats = defaultdict(int)
    todo_md, todo_zh, todo_note, todo_qc, renames = ([], [], [], [], [])
    todo_zh_repair: list[tuple] = []
    qc_after_md, zh_after_qc, md_done, qc_done = ({}, {}, [], [])
    skipped_fail = 0
    status_rows = []
    for key, d in targets:
        ck = d['citationKey']
        tags = {t['tag'] for t in d.get('tags', [])}
        folder = LIB / 'papers' / ck
        lang_zh = chinese_full_text(d, folder, ck)
        old = folders.get(key)
        if 'folders' in steps and old and (old != folder):
            renames.append((old, folder))
            if a.apply:
                if any(old.glob('.sync_*.lock')):
                    L(f'!! rename postponed {old.name} -> {ck}: a worker is busy in that folder')
                elif folder.exists():
                    L(f'!! cannot rename {old.name} -> {ck}: target exists')
                else:
                    try:
                        shutil.move(str(old), str(folder))
                        for f in folder.glob(f'{old.name}*.md'):
                            f.rename(folder / f.name.replace(old.name, ck, 1))
                        for f in folder.glob('*.md'):
                            t = f.read_text(encoding='utf-8')
                            t2 = t.replace(f'citekey: {old.name}', f'citekey: {ck}').replace(old.name + '_', ck + '_')
                            if t2 != t:
                                f.write_text(t2, encoding='utf-8')
                        folders[key] = folder
                    except OSError as e:
                        L(f'!! rename failed {old.name} -> {ck}: {e}')
        full_name = f'{ck}_MD.md' if lang_zh else f'{ck}_EN.md'
        has = paper_files_present(folder, ck, lang_zh)
        pdf = primary_pdf(key, ck, atts, storage=storage)
        qc_ok = True
        if ('qc' in steps or ('zh' in steps and a.require_qc)) and has['_FULL']:
            ffm, _, _ = front_matter((folder / full_name).read_text(encoding='utf-8', errors='ignore'))
            qc_ok = bool(ffm.get('qc'))
            if 'qc' in steps and (not qc_ok) and ('no-qc' not in tags):
                if fail_count(fails, ck, 'qc') >= MAX_FAILS and (not a.retry_failed):
                    skipped_fail += 1
                else:
                    todo_qc.append((key, d, full_name))
        if 'md' in steps and (not has['_FULL']) and ('no-md' not in tags) and ('no-pdf' not in tags) and pdf:
            if fail_count(fails, ck, 'md') >= MAX_FAILS and (not a.retry_failed):
                skipped_fail += 1
            else:
                todo_md.append((key, d, pdf, full_name))
                if 'qc' in steps and 'no-qc' not in tags and (fail_count(fails, ck, 'qc') < MAX_FAILS or a.retry_failed):
                    qc_after_md[key] = (key, d, full_name)
        zh_wanted = 'zh' in steps and (not lang_zh) and (not has['_ZH']) and ('no-translate' not in tags) and (ck not in skip_zh) and (has['_FULL'] or (key, d, pdf, full_name) in todo_md)
        if zh_wanted and fail_count(fails, ck, 'zh') >= MAX_FAILS and (not a.retry_failed):
            skipped_fail += 1
        elif zh_wanted and 'qc' in steps and a.require_qc and (not has['_FULL'] or not qc_ok) and ('no-qc' not in tags):
            zh_after_qc[key] = (key, d, full_name)
        elif zh_wanted and (qc_ok or not a.require_qc):
            todo_zh.append((key, d, full_name))
        if 'zh' in steps and (not lang_zh) and has['_ZH'] and has['_FULL'] and ('no-translate' not in tags) and (ck not in skip_zh):
            repair_codes = zh_recheck(folder, ck, full_name)
            if repair_codes:
                todo_zh_repair.append((key, d, full_name, repair_codes))
        if 'note' in steps and (not has['_Note']):
            todo_note.append((key, d))
        status_rows.append({'citekey': ck, 'zotero_key': key, 'pdf': bool(pdf), 'full': has['_FULL'], 'zh': has['_ZH'], 'note': has['_Note'], 'lang': 'zh' if lang_zh else 'en', 'collections': '; '.join((col_path(cols, c) for c in d.get('collections', []))), 'tags': '; '.join(sorted(tags))})
    if priority and todo_qc:
        todo_qc.sort(key=lambda t: t[1].get('citationKey') not in priority)
    if todo_md:
        todo_md.sort(key=lambda t: (rank_of.get(t[0], 99), t[1]['citationKey']))

    def _en_size(t):
        f = LIB / 'papers' / t[1]['citationKey'] / t[2]
        return f.stat().st_size if f.is_file() else 0
    todo_zh.sort(key=lambda t: (_en_size(t) > 400000, rank_of.get(t[0], 99), t[1]['citationKey']))
    L(f'- 文件夹改名：{len(renames)}' + (f'（例：{renames[0][0].name} → {renames[0][1].name}）' if renames else ''))
    L(f'- 待生成全文 md（PDF / {a.pdf_mode}）：{len(todo_md)}；待质检 QC：{len(todo_qc)}（其中全文生成后再质检：{len(qc_after_md)}）；待翻译 ZH：{len(todo_zh)}（质检通过后再翻译：{len(zh_after_qc)}）；待本地修复 ZH：{len(todo_zh_repair)}；待建 Note：{len(todo_note)}；因多次失败跳过：{skipped_fail}；本地不翻译名单：{len(skip_zh)}')
    for key, d, pdf, full_name in todo_md[:15]:
        L(f'  md: {full_name}  <- {pdf.name}')
    for key, d, full_name in todo_zh[:15]:
        L(f'  zh: {d['citationKey']}_ZH.md')
    for key, d, full_name, codes in todo_zh_repair[:15]:
        L(f'  zh repair: {d['citationKey']}_ZH.md  ({','.join(codes)})')
    for key, d, full_name in todo_qc[:15]:
        L(f'  qc: {full_name}' + ('  (priority)' if d.get('citationKey') in priority else ''))
    generated, locked, consec, aborted = (0, 0, 0, '')
    qc_be = be = None
    if a.apply and (a.pdf_mode != 'local' and todo_md and ('md' in steps) or ('zh' in steps and (todo_zh or zh_after_qc)) or ('qc' in steps and (todo_qc or qc_after_md))):
        qc_be, be = select_backends(a, L)
    if a.apply:
        for key, d in todo_note:
            if pause_boundary(a.apply, L):
                return 75
            ck = d['citationKey']
            folder = LIB / 'papers' / ck
            folder.mkdir(parents=True, exist_ok=True)
            if (folder / f'{ck}_Note.md').is_file():
                continue
            fm = yaml_block({'citekey': ck, 'zotero_key': key, 'doi': d.get('DOI') or '', 'title': d.get('title') or '', 'year': year_of(d), 'tags': ['paper'], 'created': dt.date.today().isoformat()})
            (folder / f'{ck}_Note.md').write_text(fm + f'\n# {ck}\n\n' + info_callout(d, ck, key) + '\n## 要点\n\n\n## 问题与想法\n\n\n## 关联文献\n\n', encoding='utf-8')
            stats['note'] += 1
        from library_pdf import parse as parse_pages, PausePDF
        for key, d, pdf, full_name in todo_md:
            if pause_boundary(a.apply, L):
                return 75
            if a.limit and generated >= a.limit:
                break
            if STOP_FILE.is_file():
                L('- stop file present; ending run')
                aborted = 'stop'
                break
            ck = d['citationKey']
            folder = LIB / 'papers' / ck
            if (folder / full_name).is_file():
                continue
            if not acquire(folder, 'md', a.worker_id):
                locked += 1
                continue
            try:
                if (folder / full_name).is_file():
                    continue
                try:
                    digest = sha256(pdf)
                    body, pages = parse_pages(pdf, mode=a.pdf_mode, backend=qc_be, cache=CACHE / 'pdf_pages', log=L, pause=lambda: pause_boundary(a.apply, L))
                    if sha256(pdf) != digest:
                        raise RuntimeError('正本在解析期间发生变化')
                    src_tag = 'local PDF / PyMuPDF'
                    if any((page['source'].startswith('vision') for page in pages)):
                        src_tag += ' + ' + qc_be.model
                except PausePDF:
                    return 75
                except Exception as exc:
                    L(f'!! PDF failed {ck}: {str(exc)[:360]}')
                    stats['md_failed'] += 1
                    continue
                image_meta = {'image_policy': 'manual_figures', 'managed_images': '[]'}
                n_cjk = len(CJK.findall(body))
                if full_name.endswith('_EN.md') and n_cjk > 0.25 * max(1, n_cjk + len(re.findall('[A-Za-z]', body))) and (len(KANA.findall(body)) < 5):
                    full_name = f'{ck}_MD.md'
                    L(f'  md: {ck} body is Chinese -> {full_name} (set language=zh in Zotero to make this explicit)')
                fm = yaml_block({'citekey': ck, 'zotero_key': key, 'doi': d.get('DOI') or '', 'title': d.get('title') or '', 'source': src_tag, 'source_pdf': pdf.name, 'source_sha256': sha256(pdf), 'generated': dt.date.today().isoformat(), **image_meta})
                body = fix_latex_spacing.fix_text(body)[0]
                try:
                    if pause_boundary(a.apply, L):
                        return 75
                    if sha256(pdf) != digest or any(((folder / f'{ck}_{suffix}.md').exists() for suffix in ('EN', 'MD'))):
                        raise RuntimeError('PDF 或原文已在解析期间变更，保留现有内容')
                    write_new_fulltext(folder / full_name, fm + '\n' + body)
                except (OSError, RuntimeError) as exc:
                    reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                    L(f'!! PDF failed {ck}: {reason}，未替换原文')
                    stats['md_failed'] += 1
                    continue
                stats['md'] += 1
                md_done.append(key)
                generated += 1
                consec = 0
                L(f'  md done: {full_name} / {len(pages)} pages')
            finally:
                release(folder, 'md', a.worker_id)
        for key in md_done:
            if key in qc_after_md:
                todo_qc.append(qc_after_md[key])
        consec = 0
        for key, d, full_name in todo_qc:
            if pause_boundary(a.apply, L):
                return 75
            if aborted or (a.limit and generated >= a.limit):
                break
            kind_stop = CACHE / f'sync_stop_{backend_stop_kind(qc_be)}.txt'
            if STOP_FILE.is_file() or kind_stop.is_file():
                L(f'- stop file present ({(STOP_FILE if STOP_FILE.is_file() else kind_stop).name}); ending run')
                aborted = 'stop' if STOP_FILE.is_file() else 'stop_kind'
                break
            ck = d['citationKey']
            folder = LIB / 'papers' / ck
            src = folder / full_name
            if not src.is_file():
                continue
            if not acquire(folder, 'qc', a.worker_id):
                locked += 1
                continue
            try:
                import library_qc
                original = sha256(src)
                text = src.read_text(encoding='utf-8')
                ffm, _, body = front_matter(text)
                if ffm.get('qc'):
                    continue
                t0 = time.time()
                pdf = primary_pdf(key, ck, atts)
                try:
                    qc_pdf_hash = sha256(pdf) if pdf else None
                    pdf_text = qc_glm.pdf_norm(pdf) if pdf else ''
                except Exception as e:
                    pdf_text = ''
                    L(f'  qc: {ck} PDF unreadable ({str(e)[:80]})')
                if not pdf_text:
                    L(f'  qc: {ck} has no usable PDF text layer; PDF guard off for this paper')
                try:
                    qc_be.used_paper.clear()
                    with library_qc.tracking(key, src, text, body, pdf) as session:
                        if a.api_config and pdf:
                            cache_dir = CACHE / 'qc_chunks' / qc_pdf_hash
                            new_body, accepted, notes = qc_glm.qc_body(body, qc_be, pdf_text, cache_dir)
                        else:
                            new_body, accepted, notes = qc_glm.qc_body(body, qc_be, pdf_text)
                    unanswered = [x for x in notes if x.startswith('backend error')]
                    if unanswered:
                        raise RuntimeError(f'{len(unanswered)} chunk(s) got no answer from the backend: {unanswered[0][:120]}')
                except library_qc.Paused:
                    L('PAUSED: QC replies retained; no QC stamp written')
                    return 75
                except Exception as e:
                    L(f'!! qc failed {ck}: {e}')
                    if (location := failed_request_location(e, text, src, 'qc')):
                        L(location)
                    stats['qc_failed'] += 1
                    if not getattr(e, 'stop_workflow', False):
                        record_fail(ck, 'qc', e)
                    consec += 1
                    if consec >= MAX_FAILS:
                        L(f'!! {consec} consecutive qc failures, aborting run')
                        aborted = 'qc'
                        break
                    continue
                if src.read_text(encoding='utf-8', errors='ignore') != text:
                    if session:
                        session.save(state='conflict', error='英文稿在质检期间已变化，保留你的编辑。')
                    L(f'!! qc discarded {ck}: {full_name} changed while it was being proof-read; left for a later run')
                    stats['qc_discarded'] += 1
                    continue
                qc_backup = QC_TRASH / (str(ffm.get('source_sha256'))[:16] if a.fresh_source else '')
                if new_body != body and (not (qc_backup / src.name).exists()):
                    qc_backup.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, qc_backup / src.name)
                ffm['qc'] = f'{'+'.join(sorted(qc_be.used_paper)) or qc_be.model} {dt.date.today().isoformat()}'
                with tempfile.NamedTemporaryFile(dir=src.parent, delete=False, suffix='.qc.tmp') as stream:
                    tmp = Path(stream.name)
                try:
                    tmp.write_text(yaml_block(ffm) + '\n' + new_body, encoding='utf-8')
                    if session and session.request.exists():
                        session.save(state='paused')
                        return 75
                    if sha256(src) != original or (pdf and sha256(pdf) != qc_pdf_hash):
                        if session:
                            session.save(state='conflict', error='文件已变化，未覆盖手改')
                        raise RuntimeError('质检期间原稿或 PDF 已变化，已停止写入')
                    os.replace(tmp, src)
                finally:
                    tmp.unlink(missing_ok=True)
                if session:
                    session.save(state='written', output_hash=sha256(src))
                stats['qc'] += 1
                qc_done.append(key)
                stats['qc_fixes'] += len(accepted)
                rejected_count = qc_glm.rejection_count(notes)
                stats['qc_rejected'] += rejected_count
                stats['qc_pdf_rejected'] += len([x for x in notes if x.startswith('rejected [pdf]')])
                generated += 1
                consec = 0
                L(f'  qc done: {full_name}  改 {len(accepted)} 处，拒 {rejected_count} 处，{int(time.time() - t0)}s')
                for x in accepted[:6]:
                    L(f'     + {x[:150]}')
                for x in notes:
                    L(f'     - {x}')
            finally:
                release(folder, 'qc', a.worker_id)
        for key in qc_done:
            if key in zh_after_qc:
                todo_zh.append(zh_after_qc[key])
        consec = 0
        for key, d, full_name in todo_zh:
            if pause_boundary(a.apply, L):
                return 75
            if aborted:
                break
            if a.limit and generated >= a.limit:
                break
            kind_stop = CACHE / f'sync_stop_{backend_stop_kind(be)}.txt'
            if STOP_FILE.is_file() or kind_stop.is_file():
                L(f'- stop file present ({(STOP_FILE if STOP_FILE.is_file() else kind_stop).name}); ending run')
                aborted = 'stop' if STOP_FILE.is_file() else 'stop_kind'
                break
            ck = d['citationKey']
            folder = LIB / 'papers' / ck
            src = folder / full_name
            if not src.is_file() or (folder / f'{ck}_ZH.md').is_file():
                continue
            if not acquire(folder, 'zh', a.worker_id):
                locked += 1
                continue
            try:
                if (folder / f'{ck}_ZH.md').is_file():
                    continue
                src_text = src.read_text(encoding='utf-8', errors='ignore')
                source_fm, _, body = front_matter(src_text)
                be.used_paper.clear()
                t0 = time.time()
                try:
                    zh = build_zh(body, d, ck, key, be, glossary_rows)
                except Exception as e:
                    L(f'!! translation failed {ck}: {e}' + ('  [backend error]' if isinstance(e, BackendError) else ''))
                    if (location := failed_request_location(e, src_text, src, 'zh')):
                        L(location)
                    stats['zh_failed'] += 1
                    if not getattr(e, 'stop_workflow', False):
                        record_fail(ck, 'zh', e)
                    consec += 1
                    if consec >= MAX_FAILS:
                        L(f'!! {consec} consecutive translation failures, aborting run')
                        aborted = 'zh'
                        break
                    continue
                fm = yaml_block({'citekey': ck, 'zotero_key': key, 'doi': d.get('DOI') or '', 'title': d.get('title') or '', 'source': 'translated by ' + '+'.join(sorted(be.used_paper)), 'generated': dt.date.today().isoformat(), **{k: source_fm[k] for k in ('image_policy', 'managed_images') if k in source_fm}})
                if src.read_text(encoding='utf-8', errors='ignore') != src_text:
                    L(f'!! zh {ck}: {full_name} changed while it was being translated; {ck}_ZH.md written from the earlier text, check its quote blocks')
                    stats['zh_source_changed'] += 1
                (folder / f'{ck}_ZH.md').write_text(fm + '\n' + zh, encoding='utf-8')
                stats['zh'] += 1
                generated += 1
                consec = 0
                L(f'  zh done: {ck}_ZH.md  ({'+'.join(sorted(be.used_paper))}, {int(time.time() - t0)}s)')
                if not a.api_config and a.model and a.model.startswith('codex/') and (not be.is_codex):
                    L('- codex worker fell back to GLM; ending this run so the runner can retry Codex when its quota returns')
                    aborted = 'codex_fallback'
                    break
            finally:
                release(folder, 'zh', a.worker_id)

        def repair_backend():
            nonlocal qc_be, be
            if be is None:
                qc_be, be = select_backends(a, L)
            return be
        for key, d, full_name, _planned_codes in todo_zh_repair:
            if pause_boundary(a.apply, L):
                return 75
            if aborted:
                break
            ck = d['citationKey']
            folder = LIB / 'papers' / ck
            src, zh_path = (folder / full_name, folder / f'{ck}_ZH.md')
            if not src.is_file() or not zh_path.is_file():
                continue
            if not acquire(folder, 'zh', a.worker_id):
                locked += 1
                continue
            try:
                codes = _planned_codes
                ok, note = repair_zh(folder, ck, full_name, codes, a.worker_id, backend_factory=repair_backend, glossary_rows=glossary_rows)
                if ok:
                    stats['zh_repaired'] = stats.get('zh_repaired', 0) + 1
                    L(f'  zh repaired: {ck}_ZH.md  ({note})')
                else:
                    stats['zh_repair_kept'] = stats.get('zh_repair_kept', 0) + 1
                    L(f'!! zh repair retained existing bytes for {ck}_ZH.md: {note}')
            except Exception as e:
                stats['zh_repair_kept'] = stats.get('zh_repair_kept', 0) + 1
                L(f'!! zh repair error for {ck}_ZH.md: {e}; existing bytes kept')
            finally:
                release(folder, 'zh', a.worker_id)
    if 'indexes' in steps and a.apply:
        idx = LIB / 'indexes'
        (idx / 'by-collection').mkdir(parents=True, exist_ok=True)
        import csv as _csv
        with open(idx / 'status.csv', 'w', newline='', encoding='utf-8-sig') as f:
            w = _csv.DictWriter(f, fieldnames=list(status_rows[0].keys()))
            w.writeheader()
            w.writerows(status_rows)

        def line(r):
            d = reg[r['zotero_key']]
            ck = r['citekey']
            folder = LIB / 'papers' / ck
            links = []
            if (folder / f'{ck}_ZH.md').is_file():
                links.append(f'[[papers/{ck}/{ck}_ZH|译文]]')
            full = f'{ck}_MD.md' if r['lang'] == 'zh' else f'{ck}_EN.md'
            if (folder / full).is_file():
                links.append(f'[[papers/{ck}/{full[:-3]}|全文]]')
            return f'- [[papers/{ck}/{ck}_Note|{ck}]] {(d.get('title') or '')[:90]} ({year_of(d)})' + (' · ' + ' · '.join(links) if links else '')
        (idx / 'all.md').write_text('# 全部文献\n\n' + '\n'.join((line(r) for r in status_rows)) + '\n', encoding='utf-8')
        by_col, by_year, by_journal, by_tag = (defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list))
        for r in status_rows:
            d = reg[r['zotero_key']]
            for c in d.get('collections', []):
                by_col[col_path(cols, c)].append(r)
            by_year[year_of(d) or '无年份'].append(r)
            by_journal[d.get('publicationTitle') or d.get('proceedingsTitle') or d.get('itemType')].append(r)
            for t in r['tags'].split('; '):
                if t:
                    by_tag[t].append(r)
        for name, rows in by_col.items():
            safe = re.sub('[\\\\/:*?\\"<>|]', '_', name)
            (idx / 'by-collection' / f'{safe}.md').write_text(f'# {name}\n\n' + '\n'.join((line(r) for r in rows)) + '\n', encoding='utf-8')
        for fn, groups in (('by-year.md', by_year), ('by-journal.md', by_journal), ('by-tag.md', by_tag)):
            parts = [f'# {fn[3:-3]}', '']
            for g in sorted(groups):
                parts += [f'## {g}（{len(groups[g])}）', ''] + [line(r) for r in groups[g]] + ['']
            (idx / fn).write_text('\n'.join(parts), encoding='utf-8')
        L(f'- 索引已写：all.md, by-collection/{len(by_col)}, by-year, by-journal, by-tag, status.csv')
    used_models = (be.used_run if be else set()) | (qc_be.used_run if qc_be else set())
    if a.api_config:
        for role, backend in (('qc', qc_be), ('zh', be)):
            history = getattr(backend, 'usage_history', ())
            if history:
                metrics = {'role': role, 'requests': len(history), 'models': sorted({x['model'] for x in history}), 'total_tokens': sum((x['usage']['total_tokens'] for x in history)) if all(('total_tokens' in x.get('usage', {}) for x in history)) else None, 'elapsed_request_seconds': round(sum((x['elapsed_seconds'] for x in history)), 3)}
                L('API_USAGE ' + json.dumps(metrics, ensure_ascii=False))
    L(f'SUMMARY {json.dumps(dict(stats), ensure_ascii=False)} pending_md={len(todo_md)} pending_qc={len(todo_qc)} pending_zh={len(todo_zh)} pending_zh_repair={len(todo_zh_repair)} skipped_fail={skipped_fail} locked={locked} aborted={aborted or 'none'} used={'+'.join(sorted(used_models)) or '-'}')
    (REPORTS / f'sync_{stamp}.md').write_text('\n'.join(log) + '\n', encoding='utf-8')
    return 0
if __name__ == '__main__':
    sys.exit(main())
