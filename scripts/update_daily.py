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
from html.parser import HTMLParser
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo('Asia/Shanghai')
except Exception:
    TZ = datetime.timezone(datetime.timedelta(hours=8))

import gzip

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, 'daily-news.json')
MAX_DAILY_ITEMS = 6

# Length policy for the listening mode: keep every item inside one band so the
# briefing never mixes a 60-word blurb with a 2500-word article.
MAX_ARTICLE_WORDS = 900      # long articles are trimmed at a paragraph boundary
MIN_FALLBACK_WORDS = 80      # RSS-excerpt fallbacks shorter than this are skipped
ALLOW_FEWER_ITEMS = True     # 4 consistent items beat 6 uneven ones
MAX_ARCHIVE_DAYS = 365
MIN_ARTICLE_WORDS = 100          # below this an article is treated as too short
FEED_SCAN_LIMIT = 10             # how many items per feed to consider (most are already seen)
MIN_EXPAND_WORDS = 12            # excerpts at least this long can be expanded by Gemini
ARCHIVE_SUMMARY_WORDS = 60        # archive keeps a short excerpt, never the full article
ARCHIVE_TRANSLATION_CHARS = 150   # same for the stored translation
MAX_ARCHIVE_ITEMS = 120           # hard cap so daily-news.json cannot grow without bound

FEEDS = [
    ('科学文化', 'NPR News', 'https://feeds.npr.org/1001/rss.xml'),
    ('全球时事', 'BBC World', 'https://feeds.bbci.co.uk/news/world/rss.xml'),
    ('商业财经', 'BBC Business', 'https://feeds.bbci.co.uk/news/business/rss.xml'),
    ('慢速英语', 'VOA Learning English', 'https://learningenglish.voanews.com/api/epiqq'),
    ('学习英语', 'BBC Learning English', 'https://feeds.bbci.co.uk/learningenglish/english/features/6-minute-english/rss'),
    ('国际新闻', 'AP News', 'https://apnews.com/hub/ap-top-news.rss'),
    ('科技趋势', 'TechCrunch', 'https://techcrunch.com/feed/'),
    ('科技趋势', 'The Verge', 'https://www.theverge.com/rss/index.xml'),
    ('商业洞察', 'Quartz', 'https://qz.com/rss'),
    ('科技商业', 'MIT Technology Review', 'https://www.technologyreview.com/feed/'),
    ('全球视野', 'Monocle', 'https://monocle.com/feed/'),
    ('管理思想', 'McKinsey Insights', 'https://www.mckinsey.com/insights/rss'),
    ('管理思想', 'HBR', 'https://feeds.hbr.org/harvardbusiness'),
    ('国际财经', 'Reuters Business', 'https://www.reuters.com/business/rss'),
    ('港媒经济', 'SCMP Economy', 'https://www.scmp.com/rss/318421/feed'),
    ('港媒科技', 'SCMP Tech', 'https://www.scmp.com/rss/36/feed'),
    ('港媒商业', 'SCMP Business', 'https://www.scmp.com/rss/92/feed'),
]

ARTICLE_NOISE_RE = re.compile(
    r'('
    r'manage\s+(?:your\s+)?cookies?|accept\s+(?:all\s+)?cookies?|cookie\s+policy|gdpr\s+consent|'
    r'sign\s*up\s+(?:for|to)\s+(?:our|the)\s+newsletter|subscribe\s+(?:now|today|to\s+our|for\s+unlimited)|'
    r'click\s+here\s+to|^advertisement$|^sponsored\s+content$|'
    r'all\s+rights\s+reserved|©\s*\d{4}|'
    r'privacy\s+policy|terms\s+of\s+(?:use|service)|'
    r'follow\s+us\s+on|share\s+this\s+article|'
    r'please\s+enable\s+javascript|enable\s+js|browser\s+does\s+not\s+support'
    r')',
    re.I
)

IGNORED_TAGS = frozenset({
    'script', 'style', 'noscript', 'nav', 'header', 'footer',
    'aside', 'form', 'figure', 'figcaption', 'svg',
})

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


class _ArticleParagraphParser(HTMLParser):
    """Extract clean <p> paragraphs, tracking whether inside <article> or <main>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ignore_stack = []
        self.article_depth = 0
        self.in_p = False
        self.p_in_article = False
        self.buf = []
        self.article_paras = []
        self.body_paras = []

    def _flush_p(self):
        if not self.in_p:
            return
        text = re.sub(r'\s+', ' ', html.unescape(''.join(self.buf))).strip()
        self.in_p = False
        self.buf = []
        if text:
            if self.p_in_article:
                self.article_paras.append(text)
            self.body_paras.append(text)

    def handle_startendtag(self, tag, attrs):
        # Self-closing tags (e.g. <svg/>, <nav/>) must never trap ignore_stack.
        return

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in IGNORED_TAGS:
            self._flush_p()
            self.ignore_stack.append(t)
            return
        if self.ignore_stack:
            return
        if t in ('article', 'main'):
            self.article_depth += 1
        elif t == 'p':
            self._flush_p()
            self.in_p = True
            self.p_in_article = self.article_depth > 0
            self.buf = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in IGNORED_TAGS:
            # Pop matching tag (tolerant of nested/mismatched HTML)
            for idx in range(len(self.ignore_stack) - 1, -1, -1):
                if self.ignore_stack[idx] == t:
                    del self.ignore_stack[idx:]
                    break
            return
        if self.ignore_stack:
            return
        if t == 'p' and self.in_p:
            self._flush_p()
        elif t in ('article', 'main') and self.article_depth > 0:
            self.article_depth -= 1

    def handle_data(self, data):
        if not self.ignore_stack and self.in_p:
            self.buf.append(data)


CAPTION_NOISE_RE = re.compile(
    r'(hide|show)\s+caption'
    r'|\b[A-Z][a-z]+(?:\s+[A-Z][a-z\-]+)+\s*/\s*(AP|Reuters|AFP|Getty)\b'
    r'|^\s*(photo|image|credit)\s*[:：]'
    r'|\bPhoto\s+by\b'
    r'|\bGetty\s+Images\b',
    re.I,
)

def _clean_paragraphs(raw_paras):
    """Filter boilerplate/short noise paragraphs and deduplicate repeated entries."""
    cleaned = []
    seen = set()
    for p in raw_paras:
        p = re.sub(r'\s+', ' ', (p or '')).strip()
        if len(p) < 35:
            continue
        if ARTICLE_NOISE_RE.search(p):
            continue
        if CAPTION_NOISE_RE.search(p):
            continue
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(p)
    return cleaned


def _trim_at_sentence_before_words(text, max_words):
    """Trim text cleanly at the last complete sentence boundary (. ! ?) within max_words."""
    words = text.split()
    if len(words) <= max_words:
        return text
    chunk = ' '.join(words[:max_words])
    matches = list(re.finditer(r'[.!?](?:["\'”’)\]]*)?(?=\s|$)', chunk))
    if matches:
        return chunk[:matches[-1].end()].strip()
    return chunk.strip()


def trim_paragraphs_to_words(paragraphs, max_words=1000):
    """Keep complete paragraphs up to max_words; if the first paragraph alone exceeds max_words, trim at sentence end."""
    kept = []
    total = 0
    for p in paragraphs:
        wc = len(p.split())
        if not kept and wc > max_words:
            return _trim_at_sentence_before_words(p, max_words)
        if total + wc > max_words:
            break
        kept.append(p)
        total += wc
    out_parts = []
    for i, p in enumerate(kept):
        p = p.strip()
        if i < len(kept) - 1 and p and p[-1] not in '.!?:"”’)]':
            p = p + '.'
        out_parts.append(p)
    return '\n\n'.join(out_parts).strip()


def trim_to_words(text, max_words=220):
    """Keep verbatim paragraphs/sentences up to max_words for the shadow-reading slot."""
    paras = [p.strip() for p in re.split(r'\n\s*\n', (text or '').strip()) if p.strip()]
    if not paras:
        return ''
    return trim_paragraphs_to_words(paras, max_words=max_words)


def extract_article_paragraphs(page_html, min_words=MIN_ARTICLE_WORDS):
    """Parse HTML and return clean paragraphs (preferring <article>/<main> if >= min_words)."""
    parser = _ArticleParagraphParser()
    parser.feed(page_html or '')
    parser.close()
    art = _clean_paragraphs(parser.article_paras)
    art_words = sum(len(p.split()) for p in art)
    if art_words >= min_words:
        return art
    body = _clean_paragraphs(parser.body_paras)
    return body


TRUNCATION_MARKER_RE = re.compile(
    r'(?:\[\s*(?:\.{3}|…)\s*\]|\.{3}|…|read\s+more|continue\s+reading|click\s+here\s+to\s+read)\s*$',
    re.I
)


def _looks_truncated(text):
    t = (text or '').strip()
    if not t:
        return True
    return bool(TRUNCATION_MARKER_RE.search(t[-120:]))


def format_complete_paragraphs(paragraphs):
    """Join ALL clean paragraphs intact without ever chopping mid-article."""
    out_parts = []
    clean_list = [p.strip() for p in paragraphs if (p or '').strip()]
    for i, p in enumerate(clean_list):
        if i < len(clean_list) - 1 and p[-1] not in '.!?:"”’)]':
            p = p + '.'
        out_parts.append(p)
    return '\n\n'.join(out_parts).strip()


def extract_article_body_from_html(page_html, min_words=MIN_ARTICLE_WORDS, max_words=1000, allow_over=False):
    """Extract naturally COMPLETE verbatim article text without slicing mid-article."""
    paras = extract_article_paragraphs(page_html, min_words=min_words)
    full_text = format_complete_paragraphs(paras)
    total_words = len(full_text.split())
    if total_words < min_words:
        return ''
    if _looks_truncated(full_text):
        return ''
    if not allow_over and total_words > max_words:
        return ''
    return full_text


def fetch_article_body(url, min_words=MIN_ARTICLE_WORDS, max_words=1000, allow_over=True):
    """Fetch a web article URL and return its FULL, unclipped English body text."""
    if not url or not url.startswith(('http://', 'https://')):
        return ''
    try:
        req = urllib.request.Request(
            url,
            headers={
                'User-Agent': (
                    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/124.0.0.0 Safari/537.36'
                ),
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = (resp.headers.get('Content-Type') or '').lower()
            if 'html' not in ctype and 'xml' not in ctype and ctype:
                return ''
            charset = resp.headers.get_content_charset() or 'utf-8'
            enc = (resp.headers.get('Content-Encoding') or '').lower()
            raw = resp.read()
            if 'gzip' in enc or raw[:2] == b'\x1f\x8b':
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
        try:
            page_html = raw.decode(charset, errors='replace')
        except LookupError:
            page_html = raw.decode('utf-8', errors='replace')
        body = extract_article_body_from_html(page_html, min_words=min_words, max_words=max_words, allow_over=allow_over)
        if not body:
            paras = extract_article_paragraphs(page_html, min_words=min_words)
            wc = sum(len(p.split()) for p in paras)
            print('[info] article too short or truncated (%d words): %s' % (wc, url[:80]))
        return body
    except Exception as exc:
        print('[warn] article fetch failed: %s (%s)' % (url[:90], exc))
        return ''


def fetch_feed(category, source, url, limit=3):
    items = []
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'OpenUpBot/1.0 (+https://github.com)'})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        content_ns = '{http://purl.org/rss/1.0/modules/content/}encoded'
        for item in root.findall('.//item')[:limit]:
            title = strip_html(item.findtext('title') or '')
            raw_desc = item.findtext('description') or ''
            raw_content = item.findtext(content_ns) or ''
            desc = strip_html(raw_desc)
            content_body = extract_article_body_from_html(raw_content, min_words=MIN_ARTICLE_WORDS, max_words=1000, allow_over=True) if raw_content else ''
            if not content_body and raw_content:
                # Plain text content:encoded fallback (only if naturally complete, NO truncation markers!)
                plain = strip_html(raw_content)
                if len(plain.split()) >= MIN_ARTICLE_WORDS and not _looks_truncated(plain):
                    content_body = plain
            link = (item.findtext('link') or '').strip()
            if _usable(title, desc or content_body):
                items.append({'category': category, 'source': source, 'title': title,
                              'summary': desc or clean_excerpt(content_body, 600),
                              'content_body': content_body,
                              'url': link})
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
        skip_tokens = ('tts', 'image', 'audio', 'vision', 'embedding', 'live',
                       'learnlm', 'robotics', 'veo', 'imagen', 'aqa', 'computer-use', 'transcribe')
        for m in data.get('models', []) or []:
            if 'generateContent' not in (m.get('supportedGenerationMethods') or []):
                continue
            name = (m.get('name') or '').split('/')[-1]
            low = name.lower()
            if not name or not low.startswith('gemini-') or any(t in low for t in skip_tokens):
                continue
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
    for fallback in ('gemini-2.5-flash', 'gemini-2.0-flash', 'gemini-2.5-flash-lite'):
        if fallback not in cands:
            cands.append(fallback)
    return cands[:5]


def call_gemini(prompt, api_key, models, timeout=60):
    last = None
    for model in models:
        try:
            endpoint = ('https://generativelanguage.googleapis.com/v1beta/models/'
                        + model + ':generateContent?key=' + api_key)
            payload = json.dumps({
                'contents': [{'parts': [{'text': prompt}]}],
                'generationConfig': {'temperature': 0.25, 'maxOutputTokens': 8192, 'responseMimeType': 'application/json'},
            }).encode('utf-8')
            req = urllib.request.Request(endpoint, data=payload, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            text = data['candidates'][0]['content']['parts'][0]['text'].strip()
            if text.startswith('```'):
                text = re.sub(r'^```(?:json)?\s*', '', text)
                text = re.sub(r'\s*```$', '', text).strip()
            return json.loads(text), model
        except Exception as exc:
            last = exc
            print('[warn] model %s failed: %s' % (model, exc))
    raise RuntimeError('every Gemini model failed: %s' % last)


def _count_en_sentences(text):
    t = (text or '').strip()
    if not t:
        return 0
    return max(1, len(re.findall(r'[.!?]+(?:["\'”’)\]]*)?(?=\s|$)', t)))


def _translation_too_short(en_text, zh_text):
    en_len = len((en_text or '').strip())
    zh_len = len((zh_text or '').strip())
    if en_len < 250:
        return False
    min_expected = max(60, int(en_len * 0.19))
    return zh_len < min_expected


def enrich_news(item, api_key, models):
    """Keep verbatim original title/summary untouched; generate COMPLETE sentence-by-sentence Chinese translation."""
    full_en = (item.get('summary') or '').strip()
    sent_count = _count_en_sentences(full_en)
    para_count = max(1, len([p for p in re.split(r'\n\s*\n', full_en) if p.strip()]))

    def _build_prompt(strict=False):
        extra = (
            f'\nCRITICAL RETRY: Your previous translation was far too short and skipped sentences! '
            f'This article has roughly {sent_count} sentences across {para_count} paragraph(s). '
            f'Translate ALL {sent_count} sentences completely from the very first word to the very last word.\n'
            if strict else ''
        )
        return (
            'You are a professional English-to-Chinese news translator.\n'
            'Do NOT rewrite, summarize, abridge, or stop after the first sentence.\n'
            'You MUST translate EVERY SINGLE sentence and EVERY paragraph of the full English article below faithfully into natural Chinese, preserving paragraph breaks with \\n\\n.\n'
            + extra +
            '\nHeadline: ' + (item.get('title') or '') + '\n'
            'Full English Article (' + str(len(full_en.split())) + ' words):\n'
            + full_en + '\n\n'
            'Return strict JSON with keys:\n'
            '- "titleZh": faithful, natural Chinese translation of the headline above.\n'
            '- "translation": COMPLETE sentence-by-sentence Chinese translation of ALL paragraphs of the Full English Article above (never summarize, never translate only the first sentence!).\n'
            '- "highlights": array of 3-4 objects {"word": "...", "meaning": "..."} quoting useful words or phrases verbatim from the article with concise Chinese meanings.\n'
            'Return ONLY valid JSON.'
        )

    parsed, _ = call_gemini(_build_prompt(strict=False), api_key, models, timeout=90)
    title_zh = (parsed.get('titleZh') or '').strip()
    if title_zh and is_chinese(title_zh):
        item['titleZh'] = title_zh
    translation = (parsed.get('translation') or '').strip()
    hl = parsed.get('highlights')
    if isinstance(hl, list):
        item['highlights'] = [h for h in hl if isinstance(h, dict) and h.get('word')][:4]

    # Completeness sanity check: retry once with an explicit sentence/paragraph count if truncated
    if _translation_too_short(full_en, translation):
        print('[warn] translation too short (%d zh chars vs %d en chars, ~%d sents): %s — retrying...' % (
            len(translation), len(full_en), sent_count, (item.get('title') or '')[:45]
        ))
        try:
            parsed2, _ = call_gemini(_build_prompt(strict=True), api_key, models, timeout=90)
            trans2 = (parsed2.get('translation') or '').strip()
            if trans2 and is_chinese(trans2) and len(trans2) > len(translation):
                translation = trans2
                print('[ok] retry improved translation to %d zh chars' % len(translation))
            tzh2 = (parsed2.get('titleZh') or '').strip()
            if not item.get('titleZh') and tzh2 and is_chinese(tzh2):
                item['titleZh'] = tzh2
            hl2 = parsed2.get('highlights')
            if not item.get('highlights') and isinstance(hl2, list):
                item['highlights'] = [h for h in hl2 if isinstance(h, dict) and h.get('word')][:4]
        except Exception as exc:
            print('[warn] translation retry failed:', exc)

    if translation and is_chinese(translation):
        item['translation'] = translation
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
    text = trim_to_words(seed.get('summary') or '', max_words=220)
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


def expand_news_with_ai(item, api_key, models):
    """The article page could not be fetched, so turn the short RSS excerpt into a
    readable news paragraph using ONLY the facts we already have."""
    prompt = (
        'You are a news editor. Expand the headline and excerpt below into ONE '
        'English news paragraph of 150-220 words. Use ONLY the facts given, add no '
        'new facts, and write in a clear neutral news style (no colloquialisms).\n'
        'Headline: ' + item['title'] + '\n'
        'Excerpt: ' + item['summary'] + '\n\n'
        'Return strict JSON with keys {"body": "...", "translation": "..."} where '
        'translation is the Simplified Chinese translation of the paragraph. '
        'Return ONLY valid JSON. All Chinese text must be Simplified Chinese, never Korean or Japanese.'
    )
    parsed, _ = call_gemini(prompt, api_key, models)
    body = (parsed.get('body') or '').strip()
    words = len(body.split())
    if not (120 <= words <= 320):
        return None
    return {'body': body, 'translation': (parsed.get('translation') or '').strip()}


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

    api_key = os.environ.get('GEMINI_API_KEY', '').strip()
    models = model_candidates(api_key) if api_key else []

    picked = []
    overlong_pool = []
    fallback_pool = []
    for category, source, url in FEEDS:
        if len(picked) >= MAX_DAILY_ITEMS:
            break
        feed_items = fetch_feed(category, source, url, limit=FEED_SCAN_LIMIT)
        dup_skipped = 0
        found_for_feed = False
        for rank_idx, cand in enumerate(feed_items):
            if cand['url'] and cand['url'] in known_urls:
                dup_skipped += 1
                continue
            if norm_title(cand['title']) in known_titles:
                dup_skipped += 1
                continue
            full_text = (cand.pop('content_body', '') or '').strip()
            origin = 'rss-fulltext'
            if not full_text or _looks_truncated(full_text):
                origin = 'page-fetch'
                full_text = fetch_article_body(cand.get('url', ''), min_words=MIN_ARTICLE_WORDS, max_words=1000, allow_over=True)
            if not full_text or _looks_truncated(full_text):
                print('[skip] short/truncated/blocked article: %s | %s' % (source, (cand.get('title') or '')[:55]))
                fallback_pool.append(cand)
                continue
            wc = len(full_text.split())
            if wc > MAX_ARTICLE_WORDS:
                trimmed = trim_to_words(full_text, max_words=MAX_ARTICLE_WORDS)
                if trimmed and not _looks_truncated(trimmed) and len(trimmed.split()) >= MIN_ARTICLE_WORDS:
                    print('[trim] %d -> %d words at a paragraph boundary: %s | %s' % (
                        wc, len(trimmed.split()), source, (cand.get('title') or '')[:55]))
                    full_text = trimmed
                    wc = len(full_text.split())
                else:
                    print('[defer] over %dw and not trimmable (%d words): %s | %s' % (
                        MAX_ARTICLE_WORDS, wc, source, (cand.get('title') or '')[:55]))
                    cand['summary'] = full_text
                    overlong_pool.append((rank_idx, wc, origin, cand))
                    continue
            cand['summary'] = full_text
            picked.append(cand)
            if cand['url']:
                known_urls.add(cand['url'])
            known_titles.add(norm_title(cand['title']))
            print('[ok] picked (%d/%d, %d words complete, %s): %s | %s' % (
                len(picked), MAX_DAILY_ITEMS, wc, origin, source, (cand.get('title') or '')[:55]
            ))
            found_for_feed = True
            break
        if not found_for_feed:
            print('[info] no %d-%dw complete item accepted from %s (%d already seen)' % (
                MIN_ARTICLE_WORDS, MAX_ARTICLE_WORDS, source, dup_skipped))
    # If fewer than MAX_DAILY_ITEMS fit 150-1000w, keep the shortest COMPLETE >1000w article(s) untouched!
    if len(picked) < MAX_DAILY_ITEMS and overlong_pool:
        # Prefer hotter/higher-ranked lead stories first, then shortest complete length (untouched!)
        overlong_pool.sort(key=lambda t: (t[0], t[1]))
        for rank_idx, wc, origin, cand in overlong_pool:
            if len(picked) >= MAX_DAILY_ITEMS:
                break
            if cand.get('url') and cand['url'] in known_urls:
                continue
            if norm_title(cand.get('title')) in known_titles:
                continue
            picked.append(cand)
            if cand.get('url'):
                known_urls.add(cand['url'])
            known_titles.add(norm_title(cand['title']))
            print('[ok-complete-long] picked intact (%d/%d, %d words, %s): %s | %s' % (
                len(picked), MAX_DAILY_ITEMS, wc, origin, cand.get('source', ''), (cand.get('title') or '')[:55]
            ))
    # Fallback: the article page could not be fetched. Use the RSS excerpt, and when
    # it is too short to read comfortably let Gemini expand it (facts unchanged).
    if len(picked) < MAX_DAILY_ITEMS and fallback_pool:
        for cand in fallback_pool:
            if len(picked) >= MAX_DAILY_ITEMS:
                break
            if cand.get('url') and cand['url'] in known_urls:
                continue
            if norm_title(cand.get('title')) in known_titles:
                continue
            cand.pop('content_body', None)
            excerpt = clean_excerpt(cand.get('summary') or '', max_chars=2500)
            if not excerpt:
                continue
            body = excerpt
            origin = 'rss-excerpt'
            if len(excerpt.split()) < MIN_FALLBACK_WORDS and api_key and len(excerpt.split()) >= MIN_EXPAND_WORDS:
                try:
                    exp = expand_news_with_ai(dict(cand, summary=excerpt), api_key, models)
                except Exception as exc:
                    print('[warn] expand failed: %s' % exc)
                    exp = None
                if exp:
                    body = exp['body']
                    origin = 'ai-expanded'
                    if exp.get('translation'):
                        cand['translation'] = exp['translation']
            if len(body.split()) < MIN_FALLBACK_WORDS:
                print('[skip] fallback too short (%d words): %s | %s' % (
                    len(body.split()), cand.get('source', ''), (cand.get('title') or '')[:55]))
                continue
            cand['summary'] = body
            cand['origin'] = origin
            picked.append(cand)
            if cand.get('url'):
                known_urls.add(cand['url'])
            known_titles.add(norm_title(cand.get('title')))
            print('[fallback] picked %s (%d/%d, %d words): %s | %s' % (
                origin, len(picked), MAX_DAILY_ITEMS, len(body.split()),
                cand.get('source', ''), (cand.get('title') or '')[:55]))
    # A re-run on the same day accumulates today's news instead of pushing the
    # earlier run's items into the archive (which used to flood 往期回顾).
    same_day = [x for x in existing.get('latest', [])
                if str(x.get('date', '')) == today and not str(x.get('id', '')).startswith('n-seed-')]
    seen_today = set()
    merged = []
    for item in picked + same_day:
        key = item.get('url') or norm_title(item.get('title'))
        if not key or key in seen_today:
            continue
        seen_today.add(key)
        merged.append(item)
    picked = merged[:MAX_DAILY_ITEMS]

    for idx, cand in enumerate(picked, 1):
        cand['date'] = today
        cand['id'] = 'n-' + today + '-' + str(idx)
        cand['words'] = len((cand.get('summary') or '').split())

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

    if not picked and not repaired:
        # still clean same-day leftovers out of the archive if a re-run left any
        arch = existing.get('archive', []) or []
        cleaned = [x for x in arch if str(x.get('date', '')) < today]
        if len(cleaned) != len(arch):
            existing['archive'] = cleaned
            with open(OUT_PATH, 'w', encoding='utf-8') as fh:
                json.dump(existing, fh, ensure_ascii=False, indent=2)
            print('[clean] removed %d same-day items from the archive' % (len(arch) - len(cleaned)))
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

    # The archive is for PREVIOUS days only.
    old_latest = [x for x in existing.get('latest', [])
                  if not str(x.get('id', '')).startswith('n-seed-') and str(x.get('date', '')) < today]
    archive = old_latest + existing.get('archive', [])
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=MAX_ARCHIVE_DAYS)).isoformat()
    archive = [x for x in archive if cutoff <= str(x.get('date', '')) < today]

    # Keep the file small: full article text stays in `latest` only. The archive
    # keeps title, link, date, a short excerpt and a short translation.
    slim_archive = []
    for item in archive:
        slim = dict(item)
        slim.pop('content_body', None)
        words = (slim.get('summary') or '').split()
        if len(words) > ARCHIVE_SUMMARY_WORDS:
            slim['summary'] = ' '.join(words[:ARCHIVE_SUMMARY_WORDS]) + ' …'
        tr = slim.get('translation') or ''
        if len(tr) > ARCHIVE_TRANSLATION_CHARS:
            slim['translation'] = tr[:ARCHIVE_TRANSLATION_CHARS] + ' …'
        slim['words'] = len((slim.get('summary') or '').split())
        slim_archive.append(slim)
    slim_archive.sort(key=lambda x: str(x.get('date', '')), reverse=True)
    archive = slim_archive[:MAX_ARCHIVE_ITEMS]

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
    if picked:
        ws = [len((x.get('summary') or '').split()) for x in picked]
        print('[length] min %d / max %d words across %d items' % (min(ws), max(ws), len(ws)))
    print('updated daily-news.json: %d news, %d vocab, paragraph=%s, dialogue=%s, translate=%d, archive=%d' % (
        len(picked), len(out['vocab']), bool(out['paragraph']), bool(out['dialogue']),
        len(out['translate']), len(archive)))


if __name__ == '__main__':
    main()
