#!/usr/bin/env python3
"""
lore.py - build a spoiler-free "lore file" for Lorebook reader from an EPUB.

  python lore.py book.epub                         # names only (fast, no AI)
  python lore.py book.epub --ollama qwen2.5:7b     # + AI profiles per chapter (local, free)
  python lore.py book.epub --ollama qwen2.5:7b --cleanup
                                                   # + let the model merge duplicates, fix types, hide
                                                   #   false hits and add lore terms (also lowercase ones)
  python lore.py book.epub --entities my.lore.json --ollama qwen2.5:7b
                                                   # reuse a name list you cleaned up in the app
  python lore.py book.epub --ollama qwen2.5:7b --sd http://127.0.0.1:7860
                                                   # + portraits from a local Stable Diffusion
                                                   #   (AUTOMATIC1111 / Forge API)

Then in the app: Library -> "Import lore" on that book (or Settings -> Import).

Spoiler safety: the book is processed chapter by chapter. Each profile update is
saved as a snapshot tagged "afterChapter": N, built only from chapters 0..N, and the
app only shows it once you have finished chapter N.

Only the Python standard library is required. Optional extras:
  pip install spacy && python -m spacy download en_core_web_sm   (better name detection)
  pip install pillow                                              (smaller JPEG portraits)
"""
import argparse, base64, html, json, os, re, sys, time, urllib.request, zipfile
from html.parser import HTMLParser
from posixpath import dirname, join, normpath
from urllib.parse import unquote
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------- EPUB reading
def _local(tag):
    return tag.rsplit('}', 1)[-1]

def _resolve(base_dir, href):
    return normpath(join(base_dir, unquote(href.split('#')[0]))).lstrip('./') if href else ''

class _Text(HTMLParser):
    SKIP = {'script', 'style', 'head', 'title', 'noscript'}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.depth, self.in_body, self.heading, self._h = [], 0, False, '', False
    def handle_starttag(self, tag, attrs):
        if tag == 'body': self.in_body = True
        if tag in self.SKIP: self.depth += 1
        if tag in ('h1', 'h2', 'h3') and not self.heading: self._h = True
    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth: self.depth -= 1
        if tag in ('h1', 'h2', 'h3'): self._h = False
    def handle_data(self, data):
        if self.depth == 0 and self.in_body:
            self.out.append(data)
            if self._h: self.heading += data

def read_epub(path):
    z = zipfile.ZipFile(path)
    cont = ET.fromstring(z.read('META-INF/container.xml'))
    opf_path = next(e.get('full-path') for e in cont.iter() if _local(e.tag) == 'rootfile')
    opf = ET.fromstring(z.read(opf_path))
    base = dirname(opf_path)
    title = next((e.text for e in opf.iter() if _local(e.tag) == 'title' and e.text), 'Untitled').strip()
    author = next((e.text for e in opf.iter() if _local(e.tag) == 'creator' and e.text), '').strip()
    publisher = next((e.text for e in opf.iter() if _local(e.tag) == 'publisher' and e.text), '').strip()
    man = {e.get('id'): _resolve(base, e.get('href')) for e in opf.iter() if _local(e.tag) == 'item'}
    spine = [man[e.get('idref')] for e in opf.iter() if _local(e.tag) == 'itemref' and e.get('idref') in man]
    chapters = []
    for p in spine:
        try:
            raw = z.read(p).decode('utf-8', 'replace')
        except KeyError:
            raw = ''
        t = _Text(); t.feed(raw)
        text = ''.join(t.out)
        chapters.append({'path': p, 'text': text, 'title': re.sub(r'\s+', ' ', t.heading).strip()[:70] or f'Section {len(chapters)+1}'})
    return title, author, publisher, chapters

FRONT = re.compile(r'^(cover|title|title page|half[- ]title|contents|table of contents|toc|copyright|dedication|epigraph|'
                   r'acknowledg\w*|also by|other books|praise|about the book|maps?|front ?matter|imprint|cast of characters|dramatis personae)\b', re.I)

MATTER = [re.compile(x, re.I) for x in (r'all rights reserved', r'\bISBN\b', r'copyright|©', r'library of congress|cataloging',
          r'published (by|in)|publishers?\b', r'first (published|edition)|edition\b', r'printed in|manufactured in',
          r'www\.|https?://', r'translated (from|by)|translation', r'cover (design|art|illustration)')] + [re.compile(r'\bInc\.|\bLtd\b|\bLLC\b|\bLimited\b')]

def is_matter(c):
    """A short section full of publishing boilerplate is never story text, wherever it sits."""
    return len(c['text']) <= 8000 and sum(1 for r in MATTER if r.search(c['text'])) >= 3

def story_start(chapters):
    """Same idea as the app: skip cover, title page, contents and other short front matter."""
    titles = [c['title'] for c in chapters]
    lim = min(len(chapters), max(6, -(-len(chapters) * 4 // 10)))
    for i in range(lim):
        c = chapters[i]
        toc_like = sum(1 for t in titles if len(t) > 3 and t in c['text']) >= 4
        if len(c['text']) < 500 or is_matter(c) or FRONT.match(c['title']) or toc_like:
            continue
        return i
    return 0

BACK = re.compile(r"^(acknowledg\w*|about the author|about the publisher|also by|other books|glossary|appendix|ars arcanum|afterword|"
                  r"author'?s note|a note from|copyright|newsletter|sign up|excerpt|preview|sneak peek|bibliography|index|notes|endnotes|"
                  r"reading group|discussion questions|back ?matter|praise)\b", re.I)

def story_end(chapters, start):
    e, lim = len(chapters), max(start + 1, int(len(chapters) * .6))
    while e - 1 >= lim and (len(chapters[e - 1]['text']) < 300 or is_matter(chapters[e - 1]) or BACK.match(chapters[e - 1]['title'])):
        e -= 1
    return max(start + 1, e)

# ---------------------------------------------------------------- name detection
STOP = set("""I A An The And But Or So If Then When While Where What Who Why How This That These Those There Here He She It They We You
His Her Hers Its Their Our Your My Me Him Them Us Mine Yours Ours Theirs One Two Three Four Five Six Seven Eight Nine Ten First Second
Third Last Next Now Yes No Not Oh Ah Well Okay OK Perhaps Maybe Still Even Just After Before Because Although Though Once Yet Nor For
With Without From Into Onto Upon About Above Below Under Over Between Through During Each Every All Some Any Many Much Most More Few
Both Either Neither Such Only Also Again Already Always Never Sometimes Soon Later Today Tomorrow Tonight Yesterday Monday Tuesday
Wednesday Thursday Friday Saturday Sunday January February March April May June July August September October November December
Chapter Part Book Prologue Epilogue Contents Mr Mrs Ms Dr Sir Madam Lady Lord St Thank Thanks Please Sorry Hello Goodbye Good Bad Let
Come Go Look See Wait Stop Don Did Do Does Was Were Is Are Am Be Been Had Has Have Will Would Could Should Can Cannot Must Might Shall
Nothing Something Everything Anything Someone Everyone Anyone Nobody Somebody Everybody Whatever Whoever However Meanwhile Instead
Besides Finally Suddenly Slowly Quickly Together Inside Outside Behind Beyond Around Across Along Toward Towards Against Among Out Up
Down Off On In At To Of By As Like Than Very Too Quite Rather Really Little Big Old New Long Great Dear Hey Hmm Ha Huh Ugh Oops Wow
Mother Father Mum Dad Mom""".split())
TITLES = set("Mr Mrs Ms Dr St Sir Lady Lord King Queen Prince Princess Captain Uncle Aunt Master Mistress Professor Father Mother "
             "Brother Sister Saint General Commander Lieutenant Sergeant Doctor".split())
PLACEPREP = set("in at to from into toward towards near across through beyond inside outside reached of".split())
SPEECH = set("said asked replied whispered shouted nodded smiled laughed answered cried muttered sighed called told turned looked "
             "shook frowned grinned".split())
TOK = re.compile(r"[^\W\d_][\w'’-]*")

def slugify(s):
    s = re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')
    return s or 'x'

NONNAME = set('American English French German Spanish Italian Russian Chinese Japanese Korean British European African Asian Arab Arabic '
              'Latin Greek Roman Dutch Swedish Norwegian Danish Finnish Irish Scottish Welsh Indian Mexican Canadian Australian Egyptian '
              'Persian Turkish Polish Portuguese Brazilian Hebrew Jewish Catholic Protestant Muslim Islamic Buddhist Hindu Western Eastern '
              'Northern Southern Inc Ltd LLC Co Corp Press Publishing Publishers Publisher Edition Editions Copyright ISBN Vintage Penguin '
              'Books Classics Library Volume Vol Chapter Part Book Prologue Epilogue Interlude Contents Index Appendix Acknowledgments '
              'Acknowledgements Dedication Foreword Preface Introduction Afterword Notes Glossary Map Maps Translator Translated Editor '
              'Edited Illustrated Cover Design OK Mr Mrs Ms Dr'.split())
ROMAN = re.compile(r'^[IVXLCDM]+$')

def detect_heuristic(texts, meta=''):
    rec = {}
    meta_w = {w for w in re.split(r"[^\w'’-]+", meta) if len(w) > 2}
    for si, t in enumerate(texts):
        toks = [('' if re.search(r"['’](re|ll|ve|m|d|t)$", m.group(), re.I) else re.sub(r"['’-]+$", '', re.sub(r"['’]s$", '', m.group())), m.start(), m.end())
                for m in TOK.finditer(t) if m.group()[0].isupper()]
        k = 0
        while k < len(toks):
            seq = [toks[k]]; j = k + 1
            while j < len(toks) and len(seq) < 4:
                gap = t[seq[-1][2]:toks[j][1]]
                if gap == ' ' or (gap == '. ' and seq[-1][0] in ('Mr', 'Mrs', 'Ms', 'Dr', 'St')):
                    seq.append(toks[j]); j += 1
                else:
                    break
            k = j
            words = [s[0] for s in seq]
            if any(not w for w in words): continue
            while words and words[0] in STOP and words[0] not in TITLES:
                words.pop(0)
            if not words or len(words) > 3: continue
            if len(words) == 1 and (words[0] in STOP or len(words[0]) < 2): continue
            if all(w.isupper() and len(w) > 1 for w in words): continue
            name = re.sub(r'^(Mr|Mrs|Ms|Dr|St) ', r'\1. ', ' '.join(words))
            start = seq[len(seq) - len(words)][1]
            before = t[max(0, start - 40):start]
            initial = bool(re.search(r'(^|[.!?:;…]["\'“”‘’()\s—–-]*)$', before)) or not before.strip()
            pw = (re.search(r'([a-z]+)\W*$', before) or [None, ''])[1]
            after = t[seq[-1][2]:seq[-1][2] + 20]
            nw = (re.match(r'^\W*([a-z]+)', after) or [None, ''])[1]
            if len(words) == 1 and (words[0] in NONNAME or words[0] in TITLES or ROMAN.match(words[0]) or words[0] in meta_w): continue
            if all(w in NONNAME or w in meta_w for w in words): continue
            r = rec.setdefault(name, {'n': 0, 'ni': 0, 'pp': 0, 'sp': 0, 'secs': set()})
            r['secs'].add(si)
            r['n'] += 1; r['ni'] += 0 if initial else 1
            r['pp'] += pw in PLACEPREP; r['sp'] += (nw in SPEECH or pw in SPEECH)
    low = {}
    for t in texts:
        for m in re.finditer(r"(?<![^\W\d_])[^\W\d_][\w'’-]*", t):
            w = m.group()
            if w[0].islower(): low[w] = low.get(w, 0) + 1
    # words that also appear in ordinary lowercase use (blade, storm, you're) are not names
    cands = sorted([(k, r) for k, r in rec.items() if r['n'] >= 3 and r['ni'] >= 2 and (len(r['secs']) >= 2 or r['n'] >= 5) and
                    (' ' in k or low.get(k.lower(), 0) + (low.get(k[:-1].lower(), 0) if k.endswith('s') else 0) < max(2, r['ni'] * .5))], key=lambda x: -x[1]['n'])[:220]
    # plurals (Blades) join their singular (Blade)
    keys = {k for k, _ in cands}
    for k, r in cands:
        if k.endswith('s') and k[:-1] in keys:
            h = next(r2 for k2, r2 in cands if k2 == k[:-1]); h['plural'] = k; h['n'] += r['n']; h['secs'] |= r['secs']; r['drop'] = True
    cands = [(k, r) for k, r in cands if not r.get('drop')]
    multi = [(k, r) for k, r in cands if ' ' in k]
    ents = {k: {'name': k, 'aliases': [k] + ([r['plural']] if r.get('plural') else []), 'r': dict(r)} for k, r in cands}
    for k, r in cands:
        if ' ' in k: continue
        hosts = [(m, mr) for m, mr in multi if k in [w for w in m.split(' ') if w.replace('.', '') not in TITLES]]
        host = None
        if len(hosts) == 1: host = hosts[0]
        elif len(hosts) > 1:
            hosts.sort(key=lambda x: -x[1]['n'])
            if hosts[0][1]['n'] >= 2 * hosts[1][1]['n']: host = hosts[0]
        if host and host[0] in ents and k in ents:
            h = ents[host[0]]; h['aliases'].append(k)
            for f in ('n', 'pp', 'sp'): h['r'][f] += r[f]
            del ents[k]
    out, used = [], set()
    for e in ents.values():
        i = slugify(e['name'])
        while i in used: i += '-2'
        used.add(i)
        place = e['r']['pp'] / e['r']['n'] >= .4 and e['r']['sp'] / e['r']['n'] < .1
        out.append({'id': i, 'name': e['name'], 'type': 'place' if place else 'character',
                    'aliases': list(dict.fromkeys(e['aliases'])), 'snapshots': [], 'portraits': []})
    return out

def detect_spacy(texts):
    import spacy
    nlp = spacy.load('en_core_web_sm', disable=['lemmatizer'])
    nlp.max_length = 3_000_000
    kinds = {'PERSON': 'character', 'GPE': 'place', 'LOC': 'place', 'FAC': 'place', 'ORG': 'group', 'NORP': 'group'}
    counts = {}
    for t in texts:
        for doc in nlp.pipe([t[i:i + 100000] for i in range(0, len(t), 100000)]):
            for ent in doc.ents:
                if ent.label_ in kinds:
                    name = re.sub(r"['’]s$", '', ent.text.strip())
                    if len(name) < 2 or name in STOP or '\n' in name: continue
                    c = counts.setdefault(name, {})
                    c[kinds[ent.label_]] = c.get(kinds[ent.label_], 0) + 1
    rows = [(n, sum(c.values()), max(c, key=c.get)) for n, c in counts.items() if sum(c.values()) >= 3]
    rows.sort(key=lambda x: -x[1])
    out, used, absorbed = [], set(), set()
    multi = [r for r in rows if ' ' in r[0]]
    for n, cnt, kind in rows[:220]:
        if n in absorbed: continue
        aliases = [n]
        if ' ' in n:
            for m, mc, mk in rows:
                if ' ' not in m and m in n.split() and m not in absorbed and sum(1 for x in multi if m in x[0].split()) == 1:
                    aliases.append(m); absorbed.add(m)
        i = slugify(n)
        while i in used: i += '-2'
        used.add(i)
        out.append({'id': i, 'name': n, 'type': kind, 'aliases': aliases, 'snapshots': [], 'portraits': []})
    return [e for e in out if e['name'] not in absorbed or len(e['aliases']) > 1]

# ---------------------------------------------------------------- mention counting
def variants(a):
    """Lowercase lore terms also match capitalised (sentence start) and simple plural forms."""
    out = [a]
    if a[:1].islower():
        c = a[0].upper() + a[1:]
        out += [c] + ([a + 's', c + 's'] if not a.endswith('s') else [])
    return out

def alias_regex(entities):
    pairs = sorted({(v, e['id']) for e in entities if not e.get('hidden')
                    for a in [e['name'], *e.get('aliases', [])] if a and len(a.strip()) > 1
                    for v in variants(a.strip())}, key=lambda x: -len(x[0]))
    amap = dict((a, i) for a, i in reversed(pairs))
    if not pairs: return None, amap
    body = '|'.join(re.escape(a).replace("'", "['’]") for a, _ in pairs)
    return re.compile(r'(?<![^\W_])(' + body + r')(?![^\W_])'), amap

def mentions(text, rx, amap):
    if not rx: return []
    out = []
    for m in rx.finditer(text):
        i = amap.get(m.group(1)) or amap.get(m.group(1).replace('’', "'"))
        if i: out.append((i, m.start(), m.end()))
    return out

LEVELS = [1, 5, 15, 40, 100]

# ---------------------------------------------------------------- local AI (Ollama)
def post_json(url, payload, timeout=900):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def excerpt(text, spans, limit):
    if len(text) <= limit: return text
    wins = []
    for _, s, e in spans:
        a, b = max(0, s - 500), min(len(text), e + 500)
        if wins and a <= wins[-1][1]: wins[-1][1] = b
        else: wins.append([a, b])
    parts, total = [], 0
    for a, b in wins:
        if total + (b - a) > limit: break
        parts.append(text[a:b]); total += b - a
    return '\n[…]\n'.join(parts) or text[:limit]

PROMPT = """You are writing a spoiler-free reader's companion for the novel "{title}".
The reader has just finished chapter {num} ("{ctitle}"). Update the profiles below using ONLY the previous profile plus this chapter.
Never mention or guess at anything that has not happened yet. Write for someone who has read exactly this far.

Entries mentioned in this chapter (id, type, names used, current profile):
{entries}
(If there are no entries, return an empty "profiles" object but still write the chapter summary.)

Chapter text:
\"\"\"
{text}
\"\"\"

Return JSON only, in this shape:
{{"chapter_summary": "2-3 sentences: what happens in this chapter (only this chapter, nothing later)",
  "profiles": {{"<id>": {{"summary": "1-2 sentences: who/what this is as of now",
  "facts": ["up to 6 short facts known so far, most important first"],
  "relations": [{{"to": "<another id from the list above>", "label": "short relation, e.g. sister of"}}],
  "appearance": "physical look if the text has described it so far, else empty string"}}}}}}
Only include entries this chapter tells us something new about. Use the exact ids given."""

def ollama_profiles(args, title, chapters, entities):
    rx, amap = alias_regex(entities)
    ents = {e['id']: e for e in entities if not e.get('hidden')}
    cache_path = args.cache or (args.out + '.cache.json')
    state = {'next': 0, 'profiles': {}, 'snaps': {}}
    if os.path.exists(cache_path):
        try:
            c = json.load(open(cache_path, encoding='utf-8'))
            if c.get('chapters') == len(chapters) and set(c.get('ids', [])) == set(ents):
                state = c; print(f'Resuming from chapter {state["next"]+1} (cache: {cache_path})')
        except Exception:
            pass
    url = args.ollama_url.rstrip('/') + '/api/generate'
    last = min(len(chapters), args.max_chapters or len(chapters))
    for ci in range(state['next'], last):
        ch = chapters[ci]
        ms = mentions(ch['text'], rx, amap)
        if len(ch['text']) < 300:
            state['next'] = ci + 1; continue
        cnt = {}
        for i, _, _ in ms: cnt[i] = cnt.get(i, 0) + 1
        top = sorted(cnt, key=lambda i: -cnt[i])[:args.per_chapter]
        lines = []
        for i in top:
            e, p = ents[i], state['profiles'].get(i, {})
            used = sorted({ch['text'][s:t] for j, s, t in ms if j == i})
            lines.append(json.dumps({'id': i, 'type': e['type'], 'names': used,
                                     'profile': {k: p[k] for k in ('summary', 'facts', 'appearance') if p.get(k)}}, ensure_ascii=False))
        prompt = PROMPT.format(title=title, num=ci + 1, ctitle=ch['title'], entries='\n'.join(lines),
                               text=excerpt(ch['text'], [m for m in ms if m[0] in top], args.max_chars))
        t0 = time.time()
        try:
            res = post_json(url, {'model': args.ollama, 'prompt': prompt, 'stream': False, 'format': 'json',
                                  'options': {'temperature': 0.2, 'num_ctx': args.ctx}})
            data = json.loads(res.get('response') or '{}')
        except Exception as ex:
            print(f'  ! chapter {ci+1}: {ex}', file=sys.stderr); data = {}
        got = (data.get('profiles') if isinstance(data, dict) else None) or {}
        cs = str(data.get('chapter_summary') or '').strip() if isinstance(data, dict) else ''
        if cs: state.setdefault('sums', {})[str(ci)] = cs
        n = 0
        for i, p in got.items():
            if i not in ents or not isinstance(p, dict): continue
            prev = state['profiles'].get(i, {})
            new = {
                'summary': str(p.get('summary') or prev.get('summary') or '').strip(),
                'facts': [str(f).strip() for f in (p.get('facts') or prev.get('facts') or []) if str(f).strip()][:6],
                'relations': [r for r in (p.get('relations') or prev.get('relations') or [])
                              if isinstance(r, dict) and r.get('to') in ents and r.get('to') != i and r.get('label')][:6],
                'appearance': str(p.get('appearance') or prev.get('appearance') or '').strip(),
            }
            if new == prev: continue
            state['profiles'][i] = new
            state['snaps'].setdefault(i, []).append({'afterChapter': ci, 'full': True, **new})
            n += 1
        state['next'] = ci + 1
        state.update(chapters=len(chapters), ids=sorted(ents))
        json.dump(state, open(cache_path, 'w', encoding='utf-8'), ensure_ascii=False)
        print(f'  chapter {ci+1}/{last}: {n} profiles updated ({time.time()-t0:.0f}s)')
    for i, snaps in state['snaps'].items():
        ents[i]['snapshots'] = snaps
    return state.get('sums', {})

# ---------------------------------------------------------------- AI cleanup of the name list
TYPES = ('character', 'place', 'group', 'term')

DISCOVER = """You are helping build a reader's index for the novel "{title}".
From the passage below, list every name and world-specific term a reader might want to look up:
characters, places, groups (organisations, families, armies, peoples) and lore terms (invented words, magic,
creatures, materials, titles, events), including lowercase words that only exist in this book's world.
Use the exact spelling from the passage. Skip ordinary English words.

Passage:
\"\"\"
{text}
\"\"\"

Return JSON only: {{"items": [{{"name": "exact text", "type": "character|place|group|term"}}]}}"""

REVIEW = """You are cleaning up an automatically built index for the novel "{title}".
Each line is one entry: its id, the names found in the text, a guessed type, how often it appears, and one example.
{entries}

Decide:
- "drop": ids that are NOT names or world-specific terms (ordinary words, sentence starters, exclamations, generic words).
- "types": corrected types, only where the guess is wrong. Types: character, place, group (organisations, families,
  armies, peoples), term (other lore: magic, objects, creatures, titles, events, invented words).
- "merge": groups of ids that are obviously the SAME thing written differently (first name and full name, with or
  without a title, a short form). Only merge when it is certain from these names and examples alone. Never merge
  different people who share a family name, and never merge because of plot twists or secret identities.
{only_merge}
Return JSON only: {{"drop": ["id"], "types": {{"id": "type"}}, "merge": [["keep_id", "other_id"]]}}"""

def ollama_json(args, prompt):
    res = post_json(args.ollama_url.rstrip('/') + '/api/generate',
                    {'model': args.ollama, 'prompt': prompt, 'stream': False, 'format': 'json',
                     'options': {'temperature': 0.1, 'num_ctx': args.ctx}})
    try:
        return json.loads(res.get('response') or '{}')
    except Exception:
        return {}

def count_name(full, name):
    rx = re.compile(r'(?<![^\W_])(' + '|'.join(re.escape(v) for v in sorted(variants(name), key=len, reverse=True)) + r')(?![^\W_])')
    return len(rx.findall(full))

def example(full, e):
    for a in sorted([e['name'], *e.get('aliases', [])], key=len, reverse=True):
        m = re.search(r'(?<![^\W_])' + re.escape(a) + r'(?![^\W_])', full)
        if m:
            a0, b0 = max(0, m.start() - 70), min(len(full), m.end() + 70)
            return re.sub(r'\s+', ' ', full[a0:b0]).strip()
    return ''

def cleanup(args, title, chapters, entities, blocked=frozenset()):
    full = '\n'.join(c['text'] for c in chapters)
    cache_path = args.out + '.cleanup-cache.json'
    cache = {}
    if os.path.exists(cache_path):
        try: cache = json.load(open(cache_path, encoding='utf-8'))
        except Exception: cache = {}
    found = {}
    last = min(len(chapters), args.max_chapters or len(chapters))
    # 1) discover names and lore terms, chapter by chapter
    for ci in range(last):
        text = chapters[ci]['text']
        if len(text) < 500: continue
        key = str(ci)
        if key not in cache:
            t0 = time.time()
            try:
                data = ollama_json(args, DISCOVER.format(title=title, text=text[:args.discover_chars]))
            except Exception as ex:
                print(f'  ! discover chapter {ci+1}: {ex}', file=sys.stderr); data = {}
            cache[key] = [it for it in (data.get('items') or []) if isinstance(it, dict)] if isinstance(data, dict) else []
            json.dump(cache, open(cache_path, 'w', encoding='utf-8'), ensure_ascii=False)
            print(f'  scanned chapter {ci+1}/{last}: {len(cache[key])} terms ({time.time()-t0:.0f}s)')
        for it in cache[key]:
            name = re.sub(r"['’]s$", '', str(it.get('name', '')).strip())
            typ = it.get('type') if it.get('type') in TYPES else 'term'
            if 2 <= len(name) <= 40 and name in text:
                found.setdefault(name, {}).setdefault(typ, 0)
                found[name][typ] += 1
    known = {a for e in entities for a in [e['name'], *e.get('aliases', [])]}
    used = {e['id'] for e in entities}
    added = 0
    for name, types in found.items():
        if name in known or name in STOP or name in blocked: continue
        if count_name(full, name) < args.min_mentions: continue
        i = slugify(name)
        while i in used: i += '-2'
        used.add(i)
        entities.append({'id': i, 'name': name, 'type': max(types, key=types.get), 'aliases': [name], 'snapshots': [], 'portraits': []})
        known.add(name); added += 1
    print(f'  added {added} names and lore terms found by the model')

    # 2) review in batches: drop non-names, fix types, merge obvious duplicates
    def apply(ents, data, allow_drop=True):
        by = {e['id']: e for e in ents}
        if allow_drop:
            for i in data.get('drop') or []:
                if i in by: by[i]['hidden'] = True
            for i, t in (data.get('types') or {}).items():
                if i in by and t in TYPES: by[i]['type'] = t
        gone = set()
        for grp in data.get('merge') or []:
            grp = [i for i in grp if i in by and i not in gone] if isinstance(grp, list) else []
            if len(grp) < 2: continue
            keep = by[grp[0]]
            for i in grp[1:]:
                o = by[i]
                keep['aliases'] = list(dict.fromkeys([*keep.get('aliases', []), o['name'], *o.get('aliases', [])]))
                keep['snapshots'] = [*keep.get('snapshots', []), *o.get('snapshots', [])]
                gone.add(i)
        return [e for e in ents if e['id'] not in gone]

    def review(ents, sort_key, only_merge):
        visible = sorted([e for e in ents if not e.get('hidden')], key=sort_key)
        for k in range(0, len(visible), args.review_batch):
            batch = [e for e in visible[k:k + args.review_batch] if any(x['id'] == e['id'] for x in ents)]
            lines = '\n'.join(json.dumps({'id': e['id'], 'names': list(dict.fromkeys([e['name'], *e.get('aliases', [])])),
                                          'type': e['type'], 'count': count_name(full, e['name']) or sum(count_name(full, a) for a in e.get('aliases', [])),
                                          'example': example(full, e)}, ensure_ascii=False) for e in batch)
            try:
                data = ollama_json(args, REVIEW.format(title=title, entries=lines,
                                   only_merge='This pass is ONLY for merges: leave "drop" and "types" empty.' if only_merge else ''))
            except Exception as ex:
                print(f'  ! review: {ex}', file=sys.stderr); continue
            if isinstance(data, dict):
                ents = apply(ents, data, allow_drop=not only_merge)
            print(f'  reviewed {min(k + args.review_batch, len(visible))}/{len(visible)}')
        return ents

    first_word = lambda e: (e['name'].split()[0].lower() if e['name'].split() else '', e['name'])
    last_word = lambda e: (e['name'].split()[-1].lower() if e['name'].split() else '', e['name'])
    entities = review(entities, first_word, False)
    entities = review(entities, last_word, True)
    print(f'  cleanup done: {sum(1 for e in entities if not e.get("hidden"))} entries kept, {sum(1 for e in entities if e.get("hidden"))} hidden')
    return entities

# ---------------------------------------------------------------- portraits (Stable Diffusion)
def portrait_prompt(e, snap, title):
    look = snap.get('appearance') or ''
    who = (snap.get('summary') or '').split('.')[0]
    if e['type'] == 'place':
        return f'{e["name"]}, {look or who}, fantasy landscape illustration from the novel "{title}", painterly, atmospheric light, no text'
    return (f'portrait of {e["name"]}, {look}, {who}, character from the novel "{title}", painterly illustrated head and shoulders, '
            f'trading card art, soft dramatic light, no text').replace(', ,', ',')

def sd_portraits(args, title, chapters, entities):
    rx, amap = alias_regex(entities)
    totals = {}
    for ch in chapters:
        for i, _, _ in mentions(ch['text'], rx, amap): totals[i] = totals.get(i, 0) + 1
    pick = [e for e in sorted(entities, key=lambda e: -totals.get(e['id'], 0))
            if not e.get('hidden') and e['type'] in ('character', 'place') and totals.get(e['id'])][:args.portrait_top]
    url = args.sd.rstrip('/') + '/sdapi/v1/txt2img'
    for e in pick:
        snaps = [s for s in e.get('snapshots', []) if s.get('appearance')] or e.get('snapshots', [])[:1]
        chosen, last_look = [], None
        for s in snaps:
            if s.get('appearance') != last_look:
                chosen.append(s); last_look = s.get('appearance')
        chosen = chosen[:args.portraits_per_entity] or [{'afterChapter': None}]
        e['portraits'] = []
        for s in chosen:
            prompt = portrait_prompt(e, s, title)
            s['portraitPrompt'] = prompt
            try:
                res = post_json(url, {'prompt': prompt, 'negative_prompt': 'text, watermark, signature, blurry, deformed',
                                      'steps': args.steps, 'width': 512, 'height': 640, 'cfg_scale': 6})
                png = base64.b64decode(res['images'][0].split(',')[-1])
                e['portraits'].append({**({'afterChapter': s['afterChapter']} if s.get('afterChapter') is not None else {'level': 1}),
                                       'src': to_data_url(png)})
                print(f'  portrait: {e["name"]} (after chapter {s.get("afterChapter")})')
            except Exception as ex:
                print(f'  ! portrait {e["name"]}: {ex}', file=sys.stderr)

def to_data_url(png):
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(png)).convert('RGB'); im.thumbnail((448, 560))
        b = io.BytesIO(); im.save(b, 'JPEG', quality=82)
        return 'data:image/jpeg;base64,' + base64.b64encode(b.getvalue()).decode()
    except Exception:
        return 'data:image/png;base64,' + base64.b64encode(png).decode()

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description='Build a Lorebook lore file from an EPUB.')
    ap.add_argument('epub')
    ap.add_argument('-o', '--out', help='output file (default: <book>.lore.json)')
    ap.add_argument('--entities', help='start from a lore file exported from the app (keeps your name edits)')
    ap.add_argument('--detector', choices=['auto', 'heuristic', 'spacy'], default='auto')
    ap.add_argument('--ollama', metavar='MODEL', help='write AI profiles with this local Ollama model, e.g. qwen2.5:7b')
    ap.add_argument('--ollama-url', default='http://127.0.0.1:11434')
    ap.add_argument('--cleanup', action='store_true', help='let the model fix the name list: merge duplicates, fix types, '
                    'hide false hits and add lore terms (needs --ollama)')
    ap.add_argument('--no-profiles', action='store_true', help='with --cleanup: only clean the list, skip the profiles')
    ap.add_argument('--discover-chars', type=int, default=9000, help='characters per chapter the model scans for terms')
    ap.add_argument('--min-mentions', type=int, default=3, help='a discovered term must appear at least this often')
    ap.add_argument('--review-batch', type=int, default=60, help='entries per review call')
    ap.add_argument('--ctx', type=int, default=16384, help='model context size in tokens')
    ap.add_argument('--max-chars', type=int, default=40000, help='max chapter characters sent per call')
    ap.add_argument('--per-chapter', type=int, default=12, help='max entries updated per chapter')
    ap.add_argument('--max-chapters', type=int, help='stop after N chapters (for testing)')
    ap.add_argument('--start', type=int, help='0-based section where the story starts (default: detect)')
    ap.add_argument('--cache', help='progress cache file, so long books can resume')
    ap.add_argument('--sd', metavar='URL', help='Stable Diffusion WebUI API, e.g. http://127.0.0.1:7860')
    ap.add_argument('--portrait-top', type=int, default=15, help='portraits for the N most-mentioned entries')
    ap.add_argument('--portraits-per-entity', type=int, default=2)
    ap.add_argument('--steps', type=int, default=25)
    args = ap.parse_args()
    args.out = args.out or re.sub(r'\.epub$', '', args.epub, flags=re.I) + '.lore.json'

    title, author, publisher, all_chapters = read_epub(args.epub)
    start = args.start if args.start is not None else story_start(all_chapters)
    print(f'{title} - {len(all_chapters)} sections, story starts at section {start+1} ("{all_chapters[start]["title"]}")')
    # front matter stays in the list (so chapter numbers match the app) but is blanked out for analysis
    end = story_end(all_chapters, start)
    if end < len(all_chapters): print(f'Back matter from section {end+1} is skipped')
    chapters = [c if start <= i < end and not is_matter(c) else {**c, 'text': ''} for i, c in enumerate(all_chapters)]

    if args.entities:
        src = json.load(open(args.entities, encoding='utf-8'))
        src = src.get('lore', src)
        user_blocked, user_added = src.get('blocked', []), src.get('added', [])
        entities = [{k: v for k, v in e.items() if k in ('id', 'name', 'type', 'aliases', 'hidden', 'rarity', 'snapshots', 'portraits')}
                    for e in src['entities']]
        if args.ollama:
            for e in entities: e['snapshots'] = []
        print(f'Using {len(entities)} entries from {args.entities}')
    else:
        use_spacy = args.detector == 'spacy'
        if args.detector == 'auto':
            try:
                import spacy; spacy.load('en_core_web_sm'); use_spacy = True
            except Exception:
                use_spacy = False
        entities = detect_spacy([c['text'] for c in chapters]) if use_spacy else detect_heuristic([c['text'] for c in chapters], f'{author} {publisher}')
        print(f'Detected {len(entities)} names with {"spaCy" if use_spacy else "the built-in heuristic"}')

    if not args.entities:
        user_blocked, user_added = [], []
    summaries = {}
    if args.cleanup:
        if not args.ollama:
            sys.exit('--cleanup needs a model: add --ollama MODEL, e.g. --ollama qwen2.5:7b')
        print(f'Cleaning up the name list with {args.ollama} …')
        entities = cleanup(args, title, chapters, entities, set(user_blocked))
    if args.ollama and not args.no_profiles:
        print(f'Writing profiles with {args.ollama} …')
        summaries = ollama_profiles(args, title, chapters, entities)
    if args.sd:
        print('Generating portraits …')
        sd_portraits(args, title, chapters, entities)

    lore = {'format': 'lorebook', 'version': 1, 'source': 'lore.py' + (f' + {args.ollama}' if args.ollama else ''),
            'book': {'title': title, 'author': author, 'chapters': len(chapters), 'chapterTitles': [c['title'] for c in chapters]},
            'entities': entities, 'chapterSummaries': summaries, 'blocked': user_blocked, 'added': user_added}
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(lore, f, ensure_ascii=False, indent=1)
    print(f'Wrote {args.out}')

if __name__ == '__main__':
    main()
