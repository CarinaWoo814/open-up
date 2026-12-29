# -*- coding: utf-8 -*-
"""
Daily content refresh for Open Up.

1. pulls fresh overseas headlines from public RSS feeds,
2. asks Gemini (GEMINI_API_KEY) to rewrite each item into a shadowing-friendly
   paragraph with a Chinese translation and key phrases,
3. derives a daily vocabulary set, one long shadowing paragraph, one business
   dialogue and three translation exercises from the same material,
4. keeps a rolling archive by date (365 days),
5. never overwrites good data with an empty result.

The Gemini model is discovered automatically (env GEMINI_MODEL wins if set),
so a renamed or retired model does not silently break the pipeline.
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, 'daily-news.json')
MAX_ARCHIVE_DAYS = 365
TZ = ZoneInfo('Asia/Shanghai')

FEEDS = [
    ('港媒经济', 'SCMP Economy', 'https://www.scmp.com/rss/318421/feed'),
    ('港媒科技', 'SCMP Tech', 'https://www.scmp.com/rss/36/feed'),
    ('港媒商业', 'SCMP Business', 'https://www.scmp.com/rss/92/feed'),
    ('全球时事', 'BBC World', 'https://feeds.bbci.co.uk/news/world/rss.xml'),
    ('商业财经', 'BBC Business', 'https://feeds.bbci.co.uk/news/business/rss.xml'),
    ('科技趋势', 'The Verge', 'https://www.theverge.com/rss/index.xml'),
    ('科技趋势', 'TechCrunch', 'https://techcrunch.com/feed/'),
    ('科学文化', 'NPR News', 'https://feeds.npr.org/1001/rss.xml'),
    ('慢速英语', 'VOA Learning English', 'https://learningenglish.voanews.com/api/epiqq'),
    ('学习英语', 'BBC Learning English', 'https://feeds.bbci.co.uk/learningenglish/english/features/6-minute-english/rss'),
    ('国际财经', 'Reuters Business', 'https://www.reuters.com/business/rss'),
    ('国际新闻', 'AP News', 'https://apnews.com/hub/ap-top-news.rss'),
    ('商业洞察', 'Quartz', 'https://qz.com/rss'),
    ('管理思想', 'McKinsey Insights', 'https://www.mckinsey.com/insights/rss'),
    ('管理思想', 'HBR', 'https://feeds.hbr.org/harvardbusiness'),
    ('全球视野', 'Monocle', 'https://monocle.com/feed/'),
    ('科技商业', 'MIT Technology Review', 'https://www.technologyreview.com/feed/'),
]

BOILERPLATE = re.compile(r'(sign up|subscribe|newsletter|read more|click here|advertisement)', re.I)


def today_str():
    return datetime.datetime.now(TZ).date().isoformat()


def strip_html(text):
    if not text:
        return ''
    text = html.unescape(text)
    text = re.sub(r'<[^>]+>', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def norm_title(title):
    return re.sub(r'[^a-z0-9]+', '', (title or '').lower())[:80]


def _usable(title, desc):
    if not title or len(title) < 12 or len(title) > 220:
        return False
    if not desc or len(desc) < 60:
        return False
    if BOILERPLATE.search(desc[:120]):
        return False
    return True


def fetch_feed(category, source, url, limit=3):
    items = []
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'OpenUpBot/1.0 (+https://github.com)'})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        for item in root.findall('.//item')[:limit]:
            title = strip_html(item.findtext('title') or '')
            desc = strip_html(item.findtext('description') or '')
            link = (item.findtext('link') or '').strip()
            if _usable(title, desc):
                items.append({'category': category, 'source': source, 'title': title,
                              'summary': desc[:420], 'url': link})
        if not items:
            ns = {'atom': 'http://www.w3.org/2005/Atom'}
            for entry in root.findall('.//atom:entry', ns)[:limit]:
                title = strip_html(entry.findtext('atom:title', default='', namespaces=ns))
                summary = strip_html(entry.findtext('atom:summary', default='', namespaces=ns)
                                     or entry.findtext('atom:content', default='', namespaces=ns))
                link_el = entry.find('atom:link', ns)
                link = link_el.attrib.get('href', '') if link_el is not None else ''
                if _usable(title, summary):
                    items.append({'category': category, 'source': source, 'title': title,
                                  'summary': summary[:420], 'url': link})
    except Exception as exc:
        print('[warn] feed failed: %s (%s)' % (source, exc))
    return items


# --------------------------------------------------------------------------- LLM
def list_models(api_key):
    url = 'https://generativelanguage.googleapis.com/v1beta/models?key=' + api_key
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'OpenUpBot/1.0'})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        names = []
        for m in data.get('models', []) or []:
            if 'generateContent' not in (m.get('supportedGenerationMethods') or []):
                continue
            name = (m.get('name') or '').split('/')[-1]
            if name:
                names.append(name)
        return names
    except Exception as exc:
        print('[warn] cannot list Gemini models:', exc)
        return []


def model_candidates(api_key):
    cands = []
    env = (os.environ.get('GEMINI_MODEL') or '').strip()
    if env:
        cands.extend([x.strip() for x in env.split(',') if x.strip()])

    def rank(name):
        low = name.lower()
        if 'flash' in low:
            return 0
        if 'lite' in low:
            return 1
        if 'pro' in low:
            return 2
        return 3

    for name in sorted(list_models(api_key), key=rank):
        if name not in cands:
            cands.append(name)
    for fallback in ('gemini-2.5-flash', 'gemini-2.0-flash'):
        if fallback not in cands:
            cands.append(fallback)
    return cands


def call_gemini(prompt, api_key, models):
    last = None
    for model in models:
        try:
            endpoint = ('https://generativelanguage.googleapis.com/v1beta/models/'
                        + model + ':generateContent?key=' + api_key)
            payload = json.dumps({
                'contents': [{'parts': [{'text': prompt}]}],
                'generationConfig': {'temperature': 0.4, 'responseMimeType': 'application/json'},
            }).encode('utf-8')
            req = urllib.request.Request(endpoint, data=payload, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            text = data['candidates'][0]['content']['parts'][0]['text']
            return json.loads(text), model
        except Exception as exc:
            last = exc
            print('[warn] model %s failed: %s' % (model, exc))
    raise RuntimeError('every Gemini model failed: %s' % last)


def enrich_news(item, api_key, models):
    prompt = (
        'You are an English coach for a Chinese professional who wants fluent business and daily English.\n'
        'Headline: ' + item['title'] + '\n'
        'Raw excerpt: ' + item['summary'] + '\n\n'
        'Return strict JSON with keys:\n'
        '- "summary": a clean, natural 75-110 word English paragraph worth reading aloud.\n'
        '- "translation": natural Chinese translation of that paragraph.\n'
        '- "highlights": array of 3 objects {"word": "...", "meaning": "..."} for useful phrases.\n'
        'Return ONLY valid JSON.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    summary = (parsed.get('summary') or '').strip()
    if 200 <= len(summary) <= 900:
        item['summary'] = summary
    translation = (parsed.get('translation') or '').strip()
    if translation:
        item['translation'] = translation
    hl = parsed.get('highlights')
    if isinstance(hl, list):
        item['highlights'] = [h for h in hl if isinstance(h, dict) and h.get('word')][:4]
    return item


def build_vocab(items, api_key, models, today):
    joined = '\n'.join('- ' + i['title'] + ': ' + i['summary'][:220] for i in items[:6])
    prompt = (
        'You are an English coach. From the news below, pick 4 words or short phrases that a Chinese '
        'professional working in international business would actually use.\n'
        + joined + '\n\n'
        'Return strict JSON: an array of 4 objects with keys '
        '{"word", "pos", "ipa", "meaning", "sentence", "translation", "topic"}. '
        '"sentence" must be a natural 8-20 word example sentence using the word, '
        '"translation" its Chinese translation, "topic" a 2-4 character Chinese topic label. '
        'Return ONLY the JSON array.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    if not isinstance(parsed, list):
        return []
    out = []
    for i, v in enumerate(parsed[:5]):
        if not isinstance(v, dict):
            continue
        word = (v.get('word') or '').strip()
        sentence = (v.get('sentence') or '').strip()
        if not word or len(word) > 28 or not sentence or len(sentence) < 20:
            continue
        out.append({
            'id': 'v-' + today + '-' + str(i + 1),
            'word': word,
            'pos': (v.get('pos') or '').strip(),
            'ipa': (v.get('ipa') or '').strip(),
            'meaning': (v.get('meaning') or '').strip(),
            'sentence': sentence[:240],
            'translation': (v.get('translation') or '').strip(),
            'topic': (v.get('topic') or '今日热词').strip()[:8],
            'band': 'News',
            'date': today,
        })
    return out if len(out) >= 3 else []


def build_paragraph(items, api_key, models, today):
    seed = items[0]
    prompt = (
        'You are an English coach. Rewrite the news item below into ONE connected paragraph of '
        '95-130 English words that is pleasant to read aloud for shadowing practice, then translate it.\n'
        'Headline: ' + seed['title'] + '\n'
        'Excerpt: ' + seed['summary'] + '\n\n'
        'Return strict JSON with keys {"title", "text", "translation", "connectors"} where '
        '"connectors" lists 2-4 linking words actually used in the text (e.g. "however", "as a result"). '
        'Return ONLY valid JSON.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    text = (parsed.get('text') or '').strip()
    words = len(text.split())
    if not (80 <= words <= 180):
        return None
    return {
        'id': 'p-' + today,
        'date': today,
        'cat': '今日长段',
        'title': (parsed.get('title') or seed['title'])[:80],
        'text': text,
        'translation': (parsed.get('translation') or '').strip(),
        'connectors': [c for c in (parsed.get('connectors') or []) if isinstance(c, str)][:4],
        'source': seed.get('source', ''),
        'url': seed.get('url', ''),
    }


def build_dialogue(items, api_key, models, today):
    seed = items[0]
    prompt = (
        'You are a business English coach. Write ONE short workplace dialogue of 6-8 lines inspired by '
        'the news below, useful for a Chinese professional working in international teams.\n'
        'News: ' + seed['title'] + '\n\n'
        'Return strict JSON: {"title": "...", "scene": "...", "level": "B2", '
        '"lines": [{"speaker": "A", "role": "...", "en": "...", "zh": "..."}]}. '
        'Each English line must be natural spoken English of 8-25 words with a Chinese translation. '
        'Return ONLY valid JSON.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    lines = parsed.get('lines')
    if not isinstance(lines, list):
        return None
    clean = []
    for line in lines[:10]:
        if not isinstance(line, dict) or not line.get('en'):
            continue
        clean.append({
            'speaker': str(line.get('speaker') or '')[:8],
            'role': str(line.get('role') or '')[:24],
            'en': str(line['en'])[:220],
            'zh': str(line.get('zh') or '')[:220],
        })
    if len(clean) < 4:
        return None
    return {
        'id': 'dlg-' + today,
        'date': today,
        'title': str(parsed.get('title') or 'Business Dialogue')[:60],
        'scene': str(parsed.get('scene') or '商务场景')[:40],
        'level': str(parsed.get('level') or 'B2')[:6],
        'lines': clean,
    }


def build_translation(items, api_key, models, today):
    joined = '\n'.join('- ' + i['title'] for i in items[:5])
    prompt = (
        'You are a translation coach. Create 3 short translation exercises inspired by the headlines below.\n'
        + joined + '\n\n'
        'Return strict JSON: an array of 3 objects with keys {"dir", "source", "reference", "keywords"}. '
        'Two objects must use dir "zh2en" (source = a natural Chinese sentence of 15-30 characters, '
        'reference = its English translation); one must use dir "en2zh" (source = an English sentence of '
        '12-25 words, reference = its Chinese translation). "keywords" lists 2-3 key phrases worth remembering. '
        'Return ONLY the JSON array.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    if not isinstance(parsed, list):
        return []
    out = []
    for i, t in enumerate(parsed[:4]):
        if not isinstance(t, dict):
            continue
        direction = t.get('dir')
        source = (t.get('source') or '').strip()
        reference = (t.get('reference') or '').strip()
        if direction not in ('zh2en', 'en2zh') or not source or not reference:
            continue
        keywords = [k for k in (t.get('keywords') or []) if isinstance(k, str)][:3]
        out.append({
            'id': 'tr-' + today + '-' + str(i + 1),
            'dir': direction,
            'source': source[:300],
            'reference': reference[:300],
            'keywords': keywords,
        })
    return out


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    today = today_str()
    existing = {'updatedAt': today, 'latest': [], 'archive': []}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, encoding='utf-8') as fh:
                existing = json.load(fh)
        except Exception as exc:
            print('[warn] cannot read existing file:', exc)

    known_urls = {x.get('url') for x in (existing.get('latest', []) + existing.get('archive', [])) if x.get('url')}
    known_titles = {norm_title(x.get('title')) for x in (existing.get('latest', []) + existing.get('archive', []))}

    picked = []
    for category, source, url in FEEDS:
        for cand in fetch_feed(category, source, url):
            if cand['url'] and cand['url'] in known_urls:
                continue
            if norm_title(cand['title']) in known_titles:
                continue
            cand['date'] = today
            cand['id'] = 'n-' + today + '-' + str(len(picked) + 1)
            picked.append(cand)
            if cand['url']:
                known_urls.add(cand['url'])
            known_titles.add(norm_title(cand['title']))
            break  # one fresh item per feed keeps the sources diverse

    if not picked:
        print('No new items today; leaving daily-news.json untouched.')
        return

    api_key = os.environ.get('GEMINI_API_KEY', '').strip()
    placeholder = '（在 GitHub Secrets 里填入 GEMINI_API_KEY 后，这里会自动生成中文翻译与重点表达。）'

    vocab, paragraph, dialogue, translate = [], None, None, []
    if api_key:
        models = model_candidates(api_key)
        print('Gemini model candidates:', models[:6])
        for item in picked:
            item.setdefault('translation', placeholder)
            item.setdefault('highlights', [])
            try:
                enrich_news(item, api_key, models)
            except Exception as exc:
                print('[warn] enrich failed for', item['title'][:40], exc)
        for name, fn in (('vocab', build_vocab), ('paragraph', build_paragraph),
                         ('dialogue', build_dialogue), ('translation', build_translation)):
            try:
                result = fn(picked, api_key, models, today)
            except Exception as exc:
                print('[warn] %s failed: %s' % (name, exc))
                result = None
            if name == 'vocab':
                vocab = result or []
            elif name == 'paragraph':
                paragraph = result
            elif name == 'dialogue':
                dialogue = result
            else:
                translate = result or []
    else:
        for item in picked:
            item.setdefault('translation', placeholder)
            item.setdefault('highlights', [])

    old_latest = [x for x in existing.get('latest', []) if not str(x.get('id', '')).startswith('n-seed-')]
    archive = old_latest + existing.get('archive', [])
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=MAX_ARCHIVE_DAYS)).isoformat()
    archive = [x for x in archive if str(x.get('date', '')) >= cutoff]

    out = {
        'updatedAt': today,
        'generatedAt': datetime.datetime.now(TZ).isoformat(timespec='seconds'),
        'note': '每日由 GitHub Actions 自动抓取海外公开 RSS 并更新；归档保留 365 天。',
        'latest': picked,
        'vocab': vocab or existing.get('vocab', []),
        'paragraph': paragraph or existing.get('paragraph'),
        'dialogue': dialogue or existing.get('dialogue'),
        'translate': translate or existing.get('translate', []),
        'archive': archive,
    }
    if args.dry_run:
        print(json.dumps(out, ensure_ascii=False, indent=2)[:2500])
        return
    with open(OUT_PATH, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print('updated daily-news.json: %d news, %d vocab, paragraph=%s, dialogue=%s, translate=%d, archive=%d' % (
        len(picked), len(out['vocab']), bool(out['paragraph']), bool(out['dialogue']),
        len(out['translate']), len(archive)))


if __name__ == '__main__':
    main()
