# Lorebook reader

A personal EPUB reader that tracks characters, places and lore without spoilers, and turns them into collectible cards.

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
- **Story so far:** in Contents. Finished chapters show a short written summary (from a lore file made with `--ollama`), plus who and what each chapter introduced and your highlights. Unfinished chapters never show a summary.
- **Bookmarks:** the bookmark button in the top bar. Bookmarks, highlights and quotes are listed in the Codex, and bookmarks also at the top of Contents.
- **Turning pages:** tap blank space at the sides, use the ‹ › buttons under the page, swipe on a phone, or use the arrow keys. Tapping text never turns the page.

## Adding AI profiles (free, local)

1. Install [Ollama](https://ollama.com) and pull a model, e.g. `ollama pull qwen2.5:7b` (llama3.1:8b also works).
2. Optional but recommended: in the app, clean up the names, then Settings → *Export lore file*.
3. Run:

```
python lore.py "My Book.epub" --entities my-book.lore.json --ollama qwen2.5:7b
```

   Without `--entities` it detects names itself (with spaCy if installed, otherwise the same method as the app).

   Add `--cleanup` to let the model fix the name list first: it scans each chapter for names and lore terms (lowercase ones like *highstorm* too), hides things that aren't names, corrects types (character / place / group / lore) and merges obvious duplicates such as a first name and a full name. It only merges what is clear from the names themselves, never secret identities. Use `--cleanup --no-profiles` to only clean the list.
4. In the app: Library → *Import lore* on that book.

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
