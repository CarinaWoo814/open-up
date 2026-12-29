# -*- coding: utf-8 -*-
"""
Import natural English/Chinese sentence pairs from Tatoeba (CC BY 2.0) into
data/sentences.json, so the card pool is no longer limited to the hand-written
library.

    python scripts/import_tatoeba.py --limit 400

Tatoeba sentences are written by native speakers, so they are a good source of
everyday phrasing; the Chinese side makes them usable for translation practice.
"""
import argparse
import json
import os
import re
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'data', 'sentences.json')

TOPICS = [
    ('会议', ['meeting', 'agenda', 'minutes', 'conference']),
    ('订单', ['order', 'invoice', 'delivery', 'shipment']),
    ('客户', ['customer', 'client', 'service', 'complaint']),
    ('价格', ['price', 'discount', 'budget', 'cost']),
    ('项目', ['project', 'deadline', 'schedule', 'task']),
    ('团队', ['team', 'colleague', 'manager', 'staff']),
    ('沟通', ['email', 'message', 'call', 'phone']),
    ('谈判', ['contract', 'negotiation', 'agreement', 'deal']),
    ('汇报', ['report', 'presentation', 'result', 'goal']),
    ('工作', ['work', 'job', 'office', 'business']),
    ('职场', ['interview', 'salary', 'promotion', 'career']),
    ('生活', ['time', 'money', 'family', 'health']),
    ('出行', ['travel', 'hotel', 'flight', 'train']),
    ('饮食', ['food', 'water', 'restaurant', 'coffee']),
    ('日常', ['friend', 'home', 'book', 'weather']),
]

BAD = re.compile(r'(http|www\.|@|\d{4,}|\bTatoeba\b)', re.I)


def fetch(word, page):
    q = urllib.parse.urlencode({'from': 'eng', 'to': 'cmn', 'query': word, 'page': page})
    url = 'https://tatoeba.org/en/api_v0/search?' + q
    req = urllib.request.Request(url, headers={'User-Agent': 'OpenUpBot/1.0 (+https://github.com)'})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode('utf-8'))


def pick_zh(item):
    for group in item.get('translations') or []:
        if not isinstance(group, list):
            continue
        for tr in group:
            if isinstance(tr, dict) and tr.get('lang') == 'cmn' and tr.get('text'):
                return tr['text'].strip()
    return ''


def usable(en, zh):
    words = en.split()
    if not (4 <= len(words) <= 18):
        return False
    if len(en) > 120 or BAD.search(en):
        return False
    if not zh or len(zh) < 2 or len(zh) > 60:
        return False
    if not re.search(r'[A-Za-z]', en):
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=400)
    ap.add_argument('--pages', type=int, default=2)
    ap.add_argument('--sleep', type=float, default=0.35)
    args = ap.parse_args()

    seen = set()
    out = []
    # page by page so every topic gets represented, not just the first few
    for page in range(1, args.pages + 1):
        for topic, words in TOPICS:
            for word in words:
                if len(out) >= args.limit:
                    break
                try:
                    data = fetch(word, page)
                except Exception as exc:
                    print('[warn] %s p%d failed: %s' % (word, page, exc))
                    continue
                for item in data.get('results') or []:
                    if len(out) >= args.limit:
                        break
                    en = (item.get('text') or '').strip()
                    zh = pick_zh(item)
                    if not usable(en, zh):
                        continue
                    key = re.sub(r'[^a-z0-9]+', '', en.lower())
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append({'id': 's' + str(item.get('id')), 'en': en, 'zh': zh, 'topic': topic})
                time.sleep(args.sleep)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print('wrote %d sentences to %s' % (len(out), OUT))


if __name__ == '__main__':
    main()
