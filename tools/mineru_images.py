# Library Sync standalone export; Original source MIT; bundled distribution AGPL. See release/DISTRIBUTION_LICENSE.md.
import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import unquote
IMAGE_NAME = re.compile('\\.(?:avif|bmp|gif|jpe?g|png|svg|tiff?|webp)$', re.I)
EMBED = re.compile('!\\[\\[(?P<wiki>[^\\]\\n]+)\\]\\]|!\\[(?P<alt>[^\\]\\n]*)\\]\\(\\s*(?P<md><[^>\\n]+>|(?:[^\\s()]|\\([^()\\n]*\\))+)(?:[ \\t]+(?:"[^"\\n]*"|\'[^\'\\n]*\'))?[ \\t]*\\)|<img\\b(?:[^\'">]|"[^"]*"|\'[^\']*\')*>', re.I)
ATTR = re.compile('\\s(src|alt)\\s*=\\s*(?:"([^"]*)"|\'([^\']*)\'|([^\\s>]+))', re.I)

def strip_embeds(text, select=lambda target: True):

    def replace(match):
        if match['wiki'] is not None:
            target, _, label = match['wiki'].partition('|')
            if not IMAGE_NAME.search(unquote(target).partition('#')[0]):
                return match[0]
            if re.fullmatch('\\d+(?:x\\d+)?', label):
                label = ''
        elif match['md'] is not None:
            target, label = (match['md'].strip('<>'), match['alt'])
        else:
            attrs = {m[1].lower(): html.unescape(next((v for v in m.groups()[1:] if v is not None))) for m in ATTR.finditer(match[0])}
            target, label = (attrs.get('src', ''), attrs.get('alt', ''))
        return label if target and select(target) else match[0]
    return EMBED.sub(replace, text)
RX = re.compile('[0-9a-f]{64}\\.(?:png|jpe?g|webp|gif|bmp|tiff?|svg|avif)', re.I)
EMBED_PATH = re.compile('(?:\\./)?(?:images|assets(?:/source_[a-f0-9]{16})?)/([^/]+)', re.I)
MANAGED = re.compile('(?m)^managed_images:[^\\r\\n]*')

def document(data, permitted):
    text = data.decode('utf-8')
    front = re.match('(\\ufeff?---\\r?\\n)(.*?)(^---[ \\t]*\\r?\\n)', text, re.S | re.M)
    if not front or not re.search('(?m)^zotero_key:\\s*\\S', front[2]):
        return (data, set())
    names = set()

    def chosen(target):
        name = EMBED_PATH.fullmatch(unquote(html.unescape(target)).replace('\\', '/'))
        if name and name[1].casefold() in permitted:
            names.add(name[1].casefold())
            return True
        return False

    def managed(match):
        raw = match[0].partition(':')[2].strip()
        try:
            values = json.loads(raw)
            if isinstance(values, str):
                values = json.loads(values)
            if not isinstance(values, list) or not all((isinstance(t, str) for t in values)):
                return match[0]
            kept = [v for v in values if not chosen(v)]
            if len(kept) != len(values):
                return 'managed_images: ' + json.dumps(json.dumps(kept, ensure_ascii=False), ensure_ascii=False)
        except ValueError:
            pass
        return match[0]
    fm = MANAGED.sub(managed, front[2])
    body = strip_embeds(text[front.end():], chosen)
    return ((front[1] + fm + front[3] + body).encode('utf-8'), names)

def verified_document_change(library, citekey, name, before, after):
    from library_paths import CACHE, LIBRARY
    if Path(library) != LIBRARY or not before or (not after) or (Path(citekey).name != citekey) or (name not in {f'{citekey}_{s}.md' for s in ('EN', 'MD', 'ZH')}):
        return False
    rel = Path('papers', citekey, name)
    for run in CACHE.glob('mineru_image_cleanup_*'):
        result = run / 'result.json'
        proof = run / 'documents' / rel.with_suffix('.json')
        original = run / 'original_markdown' / rel
        if not result.is_file() or not proof.is_file() or (not original.is_file()):
            continue
        record = json.loads(proof.read_text(encoding='utf-8'))
        verified = json.loads(result.read_text(encoding='utf-8'))
        if verified.get('verified') is not True or not record.get('seal') or record['seal'] != verified.get('manifest_sha256') or (record.get('path') != rel.as_posix()) or ((record.get('sha256'), record.get('after')) != (before, after)) or (not all((RX.fullmatch(n) for n in record['names']))):
            continue
        data = original.read_bytes()
        if hashlib.sha256(data).hexdigest() == before and hashlib.sha256(document(data, set(record['names']))[0]).hexdigest() == after:
            return True
    return False
