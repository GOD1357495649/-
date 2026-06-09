"""
Twitter 推文监控 → WxPusher → 微信
通过 Nitter RSS 获取推文，去重后推送到微信
支持本地运行和 GitHub Actions 定时运行
"""

import feedparser
import requests
import json
import os
import re
from datetime import datetime

# ── 配置 ──────────────────────────────────────────────
# 优先用环境变量（GitHub Actions），否则用默认值（本地测试）
TWITTER_USERNAME = os.environ.get("TWITTER_USERNAME", "@alpha123cc")
TWITTER_ID = TWITTER_USERNAME.lstrip("@")

# Nitter 实例列表（按优先级排列，一个挂了自动试下一个）
NITTER_INSTANCES = os.environ.get(
    "NITTER_INSTANCES",
    "nitter.net,nitter.poast.org,nitter.catsarch.com"
).split(",")
NITTER_RSS_URLS = [f"https://{host.strip()}/{TWITTER_ID}/rss" for host in NITTER_INSTANCES]

WXPUSHER_URL = "https://wxpusher.zjiecode.com/api/send/message"
APP_TOKEN = os.environ["WXPUSHER_APP_TOKEN"]  # 必须通过环境变量或 GitHub Secrets 设置
UID = os.environ["WXPUSHER_UID"]

# 状态文件路径（与脚本同目录）
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(SCRIPT_DIR, "seen.json")
MAX_SEEN = 5000  # 只保留最新 5000 条记录，防止文件无限变大


def load_seen() -> list[str]:
    """加载已推送的推文 guid 列表"""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if len(data) > MAX_SEEN:
                data = data[-MAX_SEEN:]
            return data
    return []


def save_seen(seen: list[str]) -> None:
    """保存已推送的推文 guid 列表"""
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False)


def push_to_wechat(title: str, link: str) -> dict | None:
    """通过 WxPusher 推送一条消息到微信，返回 API 响应，失败返回 None"""
    if len(title) > 500:
        title = title[:497] + "..."

    content = f"{title}\n{link}"
    data = {
        "appToken": APP_TOKEN,
        "content": content,
        "contentType": 1,
        "uids": [UID],
    }
    try:
        resp = requests.post(WXPUSHER_URL, json=data, timeout=20)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        print(f"  [ERROR] 推送请求失败: {e}")
        return None


def nitter_to_twitter_link(nitter_link: str) -> str:
    """
    把 Nitter 链接转换为 x.com 链接
    https://nitter.net/alpha123cc/status/2064268355276808529#m
    → https://x.com/alpha123cc/status/2064268355276808529
    """
    match = re.search(r"/status/(\d+)", nitter_link)
    if match:
        tweet_id = match.group(1)
        return f"https://x.com/{TWITTER_ID}/status/{tweet_id}"
    return nitter_link


def fetch_rss() -> tuple[str, bytes] | None:
    """
    尝试从多个 Nitter 实例拉取 RSS，返回 (实例URL, RSS内容)
    所有实例都失败返回 None
    """
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TwitterMonitor/1.0)"}
    for url in NITTER_RSS_URLS:
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            print(f"  [OK] 成功从 {url.split('/')[2]} 拉取")
            return (url, resp.content)
        except requests.RequestException as e:
            print(f"  [WARN] {url.split('/')[2]} 失败: {e}")
            continue
    return None


def main():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 开始拉取 RSS...")

    # ── 1. 拉取 RSS（多实例容错） ──
    result = fetch_rss()
    if result is None:
        print("  [ERROR] 所有 Nitter 实例均不可用，跳过本次运行")
        return
    _, rss_content = result

    feed = feedparser.parse(rss_content)

    if not feed.entries:
        if feed.bozo:
            print(f"  [WARN] RSS 解析异常: {feed.bozo_exception}")
        print("  [INFO] 没有获取到推文，跳过本次运行")
        return

    # ── 2. 去重 ──
    is_first_run = not os.path.exists(STATE_FILE)
    seen = load_seen()
    print(f"  已记录 {len(seen)} 条已推送推文")

    new_tweets: list[tuple[str, str, str]] = []  # (guid, title, link)
    for entry in feed.entries:
        guid = entry.get("guid") or entry.get("link")
        if guid and guid not in seen:
            title = entry.get("title", "(无文字)")
            raw_link = entry.get("link", "")
            link = nitter_to_twitter_link(raw_link)
            new_tweets.append((guid, title, link))

    # 首次运行：只记录不推送，避免历史推文轰炸
    if is_first_run:
        for guid, _, _ in new_tweets:
            seen.append(guid)
        save_seen(seen)
        print(f"  [INFO] 首次运行，已静默标记 {len(new_tweets)} 条现有推文（不推送）")
        print(f"  [INFO] 从下次运行开始，只推送真正新发的推文")
        return

    if not new_tweets:
        print("  [INFO] 没有新推文")
        return

    # ── 3. 推送（按时间正序，旧推文先发） ──
    new_tweets.reverse()
    print(f"  发现 {len(new_tweets)} 条新推文，开始推送...")

    success_count = 0
    for guid, title, link in new_tweets:
        print(f"  推送: {title[:60]}...")
        result = push_to_wechat(title, link)

        if result is not None:
            code = result.get("code")
            if code == 1000:
                seen.append(guid)
                success_count += 1
                print(f"    [OK] 推送成功")
            else:
                msg = result.get("msg", "未知错误")
                print(f"    [FAIL] API 返回错误: code={code}, msg={msg}")
        else:
            print(f"    [FAIL] 推送失败，下次运行会重试")

    # ── 4. 保存状态 ──
    save_seen(seen)
    print(f"  本次推送: {success_count}/{len(new_tweets)} 条成功")
    print(f"  总计已推送: {len(seen)} 条")
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 完成")


if __name__ == "__main__":
    main()
