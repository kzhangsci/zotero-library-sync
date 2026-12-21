# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata
_SURNAMES = frozenset('\nai an bai ban bao bei bi bian bie bo bu cai cao cen chai chan chang chao che chen cheng chi\nchiang chien chin chong chu chuang chun cong cui dai dang dao deng di ding dong dou du duan\nfan fang fei feng fu gao gan ge geng gong gou gu guan gui guo han hao he hong hou hsu hu hua\nhuang hui huo ji jia jiang jiao jie jin jing ju kang ke kong ku kuang kuo lai lan lao lei leng\nli liang liao lin ling liu long lou lu luan luo lv lü ma mao mei meng miao min mo mu nan\nni nian nie ning ou ouyang pan pang pei peng pu qi qian qiao qin qiu qu ran rao ren rong ruan\nsha shan shao shen sheng shi shu song su sun tan tang tao teng tian tong tsai tseng tu wan\nwang wei wen weng wu xi xia xiang xiao xie xin xing xiong xiu xu xue xun yan yang yao ye yeh\nyi yin ying you yu yuan yue zeng zha zhai zhan zhang zhao zheng zhong zhou zhu zhuang zhuo zou zuo zang\n'.split())
_BYLINES = {('shaw', 'pingtung'), ('rau', 'rueyjuin'), ('lenn', 'yuengdjern')}

def _roman_name(value):
    normalized = unicodedata.normalize('NFD', value.casefold())
    return re.sub("[\\u0300-\\u036f\\s'’‐‑–-]", '', normalized)

def full_name_key(parent, key):
    if not key:
        return key
    d = parent['data']
    first = next((c for c in d.get('creators', []) if c.get('creatorType') == 'author'), None)
    if not first and d.get('itemType') == 'presentation':
        first = next((c for c in d.get('creators', []) if c.get('creatorType') == 'presenter'), None)
    if not first:
        return key
    last = (first.get('lastName') or '').strip()
    given_raw = (first.get('firstName') or '').strip()
    single = (first.get('name') or (last if not given_raw else '')).strip()
    if re.fullmatch('[一-鿿]{2,4}', single):
        split = 2 if single.startswith('欧阳') else 1
        last, given_raw, single = (single[:split], single[split:], '')
    elif single:
        words = single.split()
        if len(words) != 2 or not re.fullmatch('[A-Za-z -]+', single):
            return key
        hits = [i for i, word in enumerate(words) if _roman_name(word) in _SURNAMES]
        if len(hits) != 1:
            return key
        last, given_raw = (words[hits[0]], words[1 - hits[0]])
    if re.fullmatch('[一-鿿]{1,2}', last) and re.fullmatch('[一-鿿]{1,3}', given_raw):
        from library_pinyin import READING
        if any((c not in READING for c in last + given_raw)):
            return key
        surnames = {'曾': 'zeng', '单': 'shan', '解': 'xie', '仇': 'qiu', '区': 'ou', '查': 'zha', '沈': 'shen'}
        last = surnames.get(last, ''.join((READING[c] for c in last)))
        given_raw = ''.join((READING[c] for c in given_raw))
    family = _roman_name(last)
    given_raw = re.sub('\\s*[（(][一-鿿]{2,4}[)）]$', '', given_raw)
    given = _roman_name(given_raw)
    if (family, given) not in _BYLINES and (family not in _SURNAMES or not re.fullmatch('[a-z]{2,22}', given)):
        return key
    m = re.fullmatch('([A-Za-z]+)([12]\\d{3}[^/\\\\]*-.+)', key)
    if not m or m[1].lower() not in ({family, family + given, _roman_name(single)} if single else {family, family + given}):
        return key
    if re.search('\\b[A-Za-z]\\b', given_raw) or (given_raw.isupper() and len(given_raw) == 2):
        return key
    syllable = '(?:zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw])?(?:a|o|e|ai|ei|ao|ou|an|en|ang|eng|ong|er|i|ia|ie|iao|iu|ian|in|iang|ing|iong|u|ua|uo|uai|ui|uan|un|uang|ueng|ue|v|ve)'
    if (family, given) not in _BYLINES and (not re.fullmatch('(?:' + syllable + '){1,2}', given)) and (not re.fullmatch('[A-Za-z]{2,6}[-‐‑][A-Za-z]{2,6}', given_raw)):
        return key
    return (family + given).capitalize() + m[2]

def check_planned_names(items):
    groups = {}
    for item in items:
        if item.get('blocked'):
            continue
        metadata = item.get('metadata') or {}
        target = metadata.get('changes', {}).get('citationKey', item.get('citekey'))
        if target:
            groups.setdefault(target.casefold(), []).append(item)
    for group in groups.values():
        if len({p['key'] for p in group}) > 1 and any((p.get('metadata', {}).get('changes', {}).get('citationKey') for p in group)):
            for item in group:
                item.setdefault('blocked', []).append('预演中有多篇文献将使用相同的全名引用键，请先核对重复条目或固定不同的键')
                item['blocker_code'] = 'name_collision'

@lru_cache(maxsize=4)
def _read_receipts(path, mtime, size):
    if size > 8 * 1024 * 1024:
        raise ValueError('oversized citation migration file')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('invalid citation migration file')
    return value

def renamed_paper(runs, paper):
    if not paper or not paper.get('key'):
        return paper
    path = Path(runs) / 'citekey_renames.json'
    if not path.is_file() or path.is_symlink():
        return paper
    stat = path.stat()
    row = _read_receipts(path, stat.st_mtime_ns, stat.st_size).get(paper['key'])
    if not isinstance(row, dict) or paper.get('citekey') != row.get('old'):
        return paper
    old, new = (row['old'], row['new'])
    if not all((re.fullmatch('[a-zA-Z0-9-]{1,220}', name) for name in (old, new))):
        return paper
    result = dict(paper, citekey=new)
    if paper.get('primary_pdf'):
        primary = Path(paper['primary_pdf'])
        ak = paper.get('primary_key')
        identity = row['attachments'].get(ak)
        if not identity or primary.parent.name != ak or primary.name != identity[0] or (identity[1] != new + '.pdf') or (identity[2] != paper.get('source_sha256')):
            return paper
        result['primary_pdf'] = str(primary.with_name(identity[1]))
    qa = paper.get('qa') or {}
    metrics = qa.get('metrics') or {}
    if metrics:
        mapped = dict(metrics.get('input_sha256') or {})
        for suffix in ('_EN.md', '_MD.md', '_ZH.md', '_Note.md'):
            name = old + suffix
            change = row['files'].get(name)
            if change and name in mapped and (change[0] == new + suffix) and (name == change[0] or change[0] not in mapped) and (mapped[name] == change[1]) and re.fullmatch('[0-9a-f]{64}', change[2]):
                del mapped[name]
                mapped[change[0]] = change[2]
        updated = dict(metrics, citekey=new, input_sha256=mapped)
        if metrics.get('folder') and Path(metrics['folder']).name == old:
            updated['folder'] = str(Path(metrics['folder']).with_name(new))
        result['qa'] = dict(qa, metrics=updated)
    return result
