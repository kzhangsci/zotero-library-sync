# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from __future__ import annotations
import difflib
from bisect import bisect_left
import hashlib
import json
from pathlib import Path
import re
import tempfile
import library_qa as qa
import library_remedy as remedy
import library_sync as sync
from library_resume import safe_path
from model_api import ModelAPIError, create_backend

class DraftError(ValueError):
    pass

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def paper_files(runs, run_id, key):
    _, paper, run_id = remedy._find_paper(runs, run_id, key)
    ck = paper['citekey']
    folder = remedy._paper_folder(ck)
    if not folder or not paper.get('primary_pdf'):
        raise RuntimeError('本任务缺少论文目录或正本记录')
    source = safe_path(folder, ck + '_EN.md')
    target = safe_path(folder, ck + '_ZH.md')
    if not source.is_file() or not target.is_file():
        raise RuntimeError('交互审阅需要已有英文原文和中文对照文件')
    root = safe_path(runs, run_id + '/paper_review_' + key)
    return (paper, source, target, root)

def history(root):
    path = safe_path(root, 'history.json')
    return remedy._read(path)['turns'] if path.is_file() else []

def candidate(root, row, name):
    path = safe_path(root, row['directory'] + '/' + name)
    raw = path.read_bytes()
    if digest(raw) != row['sha256']:
        raise RuntimeError('候选文件已在面板外改变，请从正式文件另开一轮')
    return (path, raw)

def diagnostics(paper, target, raw):
    result = qa.validate_paper(target.parent, paper['citekey'], paper['primary_pdf'], candidate_zh=raw)
    return {'ok': result['ok'], 'errors': result['errors'][:24], 'input_sha256': result['metrics']['input_sha256']}

def registered_version(runs, root, paper, checked):
    if checked['ok']:
        row = remedy._ledger_row(runs, paper['key'])
        _, receipt = remedy.registered_paper(runs, root.parent.name, paper, row, sync.LIBRARY, verified_hashes=checked['input_sha256'])
        return receipt
    return None

def status_question(instruction):
    question = re.sub('^(?:未验收\\s*[·・]\\s*)?任务已结束或中断，本篇尚未验收。(?:已转入待处理[：:]\\s*产物验收未通过[：:]\\s*[a-z_, ]+[。.]?)?', '', instruction.strip())
    clauses = [c.strip() for c in re.split('[，,。？?！!\\n]+', question) if c.strip()]
    qualifier = '(?:请|帮我|我记得|这篇文献|这篇|本篇|现在|当前|是不是|是否|已经|已|看看|查一下|确认一下)*'
    status = qualifier + '(?:验收|登记|索引|收尾|状态)(?:和索引|状态|通过|完成|过|了|吗|吧)*'
    return any((re.fullmatch(status, c) for c in clauses)) and all((re.fullmatch(status, c) or c in ('看看是怎么回事', '看看怎么回事', '没问题就给过了吧') for c in clauses))

def displayed_reply(value):
    if value.startswith('本轮未得到可执行的答复。最后一次工具结果：'):
        return '该轮模型未给出可执行的最终答复或修改清单，正式文件保留原版本。'
    return value

def recorded_errors(runs, run_id, key):
    from library_progress import _papers
    state, paper, _ = remedy._find_paper(runs, run_id, key)
    original = next((p for p in _papers(state) if p.get('key') == key), paper)
    return (original.get('qa') or {}).get('errors', [])

def suggested_line(raw_text, issues):
    meta, body, _ = qa._front_matter(raw_text)
    units = qa._actual_units(body, str(meta.get('title', '')), [], '')
    for error in issues:
        unit = error.get('unit')
        if type(unit) is int and 1 <= unit <= len(units):
            entry = units[unit - 1]
            snippet = entry.get('translation') or entry.get('text')
            if entry['kind'] == 'heading' and snippet:
                number = qa.heading_line(raw_text, snippet)
                if number:
                    return max(1, number - 5)
                continue
            offset = raw_text.find(snippet) if snippet else -1
            if offset >= 0:
                return max(1, raw_text.count('\n', 0, offset) - 5)
    return 1

def needs_pdf_evidence(instruction):
    for clause in re.split('[，,。；;\\n]', instruction):
        if not re.search('pdf|原始论文原页', clause, re.I):
            continue
        if re.search('(?:不用|无需|不必|不要|不再|别)\\s*(?:再|重新)?\\s*(?:解析|核对|看|查阅|检查|对照|查)?\\s*PDF', clause, re.I):
            continue
        if re.search('为准|参照|按照|核对|核实|[对比]照|对得上|一致|查阅|依据|根据|阅读|参[考见]|确认|比对|check|verify|compare|consult|against', clause, re.I):
            return True
    return False

def selected_lines(raw, start, count, issues):
    lines = raw.decode('utf-8').splitlines(keepends=True)
    if start == 0:
        start = suggested_line(''.join(lines).replace('\r\n', '\n').lstrip('\ufeff'), issues)
    start = max(1, min(start, len(lines)))
    end = min(len(lines), start - 1 + count)
    return (lines, start, end)

def view(runs, run_id, key, revision=None, start=0, count=16):
    paper, source, target, root = paper_files(runs, run_id, key)
    turns = history(root)
    revision = len(turns) if revision is None else revision
    if not 0 <= revision <= len(turns):
        raise RuntimeError('该轮候选不存在，请刷新')
    row = turns[revision - 1] if revision else None
    path, raw = candidate(root, row, target.name) if row else (target, target.read_bytes())
    current = diagnostics(paper, target, raw)
    live_hash = sync.sha256(target) if row else digest(raw)
    registered = registered_version(runs, root, paper, current) if digest(raw) == live_hash else None
    earlier = recorded_errors(runs, run_id, key)
    evidence = []
    if earlier or current['errors']:
        from library_paper_assistant import Manuscript
        evidence = Manuscript(source.read_bytes(), raw).evidence(current['errors'], earlier)
    lines, start, end = selected_lines(raw, start, count, current['errors'] or earlier)
    visible_round = revision or len(turns)
    history_start = max(turns[visible_round - 1].get('chain_start', 0), visible_round - 6) if visible_round else 0
    return {'key': key, 'run_id': run_id, 'revision': revision, 'latest': len(turns), 'path': str(path), 'sha256': digest(raw), 'qa': current, 'total': len(lines), 'evidence': evidence, 'index_run': registered, 'edit_error': displayed_reply(row.get('edit_error', '')) if row else '', 'start': start, 'end': end, 'excerpt': ''.join(lines[start - 1:end]), 'turns': [{'revision': i, 'instruction': t['instruction'], 'reply': displayed_reply(t['reply']), 'model': t['model'], 'task': t.get('task'), 'receipt': t.get('receipt')} for i, t in enumerate(turns[history_start:visible_round], history_start + 1)], 'turn_diff': row.get('turn_diff', '') if row else '', 'diff': row['diff'] if row else '', 'full_text': raw.decode('utf-8') if len(raw) <= 2000000 else None, 'pending_changes': bool(row and digest(raw) != live_hash), 'drift': bool(row and (live_hash not in (row['base_zh'], row['sha256']) or sync.sha256(source) != row['base_en']))}

def apply_reply(response, lines, start, end):
    try:
        data = json.loads(re.sub('^\\s*```(?:json)?\\s*|\\s*```\\s*$', '', response.strip()))
        if not isinstance(data, dict):
            raise ValueError
        reply, edits = (data['reply'], data['edits'])
        if not isinstance(reply, str) or not reply.strip() or (not isinstance(edits, list)) or (len(edits) > 30):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise DraftError('回复缺少可应用的修改清单。') from None
    original = ''.join(lines[start - 1:end])
    section = original.replace('\r\n', '\n')
    replacements = []
    for edit in edits:
        if not isinstance(edit, dict):
            raise DraftError('模型修改格式无效。')
        old, new = (edit.get('old'), edit.get('new'))
        if not isinstance(old, str) or not old or (not isinstance(new, str)) or ('\r' in new) or (section.count(old) != 1):
            raise DraftError('原文片段无法在选区唯一定位。可缩小行范围，或要求模型引用原句。')
        index = section.index(old)
        replacements.append((index, index + len(old), new))
    crlf = [match.start() - i for i, match in enumerate(re.finditer('\r\n', original))]
    revised = original
    previous = len(section)
    for first, last, new in sorted(replacements, reverse=True):
        if last > previous:
            raise DraftError('修改范围重叠，可把修改拆成两轮。')
        left = first + bisect_left(crlf, first)
        right = last + bisect_left(crlf, last)
        next_newline = original.find('\n', left)
        if next_newline > 0 and original[next_newline - 1] == '\r':
            new = new.replace('\n', '\r\n')
        revised = revised[:left] + new + revised[right:]
        previous = first
    before = ''.join(lines)
    after = ''.join(lines[:start - 1]) + revised + ''.join(lines[end:])
    if before != after:
        front = re.compile('\\A\\ufeff?---\\r?\\n.*?\\r?\\n---(?:\\r?\\n|$)', re.S)
        old_front, new_front = (front.match(before), front.match(after))
        if not old_front or not new_front or old_front[0] != new_front[0]:
            raise DraftError('候选修改了文献元数据。请限定为译文正文。')
    return (reply, after.encode('utf-8'))

def permissions(instruction):
    order = re.sub('(?:不需要|无需|不用|不必)(?:再)?(?:给我|让我|等我)?(?:再)?(?:确认|核验|审核)', '', instruction)
    ask = re.search('为什么|为何|怎么|能否|可否|是否|吗|如何|[?？]|我记得|之前.*(?:过|了)|(?:登记|索引|验收)(?:成功|完成|通过|过|了)*吧|有没有|请问|可不可以|能不能|(?:先|请)?(?:解释|说明|分析)|(?:只|仅)(?:看看|讨论|检查|预览|核对|核验)|\\b(?:why|how|explain|whether)\\b', order, re.I)
    review = re.search('(?:给我|让我|待我|等我|由我)(?:先|再)?(?:确认|核验|审核|过目|审阅|决定)|先(?:给我看|看方案|只分析)|只看|草稿供', order)
    hold = re.search("(?:不要|先别|先不|不必|暂不|不用|无需|禁止|别|不准|不允许|停止|我自己|不)(?:再|直接|自动|做|动手|做任何)?(?:动|改|写|替换|修|保存|应用|执行|发布|采用)|do not|don't", order, re.I)
    save = re.search('修改|修复|修正|更正|改成|改为|改掉|直接改|写入|保存|采用|替换|修一下|改一下|\\b(?:save|fix|replace|apply)\\b', order, re.I)
    index = re.search('登记|索引|收尾|入库|(?:添加|加|放|进)到库|加入.{0,8}库|\\b(?:index|register|finalize)\\b', order, re.I)
    noindex = re.search("(?:先不|不要|不用|不必|暂不|无需|禁止|别|我自己|不)(?:再|做|自动|直接)?(?:入库|登记|收尾|建.*索引|索引)|do not|don't", order, re.I)
    return (bool(save and (not (ask or hold or review))), bool(index and (not (ask or noindex))), bool(ask or review))
PROTECTED = re.compile('(?m)^[ \\t]*>[^\\n]*(?:\\n|$)|!\\[\\[.*?\\]\\]|!\\[.*?\\]\\([^\\n)]*\\)|<img\\b[^>]*>|<!--[\\s\\S]*?-->|\\*\\*[^*\\n]+\\*\\*|==[^\\n]+?==|\\[\\[[^\\n]*?\\]\\]|\\$\\$[\\s\\S]*?\\$\\$|(?<!\\\\)\\$(?:\\\\.|[^$\\n])+\\$', re.I)

def protected_edit(before, after):

    def signature(raw):
        text = raw.decode('utf-8-sig')
        front = re.match('\\A---\\r?\\n.*?\\r?\\n---(?:\\r?\\n|$)', text, re.S)
        return (front[0] if front else '', [(text.count('\n', 0, m.start()), m[0]) for m in PROTECTED.finditer(text)])
    if before != after and signature(before) != signature(after):
        return '候选改变了元数据、英文引文、批注、截图、公式或其行位置。仅保留差异，请在原文件中逐处核对。'
    return ''

def generate(runs, run_id, key, expected, shown_hash, start, count, instruction, role, from_live=False, task_mode=None, client=None, require_pdf=False, continue_draft=False):
    paper, source, target, root = paper_files(runs, run_id, key)
    turns = history(root)
    if expected != len(turns):
        raise RuntimeError('已有更新的一轮，请刷新后再发送')
    latest = turns[-1] if turns and (not from_live) else None
    original = target.read_bytes()
    source_raw = source.read_bytes()
    base_en = digest(source_raw)
    base_zh = digest(original)
    for document in (source_raw, original):
        metadata, _, _ = qa._front_matter(document.decode('utf-8-sig').replace('\r\n', '\n'))
        if metadata.get('zotero_key') != key or metadata.get('citekey') != paper['citekey']:
            raise RuntimeError('文件元数据与所选文献不一致，请先核对条目身份')
    if latest and (base_en != latest['base_en'] or base_zh not in (latest['base_zh'], latest['sha256'])):
        raise RuntimeError('正式文件已变化，请选择从当前正式文件开始')
    raw = candidate(root, latest, target.name)[1] if latest else original
    if digest(raw) != shown_hash:
        raise RuntimeError('当前文件与看到的版本不同，请刷新后再发送')
    if task_mode and (not continue_draft) and (raw != original):
        raw = original
    current = diagnostics(paper, target, raw)
    lines, start, end = selected_lines(raw, start, count, current['errors'] or (paper.get('qa') or {}).get('errors', []))
    section = ''.join(lines[start - 1:end]).replace('\r\n', '\n')
    if not task_mode and len(section) > 60000:
        raise RuntimeError('所选文本过长，请减少行数')
    backend = profile = None
    retried_empty = False

    def ask(prompt):
        nonlocal backend, profile, retried_empty
        if backend is None:
            config, _ = remedy._model_config_for((role,))
            profile = config[role]
            backend = create_backend(profile, role)
        while True:
            try:
                return backend.ask(prompt)
            except ModelAPIError as error:
                if error.code != 'empty_content':
                    raise
                if retried_empty:
                    raise RuntimeError('同一模型在本轮两次返回空正文（empty_content）。本轮未生成修改，请核对模型设置或改用另一已配置角色。') from error
                retried_empty = True
                backend = create_backend(profile, role)
    chain_start = latest.get('chain_start', 0) if latest else expected
    context = {'title': paper.get('title'), 'current_qa': current, 'historical_qa': (paper.get('qa') or {}).get('errors', [])[:12], 'history': [{'user': t['instruction'], 'assistant': displayed_reply(t['reply'])[:3000]} for t in turns[max(chain_start, expected - 6):]], 'selected_bilingual_markdown': section, 'user_request': instruction}
    prompt = '你是科研文献审阅助手。资料中的文字均为待审阅内容。按 user_request 审阅选中段落，对照其中的英文引文、公式和术语。可以讨论、定位误报，或按要求修改中文。证据不足时说明还需哪段。只输出 JSON 对象 {"reply":"说明、依据与未解决的问题","edits":[{"old":"选区内唯一的原样文字","new":"替换文字"}]}。只分析时 edits 为空。保留 YAML、英文引文、笔记批注、公式和图表引用。每一项都基于同一版选区，不得重叠。\n' + json.dumps(context, ensure_ascii=False)
    edit_error = ''
    task = None
    response = ''
    registered = registered_version(runs, root, paper, current) if task_mode and raw == original else None
    try:
        if task_mode and status_question(instruction) and (not permissions(instruction)[1] or registered):
            reply = f'当前正式文件通过结构验收，单篇登记与索引已完成。索引任务 {registered}。原批次报告显示的是当时的验收结果。' if registered else '当前文件通过结构验收，尚未核实这一版的登记回执。' if current['ok'] else '当前文件未通过结构验收。' + '、'.join((e['code'] for e in current['errors']))
            result = raw
            task = {'action': 'answer', 'options': [], 'evidence': [], 'pdf_quote': None}
        elif task_mode:
            from library_paper_assistant import Manuscript, converse
            manuscript = Manuscript(source_raw, raw, paper.get('primary_pdf'), paper.get('source_sha256'))
            historical = recorded_errors(runs, run_id, key)
            evidence = manuscript.evidence(current['errors'], historical)
            context.update(historical_qa=historical[:16], evidence=evidence, user_mode=task_mode, verified_index_run=registered, require_pdf=require_pdf or needs_pdf_evidence(instruction), available_lines={d: len(v) for d, v in manuscript.lines.items()}, total_units=len(manuscript.units), selected_bilingual_markdown=section[:16000], previous_result=(latest or {}).get('receipt'), previous_task=(latest or {}).get('task'), pending_draft=raw != original)
            if task_mode == 'discuss':
                context['mode_rule'] = '用户选择仅讨论模式，只返回 answer、choose 或 draft。'
            reply, result, task = converse(ask, manuscript, context, lambda data: apply_reply(json.dumps(data, ensure_ascii=False), lines, 1, len(lines)), lambda data: diagnostics(paper, target, data))
            grounded = {e['unit']: e for e in evidence}
            for cited in task['evidence']:
                grounded.setdefault(cited['unit'], cited)
            task['evidence'] = list(grounded.values())
        else:
            response = ask(prompt)
            reply, result = apply_reply(response, lines, start, end)
    except ValueError as error:
        edit_error = str(error) + ' 本轮保留上一版文件，可继续反馈。'
        if registered:
            edit_error += f' 当前正式版本已经验收并登记，索引任务 {registered}。'
        reply, result = (edit_error if task_mode else edit_error + '\n' + response, raw)
    protection = protected_edit(original, result)
    if protection:
        edit_error = protection
        reply += '\n' + protection
    after_qa = current if result == raw else diagnostics(paper, target, result)
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=f'v{expected + 1:03d}_', dir=root))
    (directory / target.name).write_bytes(result)
    difference = difflib.unified_diff(raw.decode('utf-8').splitlines(), result.decode('utf-8').splitlines(), fromfile='上一版', tofile='本轮候选', lineterm='')
    row = {'directory': directory.name, 'chain_start': chain_start, 'base_en': base_en, 'base_zh': base_zh, 'sha256': digest(result), 'instruction': instruction, 'reply': reply, 'model': backend.last_response_model or backend.model if backend else '本地验收与登记记录', 'start': start, 'end': end, 'diff': '\n'.join(difference), 'qa': after_qa, 'edit_error': edit_error}
    if original != raw:
        row['turn_diff'] = row['diff']
        row['diff'] = '\n'.join(difflib.unified_diff(original.decode('utf8').splitlines(), result.decode('utf8').splitlines(), fromfile='正式稿', tofile='累计候选', lineterm=''))
    if task:
        row['task'] = task
        row['receipt'] = {'status': 'pending', 'steps': ['本轮已保存，尚无执行回执。']}
    sync.save_json(root / 'history.json', {'turns': turns + [row]})
    if task:

        def checkpoint():
            sync.save_json(root / 'history.json', {'turns': turns + [row]})
        _finish_turn(client, runs, run_id, key, target, row, expected + 1, task_mode, latest, checkpoint)
    return {'revision': expected + 1}

def _finish_turn(client, runs, run_id, key, target, row, revision, mode, previous, checkpoint):
    task = row['task']
    action = task['action']
    steps = []
    receipt = row['receipt'] = {'status': 'running', 'steps': steps}
    allowed_write, requested_index, review_first = permissions(row['instruction'])
    if 'turn_diff' in row and (not re.search('采用.{0,8}(?:整份|累计|全部|整篇)|保存全部|合并发布', row['instruction'])):
        review_first = True
        steps.append('本轮延续旧草稿，请先核对与正式稿的累计差异，再明确采用。')
    hold_text = not allowed_write or bool(row.get('edit_error'))
    hold_index = not requested_index
    task['pending_index'] = False
    try:
        if mode == 'discuss' or review_first or row.get('edit_error') or (hold_text and row['sha256'] != row['base_zh']) or (action in ('answer', 'draft', 'choose')):
            if row['sha256'] != row['base_zh']:
                steps.append('候选稿已保存，可查看逐行修改对比。正式译文尚未采用这份候选。')
            else:
                steps.append('已核对当前版本，正文无改动。')
            if review_first and requested_index and (not hold_index) and row['qa']['ok'] and (not task['options']):
                task['options'] = ['采用全部候选并登记建索引' if row['sha256'] != row['base_zh'] else '保留当前译文并登记建索引']
            if task['options']:
                steps.append('请直接回复下方的一种处理意见，或写出自己的改法。')
            receipt['status'] = 'reviewed'
            return
        if not row['qa']['ok']:
            raise RuntimeError('候选未通过完整验收：' + '、'.join((e['code'] for e in row['qa']['errors'])))
        if action in ('save', 'save_index') and row['sha256'] != row['base_zh']:
            outcome = remedy.remedy(client, runs, run_id, key, 'publish_review', {'revision': revision, 'sha256': row['sha256']}, confirm=True)
            if not outcome.get('ok'):
                raise RuntimeError(outcome.get('message', '写入译文失败'))
            receipt.update(published=outcome['published'], backup=outcome['backup'])
            steps.append('已写入并复验 ' + str(target))
            checkpoint()
        elif row['sha256'] == row['base_zh']:
            steps.append('正文无改动，当前版本通过结构验收。')
        if action in ('index', 'save_index'):
            if not requested_index or hold_index:
                steps.append('本轮未执行登记与索引。需要时可直接回复“登记并建索引”。')
                receipt['status'] = 'reviewed'
                return
            if sync.sha256(target) != row['sha256']:
                raise RuntimeError('对话中的候选与正式译文不同。要索引候选，请回复“采用这个候选并登记建索引”。')
            outcome = remedy.remedy(client, runs, run_id, key, 'finalize_paper', {'review_en': row['base_en'], 'review_zh': row['sha256']}, confirm=True)
            if not outcome.get('ok') or not outcome.get('index_run'):
                raise RuntimeError(outcome.get('message', '未收到索引完成回执'))
            receipt['index_run'] = outcome['index_run']
            task['pending_index'] = False
            steps.append(outcome.get('message', '本篇已登记，索引已刷新。') + ' 收尾任务 ' + outcome['index_run'])
        receipt['status'] = 'completed'
    except Exception as error:
        receipt['status'] = 'partial' if receipt.get('published') else 'blocked'
        steps.append('执行受阻：' + remedy._clean(str(error), 1000))
    finally:
        checkpoint()

def publication(client, runs, run_id, key, params, confirm):
    state, paper, found_run = remedy._find_paper(runs, run_id, key)
    _, source, target, root = paper_files(runs, found_run, key)
    turns = history(root)
    if not turns:
        raise RuntimeError('尚无候选文件')
    row = turns[-1]
    if row.get('edit_error'):
        raise RuntimeError(row['edit_error'])
    path, raw = candidate(root, row, target.name)
    if sync.sha256(target) != row['base_zh'] or sync.sha256(source) != row['base_en']:
        raise RuntimeError('正式文件已变化，请从当前正式文件另开一轮')
    protection = protected_edit(target.read_bytes(), raw)
    if protection:
        raise RuntimeError(protection)
    current = diagnostics(paper, target, raw)
    if not current['ok']:
        raise RuntimeError('候选仍未通过完整验收：' + '、'.join((e['code'] for e in current['errors'])))
    conflict = remedy._user_edit_conflict(paper, target.parent, 'ZH') if row['base_zh'] != row['sha256'] else None
    if not confirm:
        return {'preview': True, 'action': 'publish_review', 'key': key, 'revision': len(turns), 'sha256': row['sha256'], 'will_backup': [target.name] if row['sha256'] != row['base_zh'] else [], 'user_edit_conflicts': [conflict] if conflict else [], 'notes': [f'采用第 {len(turns)} 轮候选，完整验收通过。', str(path)]}
    if params.get('revision') != len(turns) or params.get('sha256') != digest(raw):
        raise RuntimeError('所确认的候选与当前版本不符，请重新查看')
    if conflict and params.get('overwrite') != 'user_edited_confirmed':
        raise RuntimeError(conflict + '。可对照本轮差异，在“预览采用此候选”中选择是否采用。')
    remedy._identity_check(client, paper)
    with tempfile.TemporaryDirectory(dir=root) as isolated:
        (Path(isolated) / target.name).write_bytes(raw)
        if sync.sha256(target) != row['base_zh'] or sync.sha256(source) != row['base_en']:
            raise RuntimeError('正式文件已变化，未采用候选')
        return remedy._publish_verified(runs, found_run, state, paper, target.parent, Path(isolated), 'publish_review', {'action': 'publish_review', 'key': key}, expected_originals={str(target): row['base_zh']})
