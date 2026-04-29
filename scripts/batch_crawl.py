#!/usr/bin/env python3
"""小红书批量爬虫（反爬感知版）

基于 xiaohongshu-skills CLI，增加分批慢速、智能退避、断点续爬能力。

Usage:
    python batch_crawl.py crawl-user --user-id ID --xsec-token TOKEN --output out.json
    python batch_crawl.py resume --state /tmp/xhs_crawl_xxx.json
    python batch_crawl.py status --state /tmp/xhs_crawl_xxx.json
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from datetime import datetime, timezone, timedelta

# ─── 配置 ───────────────────────────────────────────────────────────────────

# xiaohongshu-skills 可能是同级目录或上级目录的子目录
_SKILL_DIR = Path(__file__).resolve().parent.parent
_candidates = [
    _SKILL_DIR / "xiaohongshu-skills" / "scripts" / "cli.py",       # 子目录
    _SKILL_DIR.parent / "xiaohongshu-skills" / "scripts" / "cli.py", # 同级目录
    Path.home() / ".openclaw" / "workspace" / "skills" / "xiaohongshu-skills" / "scripts" / "cli.py",
]
XHS_CLI = next((p for p in _candidates if p.exists()), _candidates[1])
PYTHON = sys.executable

DEFAULT_BATCH_SIZE = 6
DEFAULT_BATCH_DELAY = 90      # seconds between batches
DEFAULT_REQUEST_DELAY = 12    # seconds between individual requests
DEFAULT_MAX_RETRIES = 3

CST = timezone(timedelta(hours=8))


# ─── 数据结构 ───────────────────────────────────────────────────────────────

@dataclass
class PostInfo:
    feed_id: str
    xsec_token: str
    title: str = ""
    index: int = 0

@dataclass
class CrawlState:
    user_id: str
    xsec_token: str
    nickname: str = ""
    total_posts: int = 0
    completed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)   # feed_id -> reason
    pending: list[dict] = field(default_factory=list)       # list of {feed_id, xsec_token, title, index}
    results: list[dict] = field(default_factory=list)       # collected data
    state_file: str = ""
    created_at: str = ""
    updated_at: str = ""

    def save(self):
        if not self.state_file:
            ts = int(time.time())
            self.state_file = f"/tmp/xhs_crawl_{ts}.json"
        self.updated_at = datetime.now(CST).isoformat()
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, ensure_ascii=False, indent=2)
        return self.state_file

    @classmethod
    def load(cls, path: str) -> "CrawlState":
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    @property
    def progress(self) -> str:
        done = len(self.completed)
        total = self.total_posts or (done + len(self.pending))
        pct = (done / total * 100) if total > 0 else 0
        return f"{done}/{total} ({pct:.0f}%)"


# ─── CLI 调用封装 ───────────────────────────────────────────────────────────

def _run_cli(*args: str, timeout: int = 30) -> dict:
    """调用 xiaohongshu-skills CLI，返回解析后的 JSON。"""
    cmd = [PYTHON, str(XHS_CLI)] + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"success": False, "error": f"CLI output parse error: {result.stdout[:200]}"}


def check_login() -> bool:
    data = _run_cli("check-login")
    return data.get("logged_in", False)


def get_user_profile(user_id: str, xsec_token: str) -> dict:
    return _run_cli("user-profile", "--user-id", user_id, "--xsec-token", xsec_token)


def get_feed_detail(feed_id: str, xsec_token: str) -> dict:
    return _run_cli("get-feed-detail", "--feed-id", feed_id, "--xsec-token", xsec_token)


def is_blocked(data: dict) -> bool:
    """检查返回是否表示被反爬拦截。"""
    if data.get("success") == False:
        err = data.get("error", "")
        return "验证" in err or "扫码" in err or "不可访问" in err
    return False


# ─── 反爬感知延迟 ───────────────────────────────────────────────────────────

def human_delay(base: float = DEFAULT_REQUEST_DELAY):
    """模拟人类操作的随机延迟。"""
    jitter = random.uniform(-2, 3)
    delay = base + jitter
    print(f"  ⏳ 等待 {delay:.1f}s ...")
    time.sleep(max(3, delay))


def batch_pause(base: float = DEFAULT_BATCH_DELAY):
    """批次间暂停。"""
    delay = base + random.uniform(-15, 20)
    print(f"\n🔄 批次暂停 {delay:.0f}s（模拟浏览其他页面）...")
    time.sleep(max(30, delay))


def extra_break():
    """每 2-3 个批次额外休息。"""
    delay = random.uniform(30, 60)
    print(f"  ☕ 额外休息 {delay:.0f}s ...")
    time.sleep(delay)


def casual_browse():
    """随机浏览行为（降低检测概率）。
    
    直接 navigate 到 explore 页面会增加页面访问次数，
    所以只在批次间做，且概率较低。
    """
    pass  # 预留：未来可调用 list-feeds 模拟浏览


# ─── 核心爬取逻辑 ───────────────────────────────────────────────────────────

def crawl_user(user_id: str, xsec_token: str, output: str,
               batch_size: int = DEFAULT_BATCH_SIZE,
               batch_delay: float = DEFAULT_BATCH_DELAY,
               request_delay: float = DEFAULT_REQUEST_DELAY,
               max_retries: int = DEFAULT_MAX_RETRIES,
               no_comments: bool = False) -> CrawlState:
    """批量抓取用户所有帖子的评论。"""

    # 1. 检查登录
    print("🔐 检查登录状态...")
    if not check_login():
        print("❌ 未登录，请先运行 xiaohongshu-skills 登录")
        sys.exit(1)

    # 2. 获取用户帖子列表
    print(f"📋 获取用户 {user_id} 的帖子列表...")
    profile = get_user_profile(user_id, xsec_token)
    feeds = profile.get("feeds", [])
    nickname = profile.get("basicInfo", {}).get("nickname", "")
    print(f"  博主：{nickname}，共 {len(feeds)} 篇帖子")

    # 3. 初始化状态
    state = CrawlState(
        user_id=user_id,
        xsec_token=xsec_token,
        nickname=nickname,
        total_posts=len(feeds),
        pending=[{"feed_id": f["id"], "xsec_token": f["xsecToken"],
                  "title": f.get("displayTitle", ""), "index": f.get("index", i)}
                 for i, f in enumerate(feeds)],
        created_at=datetime.now(CST).isoformat(),
    )
    state.save()
    print(f"💾 状态文件: {state.state_file}")

    # 4. 分批爬取
    return _crawl_loop(state, output, batch_size, batch_delay, request_delay, max_retries)


def _crawl_loop(state: CrawlState, output: str,
                batch_size: int, batch_delay: float,
                request_delay: float, max_retries: int) -> CrawlState:
    """核心爬取循环，支持断点续爬。"""

    batch_index = 0
    posts_in_batch = 0
    dynamic_batch_size = batch_size

    while state.pending:
        # 检查是否需要开始新批次
        if posts_in_batch >= dynamic_batch_size:
            batch_index += 1
            posts_in_batch = 0

            # 批次间暂停
            batch_pause(batch_delay)

            # 每 2 个批次额外休息
            if batch_index % 2 == 1:
                extra_break()

        # 取下一篇
        post_info = state.pending.pop(0)
        feed_id = post_info["feed_id"]
        xsec_token = post_info["xsec_token"]
        title = post_info.get("title", "")
        idx = post_info.get("index", 0)

        print(f"\n📝 [{state.progress}] 抓取: {title or feed_id}")

        # 尝试抓取（含重试）
        success = False
        for attempt in range(max_retries):
            data = get_feed_detail(feed_id, xsec_token)

            if is_blocked(data):
                print(f"  🚫 触发反爬验证！")
                state.failed[feed_id] = "blocked"
                state.save()

                # 等待用户手动扫码
                _wait_for_unblock()

                # 降低批次大小
                dynamic_batch_size = max(3, dynamic_batch_size // 2)
                print(f"  📉 降低批次大小为 {dynamic_batch_size}")

                # 重试这篇
                continue

            if data.get("success") == False:
                err = data.get("error", "unknown")
                print(f"  ❌ 失败 (attempt {attempt+1}): {err[:80]}")
                if attempt < max_retries - 1:
                    time.sleep(5 * (attempt + 1))
                continue

            # 成功
            note_data = data.get("note", {})
            comments = data.get("comments", [])
            result = {
                "feed_id": feed_id,
                "title": note_data.get("title", ""),
                "content": note_data.get("desc", ""),
                "ip_location": note_data.get("ipLocation", ""),
                "like_count": note_data.get("interactInfo", {}).get("likedCount", "0"),
                "comment_count": note_data.get("interactInfo", {}).get("commentCount", "0"),
                "comments": comments,
            }
            state.results.append(result)
            state.completed.append(feed_id)
            state.save()

            # 保存增量输出
            _save_output(state, output)

            print(f"  ✅ 成功 ({len(comments)} 条评论)")
            success = True
            break

        if not success:
            state.failed[feed_id] = "max_retries_exceeded"
            state.save()

        posts_in_batch += 1

        # 请求间延迟
        if state.pending:
            human_delay(request_delay)

        # 每 3 篇额外休息
        if len(state.completed) % 3 == 0 and len(state.completed) > 0:
            time.sleep(random.uniform(15, 30))

    # 完成
    print(f"\n🎉 爬取完成！成功 {len(state.completed)}，失败 {len(state.failed)}")
    _save_output(state, output)
    return state


def _wait_for_unblock():
    """等待用户手动扫码解除验证。"""
    print("\n" + "=" * 60)
    print("⚠️  需要你手动操作：")
    print("  1. 在 Chrome 浏览器中打开 xiaohongshu.com")
    print("  2. 完成弹出的扫码验证")
    print("  3. 完成后按 Enter 继续...")
    print("=" * 60)
    input()

    # 等待并确认恢复
    print("🔍 确认恢复中...")
    for i in range(60):
        if check_login():
            # 测试性访问
            print("  测试性访问...")
            time.sleep(3)
            return True
        time.sleep(5)
    print("  ⏰ 等待超时，尝试继续...")
    return True


def _save_output(state: CrawlState, output_path: str):
    """保存最终输出。"""
    output = {
        "user_id": state.user_id,
        "nickname": state.nickname,
        "crawl_time": datetime.now(CST).isoformat(),
        "total_posts": state.total_posts,
        "successful": len(state.completed),
        "blocked": len(state.failed),
        "failed_ids": list(state.failed.keys()),
        "posts": state.results,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)


# ─── 断点续爬 ───────────────────────────────────────────────────────────────

def resume_crawl(state_path: str, output: str = "",
                 batch_size: int = DEFAULT_BATCH_SIZE,
                 batch_delay: float = DEFAULT_BATCH_DELAY,
                 request_delay: float = DEFAULT_REQUEST_DELAY,
                 max_retries: int = DEFAULT_MAX_RETRIES) -> CrawlState:
    """从断点恢复爬取。"""
    state = CrawlState.load(state_path)
    print(f"📂 恢复爬取: {state.nickname}")
    print(f"  已完成: {len(state.completed)}, 待爬取: {len(state.pending)}, 失败: {len(state.failed)}")

    if not output:
        output = f"/tmp/xhs_results_{state.user_id}.json"

    if not state.pending:
        print("✅ 所有帖子已爬取完毕")
        return state

    return _crawl_loop(state, output, batch_size, batch_delay, request_delay, max_retries)


# ─── 状态查询 ───────────────────────────────────────────────────────────────

def show_status(state_path: str):
    """显示爬取进度。"""
    state = CrawlState.load(state_path)
    print(f"📊 爬取进度: {state.progress}")
    print(f"  博主: {state.nickname} ({state.user_id})")
    print(f"  已完成: {len(state.completed)}")
    print(f"  失败: {len(state.failed)} → {list(state.failed.keys())[:5]}")
    print(f"  待爬取: {len(state.pending)}")
    print(f"  创建时间: {state.created_at}")
    print(f"  更新时间: {state.updated_at}")


# ─── CLI ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="小红书批量爬虫（反爬感知版）")
    sub = parser.add_subparsers(dest="command")

    # crawl-user
    p_crawl = sub.add_parser("crawl-user", help="批量抓取用户帖子")
    p_crawl.add_argument("--user-id", required=True)
    p_crawl.add_argument("--xsec-token", required=True)
    p_crawl.add_argument("--output", required=True, help="输出 JSON 文件路径")
    p_crawl.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    p_crawl.add_argument("--batch-delay", type=float, default=DEFAULT_BATCH_DELAY)
    p_crawl.add_argument("--request-delay", type=float, default=DEFAULT_REQUEST_DELAY)
    p_crawl.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES)
    p_crawl.add_argument("--no-comments", action="store_true")

    # resume
    p_resume = sub.add_parser("resume", help="从断点恢复")
    p_resume.add_argument("--state", required=True, help="状态文件路径")
    p_resume.add_argument("--output", default="")
    p_resume.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    p_resume.add_argument("--batch-delay", type=float, default=DEFAULT_BATCH_DELAY)
    p_resume.add_argument("--request-delay", type=float, default=DEFAULT_REQUEST_DELAY)
    p_resume.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES)

    # status
    p_status = sub.add_parser("status", help="查看进度")
    p_status.add_argument("--state", required=True)

    args = parser.parse_args()

    if args.command == "crawl-user":
        crawl_user(
            user_id=args.user_id,
            xsec_token=args.xsec_token,
            output=args.output,
            batch_size=args.batch_size,
            batch_delay=args.batch_delay,
            request_delay=args.request_delay,
            max_retries=args.max_retries,
            no_comments=args.no_comments,
        )
    elif args.command == "resume":
        resume_crawl(
            state_path=args.state,
            output=args.output,
            batch_size=args.batch_size,
            batch_delay=args.batch_delay,
            request_delay=args.request_delay,
            max_retries=args.max_retries,
        )
    elif args.command == "status":
        show_status(args.state)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
