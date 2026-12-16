#!/usr/bin/env python3
"""
lore.py - AI for Lorebook: build spoiler-free lore files from an EPUB, or run a local bridge so the
app can use your Claude subscription while you read.

THE BRIDGE (recommended): the app talks to this script, this script talks to Claude Code.
  python lore.py serve                             # uses your Claude subscription via "claude -p"
  python lore.py serve --model sonnet --daily 80   # better model, at most 80 calls a day
  python lore.py serve --backend ollama --model qwen2.5:7b   # free, local
  Then in the app: AI -> "Claude subscription (bridge)" -> paste the pairing code it prints.

BATCH LORE FILES:
  python lore.py book.epub                                   # names only (fast, no AI)
  python lore.py book.epub --backend claude --cleanup        # Claude subscription: clean the name list + profiles
  python lore.py book.epub --backend claude --max-calls 15   # stop after 15 calls; run again later to continue
  python lore.py book.epub --ollama qwen2.5:7b               # local Ollama model (same as --backend ollama --model ...)
  python lore.py book.epub --backend api                     # Claude API, needs ANTHROPIC_API_KEY (billed per use)
  python lore.py book.epub --entities my.lore.json --backend claude   # reuse a name list you cleaned up in the app
  python lore.py book.epub --sd http://127.0.0.1:7860        # + portraits from a local Stable Diffusion (A1111/Forge)
  Then in the app: open the book -> Settings -> "Import lore or backup".

Staying inside your Claude plan's limits (backend "claude"):
  * every call counts against the same 5-hour and weekly limits as your normal Claude chats;
  * --max-calls (per run) and --daily (per day, shared with the bridge) stop the script cleanly first;
  * if Claude reports that a usage limit is reached, the script stops, saves its progress and resumes next run;
  * ANTHROPIC_API_KEY is removed from the environment for "claude -p", so it can never bill an API key;
  * keep "extra usage"/usage credits switched off in your Claude settings so a limit means a pause, not a bill.

Spoiler safety: the book is processed chapter by chapter. Each profile update is saved as a snapshot
tagged "afterChapter": N, built only from chapters 0..N, and the app only shows it once you finish chapter N.

Only the Python standard library is required. Optional extras:
  pip install spacy && python -m spacy download en_core_web_sm   (better name detection)
  pip install pillow                                              (smaller JPEG portraits)
"""
import argparse, base64, html, json, os, re, sys, time, urllib.error, urllib.request, zipfile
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

FRONT = re.compile(r'^(introduction|foreword|preface|prefatory note|translator[\'\u2019]?s? (note|preface|introduction|afterword)|a note on (the )?(text|translation|names)|note on (the )?(text|translation|names)|about (the|this) (translation|edition)|editor[\'\u2019]?s? (note|introduction)|chronology|cover|title|title page|half[- ]title|contents|table of contents|toc|copyright|dedication|epigraph|'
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

# ---------------------------------------------------------------- AI backends
# ollama : a local model, free (needs Ollama running)
# claude : your Claude subscription through Claude Code ("claude -p"); counts against your plan's limits, no extra cost
# api    : the Claude API with ANTHROPIC_API_KEY; billed per use
def post_json(url, payload, timeout=900, headers=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json', **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

class LimitReached(Exception):
    """The call budget for this run, the daily budget or the plan's usage limit was reached. Stop cleanly, resume later."""

SYSTEM = ("You are Lorebook, a spoiler-free reading companion. You only know what is in the text you are given. "
          "Never use outside knowledge of this book, its sequels, adaptations or author, even if you recognise it, "
          "and never hint at anything that has not happened yet in the given text. Reply with JSON only when asked for JSON.")
LIMIT_WORDS = re.compile(r'usage limit|rate limit|limit reached|hit your limit|out of (extra )?usage|quota|resets? (at|in)|too many requests|credit balance', re.I)
DEFAULT_MODEL = {'ollama': 'qwen2.5:7b', 'claude': 'haiku', 'api': 'claude-haiku-5-5'}
USAGE_FILE = os.path.join(os.path.expanduser('~'), '.lorebook-usage.json')

def parse_json(text):
    """The model's reply as a dict: tolerant of code fences and text around the object."""
    if isinstance(text, dict): return text
    t = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', str(text or '').strip())
    try: return json.loads(t)
    except Exception: pass
    a, b = t.find('{'), t.rfind('}')
    if a >= 0 and b > a:
        try: return json.loads(t[a:b + 1])
        except Exception: pass
    return {}

def usage_today(add=0, cost=0.0):
    """Calls made today by lore.py (batch runs and the bridge share this count)."""
    day = time.strftime('%Y-%m-%d')
    try: u = json.load(open(USAGE_FILE, encoding='utf-8'))
    except Exception: u = {}
    if u.get('day') != day: u = {'day': day, 'calls': 0, 'cost_est': 0.0}
    if add or cost:
        u['calls'] += add; u['cost_est'] = round(u.get('cost_est', 0) + cost, 4)
        try: json.dump(u, open(USAGE_FILE, 'w', encoding='utf-8'))
        except Exception: pass
    return u

class Budget:
    def __init__(self, per_run, per_day, label='this run'):
        self.per_run, self.per_day, self.used, self.label = per_run, per_day, 0, label
    def check(self):
        if self.per_run and self.used >= self.per_run:
            raise LimitReached(f'{self.label}\'s budget of {self.per_run} AI calls is used up')
        if self.per_day and usage_today()['calls'] >= self.per_day:
            raise LimitReached(f'today\'s budget of {self.per_day} AI calls is used up')
    def spend(self, cost=0.0):
        self.used += 1; usage_today(1, cost)

def claude_cli(prompt, system, model, timeout=900):
    """One call through Claude Code with your subscription. Runs in an empty folder with tools denied, so it only reads the prompt."""
    import shutil, subprocess, tempfile
    exe = shutil.which('claude') or shutil.which('claude.cmd')
    if not exe:
        raise SystemExit('Claude Code was not found. Install it (https://code.claude.com), run "claude" once and log in with your Claude account.')
    env = {k: v for k, v in os.environ.items() if k not in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')}  # never bill an API key by accident
    cmd = [exe, '-p', 'Follow the instructions in the input exactly.', '--output-format', 'json',
           '--model', model, '--permission-mode', 'dontAsk', '--system-prompt', system]
    with tempfile.TemporaryDirectory(prefix='lorebook-') as cwd:
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding='utf-8', timeout=timeout, cwd=cwd, env=env)
    out = (p.stdout or '').strip()
    try: res = json.loads(out)
    except Exception: res = {'is_error': True, 'result': out or p.stderr}
    text = str(res.get('result') or '')
    if res.get('is_error') or p.returncode != 0:
        msg = (text or p.stderr or 'unknown error').strip()[:300]
        if LIMIT_WORDS.search(msg): raise LimitReached('Claude usage limit reached: ' + msg)
        raise RuntimeError('claude -p failed: ' + msg)
    return text, float(res.get('total_cost_usd') or 0)

def anthropic_api(prompt, system, model, max_tokens=4096):
    key = os.environ.get('ANTHROPIC_API_KEY')
    if not key: raise SystemExit('--backend api needs the ANTHROPIC_API_KEY environment variable (a Claude Console key; billed per use).')
    try:
        res = post_json('https://api.anthropic.com/v1/messages',
                        {'model': model, 'max_tokens': max_tokens, 'system': system, 'messages': [{'role': 'user', 'content': prompt}]},
                        headers={'x-api-key': key, 'anthropic-version': '2023-06-01'})
    except urllib.error.HTTPError as ex:
        body = ex.read().decode(errors='replace')[:300]
        if ex.code == 429 or LIMIT_WORDS.search(body): raise LimitReached('API limit: ' + body)
        raise RuntimeError(f'API error {ex.code}: {body}')
    return ''.join(b.get('text', '') for b in res.get('content', []) if b.get('type') == 'text'), 0.0

def llm(args, prompt, system=SYSTEM, want_json=True, max_tokens=4096):
    """Send one prompt to the chosen backend. Returns (text, cost_estimate). Raises LimitReached when a budget is hit."""
    args.budget.check()
    if args.backend == 'ollama':
        res = post_json(args.ollama_url.rstrip('/') + '/api/generate',
                        {'model': args.model, 'system': system, 'prompt': prompt, 'stream': False, **({'format': 'json'} if want_json else {}),
                         'options': {'temperature': 0.2, 'num_ctx': args.ctx}})
        text, cost = res.get('response') or '', 0.0
    elif args.backend == 'claude':
        text, cost = claude_cli(prompt, system, args.model)
    else:
        text, cost = anthropic_api(prompt, system, args.model, max_tokens)
    args.budget.spend(cost)
    return text, cost

def llm_json(args, prompt):
    return parse_json(llm(args, prompt)[0])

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
    last = min(len(chapters), args.max_chapters or len(chapters))
    try:
        profile_loop(args, title, chapters, ents, rx, amap, state, cache_path, last)
    except LimitReached as ex:
        print(f'\nStopped: {ex}.\nEverything so far is saved. Run the same command again later to continue from chapter {state["next"]+1}.')
        args.stopped = True
    for i, snaps in state['snaps'].items():
        ents[i]['snapshots'] = snaps
    return state.get('sums', {})

def profile_loop(args, title, chapters, ents, rx, amap, state, cache_path, last):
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
            data = llm_json(args, prompt)
        except LimitReached:
            raise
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
        print(f'  chapter {ci+1}/{last}: {n} profiles updated ({time.time()-t0:.0f}s, {args.budget.used} calls this run)')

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
                data = llm_json(args, DISCOVER.format(title=title, text=text[:args.discover_chars]))
            except LimitReached:
                raise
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
                data = llm_json(args, REVIEW.format(title=title, entries=lines,
                                   only_merge='This pass is ONLY for merges: leave "drop" and "types" empty.' if only_merge else ''))
            except LimitReached:
                raise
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
    add_ai_args(ap)
    ap.add_argument('--ai', action='store_true', help='write AI profiles and chapter summaries (implied by --backend/--ollama)')
    ap.add_argument('--max-calls', type=int, default=None, help='stop after this many AI calls in this run (default: 25 for claude, none otherwise)')
    ap.add_argument('--cleanup', action='store_true', help='let the model fix the name list: merge duplicates, fix types, '
                    'hide false hits and add lore terms')
    ap.add_argument('--no-profiles', action='store_true', help='with --cleanup: only clean the list, skip the profiles')
    ap.add_argument('--discover-chars', type=int, default=9000, help='characters per chapter the model scans for terms')
    ap.add_argument('--min-mentions', type=int, default=3, help='a discovered term must appear at least this often')
    ap.add_argument('--review-batch', type=int, default=60, help='entries per review call')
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
    use_ai = setup_ai(args) or args.ai
    if (args.ai or args.cleanup) and not args.backend:
        sys.exit('Choose an AI backend: --backend claude (your subscription), --backend api or --ollama MODEL')
    if args.backend == 'claude' and args.max_calls is None: args.max_calls = 25
    args.budget = Budget(args.max_calls, args.daily)
    args.stopped = False
    if use_ai: print(f'AI: {args.backend} · model {args.model} · budget {args.max_calls or "unlimited"} calls this run, '
                     f'{args.daily or "unlimited"} a day ({usage_today()["calls"]} used today)')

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
        if use_ai and not args.no_profiles:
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
        print(f'Cleaning up the name list with {args.model} …')
        try:
            entities = cleanup(args, title, chapters, entities, set(user_blocked))
        except LimitReached as ex:
            print(f'\nStopped during cleanup: {ex}.\nProgress is cached. Run the same command again later to continue.')
            args.stopped = True
    if use_ai and not args.no_profiles and not args.stopped:
        print(f'Writing profiles with {args.model} …')
        summaries = ollama_profiles(args, title, chapters, entities)
    if args.sd:
        print('Generating portraits …')
        sd_portraits(args, title, chapters, entities)

    lore = {'format': 'lorebook', 'version': 1, 'source': 'lore.py' + (f' + {args.backend}:{args.model}' if use_ai else ''),
            'book': {'title': title, 'author': author, 'chapters': len(chapters), 'chapterTitles': [c['title'] for c in chapters]},
            'entities': entities, 'chapterSummaries': summaries, 'blocked': user_blocked, 'added': user_added}
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(lore, f, ensure_ascii=False, indent=1)
    print(f'Wrote {args.out}' + (' (partial: run again later to continue)' if args.stopped else ''))
    if use_ai: print(f'AI calls this run: {args.budget.used} · today: {usage_today()["calls"]}')

def add_ai_args(ap):
    ap.add_argument('--backend', choices=['claude', 'api', 'ollama'], help='claude = your Claude subscription via Claude Code; '
                    'api = Claude API (ANTHROPIC_API_KEY, billed); ollama = local model')
    ap.add_argument('--model', help='model: claude backend haiku|sonnet|opus (default haiku), api e.g. claude-haiku-5-5, ollama e.g. qwen2.5:7b')
    ap.add_argument('--ollama', metavar='MODEL', help='shortcut for --backend ollama --model MODEL')
    ap.add_argument('--ollama-url', default='http://127.0.0.1:11434')
    ap.add_argument('--daily', type=int, default=None, help='max AI calls per day, shared by batch runs and the bridge (default: 120 for claude)')
    ap.add_argument('--ctx', type=int, default=16384, help='Ollama context size in tokens')

def setup_ai(args):
    if args.ollama: args.backend, args.model = 'ollama', args.model or args.ollama
    if not args.backend: return False
    args.model = args.model or DEFAULT_MODEL[args.backend]
    if args.daily is None and args.backend == 'claude': args.daily = 120
    if args.backend == 'claude' and os.environ.get('ANTHROPIC_API_KEY'):
        print('Note: ANTHROPIC_API_KEY is set, but it is ignored for --backend claude so your subscription is used, not the API.')
    return True

# ---------------------------------------------------------------- bridge: the app's AI goes through here
def serve(argv):
    import secrets, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ap = argparse.ArgumentParser(prog='lore.py serve', description='Local AI bridge for the Lorebook app.')
    add_ai_args(ap)
    ap.add_argument('--port', type=int, default=8787)
    ap.add_argument('--max-calls', type=int, default=None, help='stop answering after this many calls in this session (default: 60 for claude)')
    ap.add_argument('--max-chars', type=int, default=120000, help='refuse prompts longer than this')
    ap.add_argument('--new-code', action='store_true', help='make a new pairing code')
    ap.add_argument('--tunnel', action='store_true', help='also open a Cloudflare quick tunnel, so your phone can reach the bridge (needs cloudflared)')
    args = ap.parse_args(argv)
    if not args.backend: args.backend = 'claude'
    setup_ai(args)
    if args.backend == 'claude' and args.max_calls is None: args.max_calls = 60
    args.budget = Budget(args.max_calls, args.daily, 'this bridge session')
    cfg_path = os.path.join(os.path.expanduser('~'), '.lorebook-bridge.json')
    try: cfg = json.load(open(cfg_path, encoding='utf-8'))
    except Exception: cfg = {}
    if args.new_code or not cfg.get('code'):
        cfg['code'] = '-'.join(secrets.token_hex(2) for _ in range(3))
        json.dump(cfg, open(cfg_path, 'w', encoding='utf-8'))
    code, lock = cfg['code'], threading.Lock()
    if args.backend == 'claude':
        import shutil
        if not (shutil.which('claude') or shutil.which('claude.cmd')):
            sys.exit('Claude Code was not found. Install it (https://code.claude.com), run "claude" once and log in with your Claude account.')

    tunnel = {}
    def start_tunnel():
        # a free Cloudflare quick tunnel gives the bridge a temporary https address that phones can reach
        import shutil, subprocess
        exe = shutil.which('cloudflared') or shutil.which('cloudflared.exe')
        if not exe:
            for c in (r'C:\Program Files (x86)\cloudflared\cloudflared.exe', r'C:\Program Files\cloudflared\cloudflared.exe'):
                if os.path.exists(c): exe = c; break
        if not exe:
            print('  Tunnel: cloudflared is not installed. On Windows run:  winget install --id Cloudflare.cloudflared')
            return
        try:
            proc = subprocess.Popen([exe, 'tunnel', '--no-autoupdate', '--url', f'http://localhost:{args.port}'],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
        except Exception as ex:
            print(f'  Tunnel: could not start cloudflared ({ex})'); return
        tunnel['proc'] = proc
        def watch():
            for line in proc.stdout:
                m = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', line)
                if m and not tunnel.get('url'):
                    tunnel['url'] = m.group(0)
                    print(f'''
  Phone address: {tunnel['url']}
  Open Lorebook on this computer once and it is synced to your phone automatically.
''')
        threading.Thread(target=watch, daemon=True).start()

    def status():
        u = usage_today()
        return {'ok': True, 'app': 'lorebook-bridge', 'version': 2, 'backend': args.backend, 'model': args.model,
                'calls_run': args.budget.used, 'max_calls': args.max_calls, 'calls_today': u['calls'], 'daily': args.daily,
                'public': tunnel.get('url', '')}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def cors(self):
            self.send_header('Access-Control-Allow-Origin', self.headers.get('Origin') or '*')
            self.send_header('Vary', 'Origin')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Lorebook-Code')
            self.send_header('Access-Control-Allow-Private-Network', 'true')
        def reply(self, code_, obj):
            b = json.dumps(obj).encode()
            self.send_response(code_); self.cors()
            self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
            self.end_headers(); self.wfile.write(b)
        def do_OPTIONS(self):
            self.send_response(204); self.cors(); self.send_header('Content-Length', '0'); self.end_headers()
        def authed(self):
            if self.headers.get('X-Lorebook-Code', '').strip().lower() == code: return True
            self.reply(401, {'ok': False, 'error': 'code', 'message': 'Wrong or missing pairing code. Copy it from the bridge window.'})
            return False
        def do_GET(self):
            if self.path.startswith('/health'):
                if not self.authed(): return
                return self.reply(200, status())
            self.reply(404, {'ok': False})
        def do_POST(self):
            if not self.path.startswith('/llm'): return self.reply(404, {'ok': False})
            if not self.authed(): return
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8'))
                prompt, system = str(req.get('prompt') or ''), str(req.get('system') or SYSTEM)
            except Exception:
                return self.reply(400, {'ok': False, 'error': 'bad', 'message': 'Bad request'})
            if not prompt or len(prompt) + len(system) > args.max_chars:
                return self.reply(413, {'ok': False, 'error': 'size', 'message': f'Prompt is empty or longer than {args.max_chars} characters'})
            task = str(req.get('task') or 'call')[:30]
            with lock:  # one call at a time: kinder to your limits
                t0 = time.time()
                try:
                    text, cost = llm(args, prompt, system, bool(req.get('json')), int(req.get('max_tokens') or 4096))
                except LimitReached as ex:
                    print(f'  limit: {ex}')
                    return self.reply(429, {**status(), 'ok': False, 'error': 'limit', 'message': str(ex)})
                except SystemExit as ex:
                    return self.reply(500, {'ok': False, 'error': 'setup', 'message': str(ex)})
                except Exception as ex:
                    print(f'  error: {ex}')
                    return self.reply(502, {'ok': False, 'error': 'model', 'message': str(ex)[:300]})
            print(f'  {time.strftime("%H:%M:%S")} {task}: {time.time()-t0:.0f}s · {args.budget.used}/{args.max_calls or "∞"} this session · {usage_today()["calls"]}/{args.daily or "∞"} today')
            self.reply(200, {**status(), 'ok': True, 'text': text, 'cost_est': cost})

    srv = ThreadingHTTPServer(('127.0.0.1', args.port), H)
    print(f'''
Lorebook AI bridge is running.
  Backend : {args.backend} · model {args.model}
  Budget  : {args.max_calls or "unlimited"} calls this session, {args.daily or "unlimited"} a day ({usage_today()["calls"]} used today)
  Address : http://127.0.0.1:{args.port}

  Pairing code:  {code}

In Lorebook: AI -> Claude subscription (bridge) -> paste the code. Keep this window open while you read.
Press Ctrl+C to stop.''')
    if args.tunnel: start_tunnel()
    try: srv.serve_forever()
    except KeyboardInterrupt: print('\nBridge stopped.')
    finally:
        if tunnel.get('proc'):
            try: tunnel['proc'].terminate()
            except Exception: pass

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'serve': serve(sys.argv[2:])
    else: main()
