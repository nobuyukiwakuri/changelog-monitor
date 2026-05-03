import os
import re
import json
import hashlib
from collections import Counter
from datetime import datetime

import requests
import feedparser
from deep_translator import GoogleTranslator
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv()

CHANGELOG_URL = "https://code.claude.com/docs/en/changelog"
CACHE_FILE = os.path.join(os.path.dirname(__file__), "changelog_cache.json")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL")

NEWS_SOURCES = [
    {"name": "ITmedia", "url": "https://rss.itmedia.co.jp/rss/2.0/news_bursts.xml"},
    {"name": "日経クロステック", "url": "https://xtech.nikkei.com/rss/index.rdf"},
    {"name": "日経ビジネス", "url": "https://business.nikkei.com/rss/sns/nb.rdf"},
    {"name": "AWSブログ", "url": "https://aws.amazon.com/jp/blogs/news/feed/"},
]


def fetch_changelog():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(CHANGELOG_URL, wait_until="networkidle", timeout=60000)
        content = page.evaluate("""
            () => {
                for (const sel of ['article', 'main', '[class*="prose"]', '[class*="content"]']) {
                    const el = document.querySelector(sel);
                    if (el && el.innerText.trim().length > 100) return el.innerText;
                }
                return document.body.innerText;
            }
        """)
        browser.close()
        return content


def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"content": "", "hash": "", "seen_news_links": []}


def save_cache(content, seen_news_links):
    data = {
        "content": content,
        "hash": hashlib.md5(content.encode()).hexdigest(),
        "updated_at": datetime.now().isoformat(),
        "seen_news_links": seen_news_links[-500:],  # 上限500件
    }
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_diff(old_content, new_content):
    old_lines = set(old_content.split("\n"))
    new_lines = new_content.split("\n")
    added = [line for line in new_lines if line not in old_lines and line.strip()]
    return "\n".join(added)


def summarize(text, max_lines=15):
    lines = [l.strip() for l in text.split('\n') if len(l.strip()) > 15]
    if len(lines) <= max_lines:
        return '\n'.join(lines)
    words = re.findall(r'\w+', text.lower())
    freq = Counter(words)
    scores = {i: sum(freq[w] for w in re.findall(r'\w+', l.lower())) for i, l in enumerate(lines)}
    top = sorted(sorted(scores, key=scores.get, reverse=True)[:max_lines])
    return '\n'.join(lines[i] for i in top)


def translate(text):
    chunk_size = 4500
    chunks = [text[i:i + chunk_size] for i in range(0, len(text), chunk_size)]
    translator = GoogleTranslator(source="auto", target="ja")
    translated = [translator.translate(chunk) for chunk in chunks]
    return "\n".join(translated)


def fetch_news_diff(seen_links):
    sections = []
    new_links = list(seen_links)
    for source in NEWS_SOURCES:
        try:
            feed = feedparser.parse(source["url"])
            new_entries = [e for e in feed.entries[:10] if e.link not in seen_links]
            if not new_entries:
                continue
            lines = [f"*{source['name']}*"]
            for entry in new_entries:
                lines.append(f"• <{entry.link}|{entry.title}>")
                new_links.append(entry.link)
            sections.append("\n".join(lines))
        except Exception as e:
            print(f"{source['name']} 取得失敗: {e}")
    return "\n\n".join(sections), new_links


def send_slack(text):
    payload = {"text": text}
    response = requests.post(SLACK_WEBHOOK_URL, json=payload, timeout=10)
    response.raise_for_status()


def main():
    print(f"[{datetime.now()}] 監視開始")
    today = datetime.now().strftime("%Y年%m月%d日")

    # Claude Code Changelog
    current_content = fetch_changelog()
    current_hash = hashlib.md5(current_content.encode()).hexdigest()
    cache = load_cache()

    changelog_to_save = cache.get("content", current_content)

    if cache["hash"] != current_hash:
        diff = get_diff(cache.get("content", ""), current_content)
        has_changes = bool(diff.strip()) and bool(cache.get("content"))
        target_text = diff if has_changes else current_content[:4500]
        translated = translate(summarize(target_text))

        if has_changes:
            changelog_msg = f"*[Claude Code] Changelog更新あり - {today}*\n\n{translated}\n\n原文: {CHANGELOG_URL}"
        else:
            changelog_msg = f"*[Claude Code] Changelog最新情報 - {today}*\n\n{translated}\n\n原文: {CHANGELOG_URL}"

        send_slack(changelog_msg)
        changelog_to_save = current_content
        print("Changelog通知完了")
    else:
        print("Changelog変更なし - スキップ")

    # ニュース（前回未掲載分のみ）
    seen_links = set(cache.get("seen_news_links", []))
    news_text, new_seen_links = fetch_news_diff(seen_links)
    if news_text:
        news_msg = f"*[最新ニュース] {today}*\n\n{news_text}"
        send_slack(news_msg)
        print("ニュース通知完了")
    else:
        new_seen_links = list(seen_links)
        print("ニュース新着なし - スキップ")

    save_cache(changelog_to_save, new_seen_links)


if __name__ == "__main__":
    main()
