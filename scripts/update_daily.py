# -*- coding: utf-8 -*-
"""
Daily content refresh for Open Up.

1. pulls fresh overseas headlines from public RSS feeds,
2. keeps each item's original RSS headline and excerpt verbatim, asking Gemini
   (GEMINI_API_KEY) only for a faithful Chinese translation and key phrases,
3. derives a daily vocabulary set, one verbatim reading paragraph (with
   translation and linking words), one business dialogue and three translation
   exercises from the same material,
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
MAX_DAILY_ITEMS = 6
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


def clean_excerpt(text, max_chars=2500):
    """Keep original RSS text verbatim; trim cleanly at a sentence boundary if too long."""
    text = (text or '').strip()
    if len(text) <= max_chars:
        return text
    chunk = text[:max_chars]
    # Prefer trimming at the last complete sentence ending (. ! ?)
    matches = list(re.finditer(r'[.!?](?:["\'”’)\]]*)?(?=\s|$)', chunk))
    if matches and matches[-1].end() >= int(max_chars * 0.4):
        return chunk[:matches[-1].end()].strip()
    # Fallback: trim cleanly at the last word boundary
    sp = chunk.rfind(' ')
    if sp >= int(max_chars * 0.5):
        return chunk[:sp].rstrip(',;:') + '...'
    return chunk.strip()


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
                              'summary': desc, 'url': link})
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
                                  'summary': summary, 'url': link})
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
    """Keep verbatim original title/summary untouched; only generate titleZh, Chinese translation and highlights."""
    prompt = (
        'You are an English-Chinese translator and coach for a Chinese professional.\n'
        'Keep the original English headline and excerpt EXACTLY as given. Do NOT rewrite, paraphrase, or summarize them.\n'
        'Headline: ' + item['title'] + '\n'
        'Original excerpt: ' + item['summary'] + '\n\n'
        'Return strict JSON with keys:\n'
        '- "titleZh": faithful, natural Chinese translation of the headline above.\n'
        '- "translation": faithful, natural Chinese translation of the original excerpt above.\n'
        '- "highlights": array of 3-4 objects {"word": "...", "meaning": "..."} quoting useful words or phrases verbatim from the original excerpt with concise Chinese meanings.\n'
        'Return ONLY valid JSON.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    title_zh = (parsed.get('titleZh') or '').strip()
    if title_zh and is_chinese(title_zh):
        item['titleZh'] = title_zh
    translation = (parsed.get('translation') or '').strip()
    if translation and is_chinese(translation):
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
    """Keep the original RSS excerpt verbatim as the reading paragraph; ask Gemini only for translation and connectors."""
    seed = items[0]
    text = (seed.get('summary') or '').strip()
    if len(text.split()) < 15:
        return None
    prompt = (
        'You are an English-Chinese reading coach. Do NOT rewrite or alter the English excerpt below.\n'
        'Headline: ' + seed['title'] + '\n'
        'Original excerpt: ' + text + '\n\n'
        'Return strict JSON with keys:\n'
        '- "translation": faithful, natural Chinese translation of the original excerpt above.\n'
        '- "connectors": array of 2-4 linking words or transition phrases that actually appear verbatim in the original excerpt (e.g. "however", "while", "because", "according to").\n'
        'Return ONLY valid JSON.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    return {
        'id': 'p-' + today,
        'date': today,
        'cat': '今日长段',
        'title': seed['title'][:120],
        'text': text,
        'translation': (parsed.get('translation') or seed.get('translation') or '').strip(),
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
CJK_RE = re.compile(r'[\u4e00-\u9fff]')
HANGUL_RE = re.compile(r'[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f\u3040-\u30ff]')


def is_chinese(text):
    # the model occasionally answers in Korean or Japanese; treat that as a failure
    text = (text or '').strip()
    if not text or HANGUL_RE.search(text):
        return False
    return bool(CJK_RE.search(text))


def clean_zh_fields(out):
    dropped = 0
    for item in out.get('latest', []) or []:
        if item.get('titleZh') and not is_chinese(item['titleZh']):
            item['titleZh'] = ''
            dropped += 1
        if item.get('translation') and not is_chinese(item['translation']):
            item['translation'] = ''
            dropped += 1
    out['vocab'] = [v for v in (out.get('vocab') or [])
                   if is_chinese(v.get('translation')) and is_chinese(v.get('meaning'))]
    p = out.get('paragraph')
    if p and p.get('translation') and not is_chinese(p['translation']):
        p['translation'] = ''
        dropped += 1
    d = out.get('dialogue')
    if d:
        for line in d.get('lines', []) or []:
            if line.get('zh') and not is_chinese(line['zh']):
                line['zh'] = ''
                dropped += 1
    drills = []
    for t in out.get('translate', []) or []:
        if t.get('dir') == 'zh2en' and not is_chinese(t.get('source')):
            continue
        if t.get('dir') == 'en2zh' and not is_chinese(t.get('reference')):
            continue
        drills.append(t)
    out['translate'] = drills
    return dropped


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

    candidates = []
    for category, source, url in FEEDS:
        feed_items = fetch_feed(category, source, url, limit=5)
        fresh = []
        for cand in feed_items:
            if cand['url'] and cand['url'] in known_urls:
                continue
            if norm_title(cand['title']) in known_titles:
                continue
            fresh.append(cand)
        if not fresh:
            continue
        # Pick the fullest verbatim excerpt from this feed (prefer >= 250 chars over 1-sentence teasers)
        best = max(fresh, key=lambda x: len(x.get('summary') or ''))
        candidates.append(best)
        if best['url']:
            known_urls.add(best['url'])
        known_titles.add(norm_title(best['title']))

    # Prioritize candidates with fuller original text while keeping 1 item per feed for diversity
    candidates.sort(key=lambda x: (len(x.get('summary') or '') >= 250, len(x.get('summary') or '')), reverse=True)
    picked = candidates[:MAX_DAILY_ITEMS]
    for idx, cand in enumerate(picked, 1):
        cand['date'] = today
        cand['id'] = 'n-' + today + '-' + str(idx)

    api_key = os.environ.get('GEMINI_API_KEY', '').strip()

    # repair anything already stored that the model wrote in Korean/Japanese
    repaired = 0
    if api_key:
        models = model_candidates(api_key)
        for item in existing.get('latest', []) or []:
            if item.get('translation') and not is_chinese(item['translation']):
                print('[repair] re-translating:', (item.get('title') or '')[:40])
                item.pop('translation', None)
                try:
                    enrich_news(item, api_key, models)
                    repaired += 1
                except Exception as exc:
                    print('[warn] repair failed:', exc)
        if repaired and not picked:
            with open(OUT_PATH, 'w', encoding='utf-8') as fh:
                json.dump(existing, fh, ensure_ascii=False, indent=2)
            print('repaired %d translations' % repaired)
            return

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
    dropped = clean_zh_fields(out)
    if dropped:
        print('[warn] dropped %d non-Chinese fields' % dropped)
        if api_key:
            for item in out.get('latest', []) or []:
                if not item.get('translation'):
                    try:
                        enrich_news(item, api_key, model_candidates(api_key))
                    except Exception:
                        pass
            clean_zh_fields(out)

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
