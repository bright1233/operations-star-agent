"""
x-auto-reply-hermes evening runner.
Runs exactly one scan/select/generate/publish cycle and prints a concise report
for Hermes cron delivery.
"""

import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import auto_reply_runner as runner


def save_drafts(drafts):
    path = os.path.join(runner.SCRIPTS_DIR, "drafts.evening.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(drafts, f, ensure_ascii=False, indent=2)
    return path


def print_report(summary):
    print("\n晚间单轮 X 自动评论结果", flush=True)
    print(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S %z')}", flush=True)
    print(f"扫描候选: {summary['candidate_count']} 条", flush=True)
    print(f"选中目标: {summary['selected_count']} 条", flush=True)
    print(f"生成草稿: {summary['draft_count']} 条", flush=True)
    print(f"发布成功: {summary['posted_count']}/{summary['draft_count']} 条", flush=True)
    if summary.get("drafts_path"):
        print(f"草稿文件: {summary['drafts_path']}", flush=True)
    if summary.get("reason"):
        print(f"结果: {summary['reason']}", flush=True)
    if summary["items"]:
        print("\n明细:", flush=True)
        for item in summary["items"]:
            status = "成功" if item["ok"] else "失败"
            photo = "，带图" if item.get("attachPhoto") else ""
            print(f"- [{status}{photo}] @{item['authorHandle']}: {item['english']}", flush=True)
            print(f"  {item['url']}", flush=True)
            if item.get("chinese"):
                print(f"  中文: {item['chinese']}", flush=True)


def main():
    sel_sys, sel_user_tpl, rep_sys, rep_user_tpl = runner.parse_prompts()
    if not all([sel_sys, sel_user_tpl, rep_sys, rep_user_tpl]):
        raise RuntimeError("Could not parse llm-prompts.md")

    summary = {
        "candidate_count": 0,
        "selected_count": 0,
        "draft_count": 0,
        "posted_count": 0,
        "drafts_path": "",
        "reason": "",
        "items": [],
    }

    runner.event("evening_single_cycle_start")
    driver = runner.connect_browser()
    try:
        runner.ensure_automation_tab(driver)
        driver.get("https://x.com/home")
        runner.rand_wait(3, 6)
        runner.inject_script(driver)

        runner.log("Evening single cycle: scanning timeline...")
        candidates = runner.scan_candidates(driver)
        if candidates is None:
            summary["reason"] = "扫描失败，已跳过本轮。"
            runner.event("evening_single_cycle_end", **summary)
            print_report(summary)
            return
        summary["candidate_count"] = len(candidates)
        if not candidates:
            summary["reason"] = "没有扫描到候选推文。"
            runner.event("evening_single_cycle_end", **summary)
            print_report(summary)
            return

        candidates = runner.enrich_candidates_with_vision(candidates)
        runner.log("Evening single cycle: selecting targets...")
        selected = runner.select_targets(candidates, sel_sys, sel_user_tpl)
        summary["selected_count"] = len(selected)
        if not selected:
            summary["reason"] = "模型没有选中适合评论的目标。"
            runner.event("evening_single_cycle_end", **summary)
            print_report(summary)
            return

        runner.log("Evening single cycle: generating drafts...")
        drafts = runner.generate_drafts(selected, rep_sys, rep_user_tpl)
        summary["draft_count"] = len(drafts)
        if not drafts:
            summary["reason"] = "没有生成可发布的评论草稿。"
            runner.event("evening_single_cycle_end", **summary)
            print_report(summary)
            return

        summary["drafts_path"] = save_drafts(drafts)
        runner.event("evening_drafts_saved", path=summary["drafts_path"], drafts=drafts)

        runner.log("Evening single cycle: publishing...")
        for index, draft in enumerate(drafts, 1):
            item = {
                "url": draft.get("url", ""),
                "authorHandle": draft.get("authorHandle", ""),
                "english": draft.get("english", ""),
                "chinese": draft.get("chinese", ""),
                "attachPhoto": bool(draft.get("attachPhoto")),
                "ok": False,
            }
            try:
                runner.navigate_to_tweet(driver, draft["url"])
                ok = runner.fill_and_post(
                    driver,
                    draft["id"],
                    draft["english"],
                    draft.get("photoPath", ""),
                )
                item["ok"] = bool(ok)
                if ok:
                    summary["posted_count"] += 1
                runner.event("evening_publish_result", index=index, total=len(drafts), ok=bool(ok), draft=draft)
            except Exception as exc:
                item["error"] = str(exc)
                runner.event("evening_publish_exception", index=index, total=len(drafts), draft=draft, error=str(exc))
            summary["items"].append(item)

        summary["reason"] = "本轮完成。"
        runner.event("evening_single_cycle_end", **summary)
        print_report(summary)
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
