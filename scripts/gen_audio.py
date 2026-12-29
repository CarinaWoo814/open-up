# -*- coding: utf-8 -*-
"""
Generate natural-sounding narration for every card with Microsoft Edge neural TTS
(free, no API key) and store per-word timings so the app can highlight karaoke-style.

    python scripts/gen_audio.py                 # generate what is missing
    python scripts/gen_audio.py --prune-days 30 # also drop news audio older than 30 days
    python scripts/gen_audio.py --voice en-GB-HollieNeural --accent en-GB

Output:
    audio/<key>.mp3
    audio/index.json  ->  {items: {<textKey>: {<accent>: {f, d, s:[start per token]}}}}

The text key is FNV-1a (32 bit) over the normalised text and must stay in sync with
textKey() in index.html.
"""
import argparse
import asyncio
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIO_DIR = os.path.join(ROOT, 'audio')
INDEX_PATH = os.path.join(AUDIO_DIR, 'index.json')

VOICES = {
    'en-US': 'en-US-AvaMultilingualNeural',
    'en-GB': 'en-GB-HollieNeural',
}


def normalise(text):
    return re.sub(r'\s+', ' ', (text or '').strip()).lower()


def text_key(text):
    data = normalise(text).encode('utf-8')
    h = 0x811C9DC5
    for b in data:
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return format(h, '08x')


def tokens_of(text):
    return [t for t in re.split(r'\s+', (text or '').strip()) if t]


def _norm_word(w):
    return re.sub(r"[^a-z0-9']", '', (w or '').lower())


def align(tokens, boundaries):
    """Map every whitespace token to the start time of its spoken word."""
    starts = [None] * len(tokens)
    j = 0
    for i, tok in enumerate(tokens):
        n = _norm_word(tok)
        if not n:
            continue
        found = -1
        k = j
        while k < len(boundaries) and k <= j + 4:
            if _norm_word(boundaries[k]['text']) == n:
                found = k
                break
            k += 1
        if found >= 0:
            starts[i] = boundaries[found]['start']
            j = found + 1
        elif j < len(boundaries):
            starts[i] = boundaries[j]['start']
            j += 1
    # fill the gaps (punctuation-only tokens, unmatched words)
    last = 0.0
    for i in range(len(starts)):
        if starts[i] is None:
            starts[i] = last
        else:
            last = starts[i]
    # keep it monotonic
    for i in range(1, len(starts)):
        if starts[i] < starts[i - 1]:
            starts[i] = starts[i - 1]
    return [round(s, 3) for s in starts]


def collect_texts(news_days=14):
    """Every string the app can speak, from the data files and today's news."""
    out = []

    def load(rel):
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            return []
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except Exception as exc:
            print('[warn] cannot read', rel, exc)
            return []

    for item in load('data/business.json'):
        out.append(item.get('sentence'))
    for dlg in load('data/dialogues.json'):
        lines = [l.get('en') for l in dlg.get('lines', []) if l.get('en')]
        out.extend(lines)
        if lines:
            out.append(' '.join(lines))
    for item in load('data/editorial.json'):
        out.append(item.get('sentence'))
    for item in load('data/daily.json'):
        out.append(item.get('sentence'))
    for item in load('data/ielts.json'):
        word = item.get('word')
        sent = item.get('sentence')
        out.append(word)
        out.append(sent)
        if word and sent:
            out.append(word + '. ' + sent)
    for item in load('data/trade.json'):
        out.append(item.get('sentence'))
    for item in load('data/global-office.json'):
        out.append(item.get('sentence'))
    for item in load('data/scmp.json'):
        out.append(item.get('sentence'))
    for item in load('data/paragraphs.json'):
        out.append(item.get('text'))
    for item in load('data/quotes.json'):
        out.append(item.get('en'))
    for item in load('data/sentences.json'):
        out.append(item.get('en'))

    # phrase book: every line plus the whole card (the deck reads the card)
    for card in load('data/phrases.json'):
        lines = [l.get('en') for l in (card.get('lines') or []) if l.get('en')]
        out.extend(lines)
        if lines:
            out.append(' '.join(lines))

    # grouped cards mirror the chunking in index.html
    def chunks(items, size):
        return [items[i:i + size] for i in range(0, len(items), size)]

    for rel, size, field in (
        ('data/trade.json', 4, 'sentence'),
        ('data/global-office.json', 4, 'sentence'),
        ('data/business.json', 4, 'sentence'),
        ('data/editorial.json', 4, 'sentence'),
        ('data/daily.json', 4, 'sentence'),
        ('data/scmp.json', 3, 'sentence'),
    ):
        items = [x.get(field) for x in load(rel) if x.get(field)]
        for c in chunks(items, size):
            out.append(' '.join(c))

    news = load('daily-news.json')
    for item in news.get('latest', []) or []:
        out.append(item.get('summary'))
    # keep narration for the last few days of archive so old issues still play
    cutoff = (datetime.date.today() - datetime.timedelta(days=news_days)).isoformat()
    for item in news.get('archive', []) or []:
        if str(item.get('date', '')) >= cutoff:
            out.append(item.get('summary'))
    for item in news.get('vocab', []) or []:
        out.append(item.get('word'))
        out.append(item.get('sentence'))
    para = news.get('paragraph')
    if isinstance(para, dict):
        out.append(para.get('text'))
    dlg = news.get('dialogue')
    if isinstance(dlg, dict):
        for line in dlg.get('lines', []) or []:
            out.append(line.get('en'))
    for item in news.get('translate', []) or []:
        if item.get('dir') == 'zh2en':
            out.append(item.get('reference'))

    seen = set()
    uniq = []
    for t in out:
        if not t or not t.strip():
            continue
        k = text_key(t)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(t.strip())
    return uniq


async def synth(text, voice, path):
    import edge_tts
    boundaries = []
    communicate = edge_tts.Communicate(text, voice, boundary='WordBoundary')
    with open(path, 'wb') as fh:
        async for chunk in communicate.stream():
            if chunk['type'] == 'audio':
                fh.write(chunk['data'])
            elif chunk['type'] == 'WordBoundary':
                boundaries.append({
                    'start': chunk['offset'] / 1e7,
                    'dur': chunk['duration'] / 1e7,
                    'text': chunk['text'],
                })
    return boundaries


async def worker(sem, text, voice, accent, index, stats):
    key = text_key(text)
    entry = index['items'].setdefault(key, {})
    if accent in entry and os.path.exists(os.path.join(AUDIO_DIR, entry[accent]['f'])):
        stats['cached'] += 1
        return
    async with sem:
        fname = key + '.mp3'
        path = os.path.join(AUDIO_DIR, fname)
        for attempt in range(3):
            try:
                boundaries = await synth(text, voice, path)
                if os.path.getsize(path) < 800:
                    raise RuntimeError('empty audio')
                tokens = tokens_of(text)
                starts = align(tokens, boundaries)
                duration = 0.0
                if boundaries:
                    last = boundaries[-1]
                    duration = last['start'] + last['dur']
                entry[accent] = {'f': fname, 'd': round(duration, 2), 's': starts}
                stats['made'] += 1
                return
            except Exception as exc:
                stats['errors'] += 1
                print('[warn] retry', key, repr(exc)[:120])
                await asyncio.sleep(1.5 * (attempt + 1))


def prune(index, keep_texts, max_age_days=None):
    """Delete audio files that no longer belong to any current text."""
    keep_keys = {text_key(t) for t in keep_texts}
    removed = 0
    for key in list(index['items'].keys()):
        if key in keep_keys:
            continue
        for accent, meta in list(index['items'][key].items()):
            path = os.path.join(AUDIO_DIR, meta.get('f', ''))
            if os.path.exists(path):
                os.remove(path)
                removed += 1
        del index['items'][key]
    referenced = {m['f'] for item in index['items'].values() for m in item.values()}
    for name in os.listdir(AUDIO_DIR):
        if name.endswith('.mp3') and name not in referenced:
            os.remove(os.path.join(AUDIO_DIR, name))
            removed += 1
    return removed


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--accent', default='en-US')
    ap.add_argument('--voice', default=None)
    ap.add_argument('--concurrency', type=int, default=6)
    ap.add_argument('--prune', action='store_true', help='drop audio that no longer matches any text')
    ap.add_argument('--news-days', type=int, default=14, help='keep narration for this many days of news')
    args = ap.parse_args()

    voice = args.voice or VOICES.get(args.accent, VOICES['en-US'])
    os.makedirs(AUDIO_DIR, exist_ok=True)
    if os.path.exists(INDEX_PATH):
        with open(INDEX_PATH, encoding='utf-8') as fh:
            index = json.load(fh)
    else:
        index = {'version': 2, 'default': 'en-US', 'voices': {}, 'items': {}}
    index['version'] = 2
    index['default'] = index.get('default') or 'en-US'
    index.setdefault('voices', {})[args.accent] = voice

    texts = collect_texts(args.news_days)
    print('texts to narrate:', len(texts), '| voice:', voice)
    stats = {'made': 0, 'cached': 0, 'errors': 0}
    sem = asyncio.Semaphore(args.concurrency)
    await asyncio.gather(*[worker(sem, t, voice, args.accent, index, stats) for t in texts])

    if args.prune:
        removed = prune(index, texts)
        print('pruned files:', removed)

    with open(INDEX_PATH, 'w', encoding='utf-8') as fh:
        json.dump(index, fh, ensure_ascii=False, separators=(',', ':'))
    total = sum(os.path.getsize(os.path.join(AUDIO_DIR, m['f']))
                for item in index['items'].values() for m in item.values()
                if os.path.exists(os.path.join(AUDIO_DIR, m['f'])))
    print('done:', stats, '| audio files: %d | %.1f MB' % (
        sum(len(v) for v in index['items'].values()), total / 1048576))


if __name__ == '__main__':
    asyncio.run(main())
