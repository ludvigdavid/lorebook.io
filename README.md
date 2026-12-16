# Lorebook

Fantasy reading, powered by AI. Zero spoilers.

An ebook reader (EPUB, MOBI, AZW3) with an AI Wikibuilder that reads along with you, and only as far as you have. It builds a spoiler-free wiki of the book, with a page for every character, place and lore term that grows chapter by chapter, answers questions about the book, writes recaps, and turns everything into collectible cards. It also works without AI, using built-in rules.

## AI: quick start with your Claude subscription

1. Install [Claude Code](https://code.claude.com), run `claude` once and log in with your Claude account (Pro or Max).
2. Download `lore.py` and run it (Python 3.9+, nothing else to install):

```
python lore.py serve
```

3. In Lorebook: **Connect AI → Claude subscription**, paste the pairing code the bridge printed, press **Test connection**.
4. Read. The Wikibuilder reads along a couple of pages ahead of you (one small call per page) and keeps the wiki ready: notes per name, chapter summaries and names the rules missed. With Claude, that's many small calls per book, so mind your limits. Use **Ask** in the top bar, **Ask AI** on selected text, **Update with AI** on a card and **Write a recap** in Story so far.

Keep the bridge window open while you read. To use it from your phone too, install cloudflared (`winget install --id Cloudflare.cloudflared`) and start the bridge with `python lore.py serve --tunnel`: it gets a temporary https address, and once Lorebook is open on the computer (signed in), the address syncs to your phone. Chrome may ask to let the site reach devices on your local network: allow it. Safari may refuse to talk to a local helper at all; use Chrome, Edge or Firefox.

### Staying inside your plan's limits

- Everything goes through `claude -p`, which counts against the same 5-hour and weekly limits as your Claude chats. There is no extra cost.
- Three limits stop it first: the app's own daily call limit (AI settings, default 60), the bridge's session limit (`--max-calls`, default 60) and its daily limit (`--daily`, default 120, shared with batch runs).
- If Claude reports a usage limit, the bridge stops answering and the app pauses. Later, **Catch up** in the AI menu continues where it stopped.
- The bridge removes `ANTHROPIC_API_KEY` from the environment, so Claude Code can never bill an API key by mistake.
- Keep *extra usage* / usage credits switched off in your Claude settings, so reaching a limit means a pause, not a bill.
- The model is chosen on the bridge: `--model haiku` (default, lightest on your limits) or `--model sonnet` (better, uses more).

### Other engines

- **Ollama** (free, on your computer): start Ollama with `OLLAMA_ORIGINS="*"`, then choose Ollama in the app and give the model name.
- **Claude API key** (pay per use, works without a helper): paste a Console key in the app. It is stored only in that browser and sent only to Anthropic. Set a spending limit in the Console.
- The bridge can front any of them: `python lore.py serve --backend ollama --model qwen2.5:7b`.

### How the Wikibuilder reads, spoiler-free

**In the background, page by page.** The Wikibuilder reads about a page of text at a time (≈1,000 characters), a couple of pages ahead of you, and does one small thing: it notes what that page tells us about each name on it, in a few short facts. Each note is saved at the paragraph where the name appears, so it only shows once you've read that far. At the end of a chapter it writes a 2-3 sentence chapter summary from the notes.

**When you tap a name**, the notes you've reached are turned into one or two plain sentences ("a quick reminder from a friend"). That's one small call, cached until something new comes up, so the next tap is instant. The card shows every note with the chapter it came from.

Small, simple tasks suit small local models much better than reading a whole chapter at once. If you tap a name on a page the Wikibuilder hasn't reached yet, that page is read first and the popup shows what's known meanwhile. **Prepare wiki** on a book card reads the whole book this way in advance.

## Files

- `index.html` — the whole app in one file. Open it in a browser, host it for free (GitHub Pages, Cloudflare Pages), or use the published Claude link.
- `lore.py` — optional script that adds AI-written profiles and portraits to a book. Needs Python 3.9+, nothing else.

## How it works

1. **Add an EPUB** (DRM-free). The app finds names by itself and highlights them in the text.
2. **Tap a name** to see what you know so far: its first appearance, latest mentions, and (with a lore file) a written profile.
3. **Cards unlock** the first time a name appears in text you've read, and **level up** at 1 / 5 / 15 / 40 / 100 mentions. Chapters, quotes and achievements give XP.
4. **Fix names** in Codex → a card → *Edit entry* (rename, add other names, merge duplicates, hide false hits), or *Add entry* for anything it missed.

Spoiler rules:
- Progress only moves forward in the chapter you're reading. If you jump ahead from Contents, nothing counts until you press *Mark as read up to here*.
- Profiles are tied to chapters ("known after chapter 7") and only appear once you've finished that chapter.
- Rarity and the "undiscovered" count can hint at who matters, so both can be turned off in Settings.

## Reading tools

- **Highlight:** select text, then pick one of four colours. Tap a highlight to change its colour or remove it.
- **Save quote / Copy / Look up:** in the same toolbar. Look up shows an English dictionary entry, with a Wikipedia summary one tap away (it can spoil fictional names, so it's never shown automatically).
- **Story so far:** in Contents. Finished chapters show a short written summary (written by the AI as you read, or from a lore file), plus who and what each chapter introduced and your highlights. Unfinished chapters never show a summary.
- **Bookmarks:** the bookmark button in the top bar. Bookmarks, highlights and quotes are listed in the Codex, and bookmarks also at the top of Contents.
- **Turning pages:** tap blank space at the sides, use the ‹ › buttons under the page, swipe on a phone, or use the arrow keys. Tapping text never turns the page.

## Whole-book lore files (batch)

Instead of reading along, `lore.py` can process a whole book up front and write a lore file to import:

```
python lore.py "My Book.epub" --backend claude --cleanup --max-calls 20   # Claude subscription, 20 calls per run
python lore.py "My Book.epub" --entities my-book.lore.json --ollama qwen2.5:7b   # local model
```

With `--backend claude`, each run stops after `--max-calls` (default 25) or when Claude reports a limit, saves its progress, and continues where it left off the next time you run the same command.

   Without `--entities` it detects names itself (with spaCy if installed, otherwise the same method as the app).

   Add `--cleanup` to let the model fix the name list first: it scans each chapter for names and lore terms (lowercase ones like *highstorm* too), hides things that aren't names, corrects types (character / place / group / lore) and merges obvious duplicates such as a first name and a full name. It only merges what is clear from the names themselves, never secret identities. Use `--cleanup --no-profiles` to only clean the list.
4. In the app: open the book → Settings → *Import lore or backup*.

Long books take a while on a home PC. The script saves its progress after every chapter, so you can stop it and run the same command again to continue. Use `--max-chapters 3` to test first.

## Portraits

You have three options, and you can mix them:

- **By hand:** open a card → *Copy image prompt* → paste it into any image generator → *Upload portrait*. Pick a level, so the card's picture can change as the character develops.
- **Automatically, locally:** with Stable Diffusion WebUI (AUTOMATIC1111 or Forge) running with its API enabled (`--api`), add `--sd http://127.0.0.1:7860` to the command above. Portraits are drawn from each chapter's description, so they can't spoil anything.
- **Later, another service:** the lore file format has a `portraits` list per entry (`{"afterChapter": 4, "src": "data:image/jpeg;base64,…"}` or `{"level": 3, "src": …}`), so any generator can fill it.

## Lore file format (v1)

```json
{"format":"lorebook","version":1,
 "book":{"title":"…","chapters":42},
 "entities":[{"id":"mira","name":"Mira Vale","type":"character","aliases":["Mira"],
   "rarity":"legendary",
   "snapshots":[{"afterChapter":0,"summary":"…","facts":["…"],"relations":[{"to":"tobin","label":"apprentice of"}],"appearance":"…"}],
   "portraits":[{"afterChapter":0,"src":"data:image/…"}]}]}
```

`type` is one of `character`, `place`, `term`, `group`. Chapter numbers are 0-based and count every section in the EPUB (cover and title pages included), in the same order as the app's Contents.

## Notes

- Books, progress and portraits live in your browser's storage (IndexedDB). Use Settings → *Export backup* to move them to another device.
- The automatic name finder is tuned for English. Swedish and other languages work, but expect more false hits to hide.

## Credits

`words.txt` (ordinary English words, used so everyday words are never added to the wiki) comes from the SUBTLEX-US word frequencies via the `subtlex-word-frequencies` package (ISC licence).

`mobi.js` (reading MOBI, AZW and AZW3) is the MOBI parser from [foliate-js](https://github.com/johnfactotum/foliate-js) by John Factotum, MIT licence (see `LICENSE-foliate.txt`).
