#!/usr/bin/env python3
"""
Fetch daily overseas English news from public RSS feeds (Tech, World, Business, Science),
maintain a rolling 365-day deduplicated archive in daily-news.json, and optionally use
GEMINI_API_KEY (or OPENAI_API_KEY) from GitHub Secrets to generate Chinese translations
and high-level vocabulary highlights.
"""
import datetime
import html
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET

OUT_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "daily-news.json")
MAX_ARCHIVE = 365

FEEDS = [
    ("港媒经济", "SCMP Economy", "https://www.scmp.com/rss/318421/feed"),
    ("港媒科技", "SCMP Tech", "https://www.scmp.com/rss/36/feed"),
    ("港媒商业", "SCMP Business", "https://www.scmp.com/rss/92/feed"),
    ("全球时事", "BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("商业财经", "BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("科技趋势", "The Verge", "https://www.theverge.com/rss/index.xml"),
    ("科技趋势", "TechCrunch", "https://techcrunch.com/feed/"),
    ("科学文化", "NPR News", "https://feeds.npr.org/1001/rss.xml"),
]


def strip_html(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_rss_items(category: str, source: str, url: str, limit: int = 2):
    items = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DailyPulseBot/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        # RSS 2.0
        for item in root.findall(".//item")[:limit]:
            title = strip_html(item.findtext("title") or "")
            desc = strip_html(item.findtext("description") or "")
            link = (item.findtext("link") or "").strip()
            if title and len(desc) >= 40:
                items.append({
                    "category": category,
                    "source": source,
                    "title": title,
                    "summary": desc[:420],
                    "url": link,
                })
        # Atom fallback (The Verge uses Atom)
        if not items:
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            for entry in root.findall(".//atom:entry", ns)[:limit]:
                title = strip_html(entry.findtext("atom:title", default="", namespaces=ns))
                summary = strip_html(
                    entry.findtext("atom:summary", default="", namespaces=ns)
                    or entry.findtext("atom:content", default="", namespaces=ns)
                )
                link_el = entry.find("atom:link", ns)
                link = link_el.attrib.get("href", "") if link_el is not None else ""
                if title and len(summary) >= 40:
                    items.append({
                        "category": category,
                        "source": source,
                        "title": title,
                        "summary": summary[:420],
                        "url": link,
                    })
    except Exception as exc:
        print(f"[WARN] Failed {source}: {exc}")
    return items


def enrich_with_gemini(item: dict, api_key: str) -> dict:
    """Optional: call Gemini REST API if GEMINI_API_KEY is set in GitHub Secrets."""
    prompt = (
        "You are an English coach helping a Chinese professional reach fluent business & daily English.\n"
        f"Headline: {item['title']}\n"
        f"Raw excerpt: {item['summary']}\n\n"
        "Return strict JSON with keys:\n"
        '- "summary": a clean, natural, 75-110 word English paragraph suitable for reading aloud/shadowing.\n'
        '- "translation": accurate, natural Chinese translation of the summary.\n'
        '- "highlights": array of 3 objects {"word": "...", "meaning": "..."} for useful phrases/words.\n'
        "Return ONLY valid JSON without markdown fences."
    )
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.0-flash:generateContent?key={api_key}"
    )
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }).encode("utf-8")
    req = urllib.request.Request(
        endpoint, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(text)
    if parsed.get("summary"):
        item["summary"] = parsed["summary"].strip()
    if parsed.get("translation"):
        item["translation"] = parsed["translation"].strip()
    if isinstance(parsed.get("highlights"), list):
        item["highlights"] = parsed["highlights"][:4]
    return item


def main():
    today = datetime.date.today().isoformat()
    existing = {"updatedAt": today, "latest": [], "archive": []}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            pass

    seen_urls = {x.get("url") for x in existing.get("latest", []) + existing.get("archive", []) if x.get("url")}
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    picked = []
    for category, source, url in FEEDS:
        for cand in fetch_rss_items(category, source, url, limit=2):
            if cand["url"] and cand["url"] in seen_urls:
                continue
            cand["date"] = today
            cand["id"] = f"n-{today}-{len(picked)+1}"
            cand.setdefault("translation", "（提示：在 GitHub Secrets 中填入免费 GEMINI_API_KEY 后，这里将每天自动生成中文翻译与重点词。）")
            cand.setdefault("highlights", [])
            if gemini_key:
                try:
                    cand = enrich_with_gemini(cand, gemini_key)
                except Exception as exc:
                    print(f"[WARN] Gemini enrich skipped for {cand['title']}: {exc}")
            picked.append(cand)
            if cand["url"]:
                seen_urls.add(cand["url"])
            break  # 1 fresh pick per feed category -> up to 5 diverse items per day!

    if not picked:
        print("No new RSS items fetched today; keeping existing file.")
        return

    # Move old real latest items into archive
    old_latest = [x for x in existing.get("latest", []) if not str(x.get("id", "")).startswith("n-seed-")]
    archive = old_latest + existing.get("archive", [])
    archive = archive[:MAX_ARCHIVE]

    out = {
        "updatedAt": today,
        "note": "每日由 GitHub Actions 自动抓取海外公开 RSS 并更新归档。",
        "latest": picked,
        "archive": archive,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"Updated daily-news.json with {len(picked)} fresh items (archive size: {len(archive)}).")


if __name__ == "__main__":
    main()
