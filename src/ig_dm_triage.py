"""
Resrise Studio - Multi-Agent Instagram DM Triage & Cleanup
==========================================================
3-Agent Pipeline for @brand_alpha, @brand_beta, and @creator_primary:
  1. InboxScannerAgent   : Opens Instagram Direct Inbox via Playwright profile.
  2. TriageClassifierAgent: Classifies threads into KEEP_REPLY, LEAVE_GROUP, or DELETE_SPAM.
  3. InboxActionAgent    : Sends persona-matched replies, leaves unwanted groups, deletes spam.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from swarm_orchestrator import call_ai_if_available

DEFAULT_ACCOUNTS = ["brand_alpha", "brand_beta", "creator_primary", "creator_secondary", "resrise"]
TRIAGE_LOG_PATH = PROJECT_DIR / "data" / "dm_triage_log.json"

SPAM_PATTERNS = [
    r"\bcrypto\b", r"\bforex\b", r"\btrading\b", r"\bbetting\b", r"\bcasino\b",
    r"\bfollow for follow\b", r"\bf4f\b", r"\bpromo\b", r"\bpaid promotion\b",
    r"\bdm for collab\b", r"\bambassador\b", r"\bwhatsapp\b", r"\btelegram me\b",
    r"\bearn money\b", r"\binvestment\b", r"\bgiveaway winner\b", r"\bloan\b",
]

IMPORTANT_PATTERNS = [
    r"\bbrand\b", r"\bcampaign\b", r"\bsponsor\b", r"\bpr\b", r"\bpackage\b",
    r"\bsaree\b", r"\boutfit\b", r"\bdress\b", r"\bblazer\b", r"\blink\b",
    r"\bprice\b", r"\bwhere\b", r"\bshoot\b", r"\binvite\b", r"\bevent\b",
    r"\bstyling\b", r"\bmagazine\b", r"\bagency\b", r"\bresrise\b",
]


def get_chrome_profile_dir(account: str) -> str:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    return os.path.join(local_app_data, "Google", "Chrome", "User Data - Automation", account)


class TriageClassifierAgent:
    """Agent 2: Classifies each DM thread into KEEP_REPLY, LEAVE_GROUP, or DELETE_SPAM."""

    @staticmethod
    def classify_thread(
        account: str,
        sender: str,
        preview: str,
        is_group: bool = False,
        member_count: int = 2,
    ) -> dict:
        text = (preview or "").strip()
        low = text.lower()

        # 1. Unwanted group chats -> LEAVE_GROUP unless explicitly brand/studio
        combined_low = (sender + " " + text).lower()
        looks_like_group = (
            is_group
            or member_count > 2
            or any(
                gk in combined_low
                for gk in (
                    "collab share hub",
                    "share hub",
                    "new messages",
                    "4+ new",
                    "added you",
                )
            )
        )
        if looks_like_group:
            if any(k in combined_low for k in ("resrise", "brand deal", "campaign brief")):
                return {
                    "action": "KEEP_REPLY",
                    "reason": "Work/brand group chat",
                    "reply": TriageClassifierAgent.draft_reply(account, sender, text),
                }
            return {
                "action": "LEAVE_GROUP",
                "reason": "Unwanted group chat — leave to keep inbox clean",
                "reply": "",
            }

        # 2. Clear spam -> DELETE_SPAM
        if any(re.search(pat, low) for pat in SPAM_PATTERNS):
            return {
                "action": "DELETE_SPAM",
                "reason": "Matched spam/unsolicited promo keywords",
                "reply": "",
            }

        # 3. Important brand / outfit / product questions -> KEEP_REPLY
        if any(re.search(pat, low) for pat in IMPORTANT_PATTERNS):
            return {
                "action": "KEEP_REPLY",
                "reason": "High-value brand/collab or outfit inquiry",
                "reply": TriageClassifierAgent.draft_reply(account, sender, text, is_important=True),
            }

        # 4. Very short low-effort pings ("hi", "hello", single emoji) -> DELETE_SPAM
        cleaned = re.sub(r"[^\w\s]", "", low).strip()
        if len(cleaned) <= 4 and cleaned in ("hi", "hey", "hii", "yo", "ok", "nice", ""):
            return {
                "action": "DELETE_SPAM",
                "reason": "Low-effort ping / emoji-only message",
                "reply": "",
            }

        # 5. Default genuine message -> KEEP_REPLY
        return {
            "action": "KEEP_REPLY",
            "reason": "Genuine DM worth keeping & replying",
            "reply": TriageClassifierAgent.draft_reply(account, sender, text),
        }

    @staticmethod
    def draft_reply(account: str, sender: str, message_text: str, is_important: bool = False) -> str:
        low = (message_text or "").lower().strip()
        # Never send random/generic replies to reactions, attachments, or empty pings
        if any(x in low for x in ("reacted ", "liked a message", "sent an attachment", "you sent", "you:")):
            return ""
        if len(low.split()) < 2 and not any(q in low for q in ("?", "price", "link", "collab", "cost")):
            return ""

        prompt = (
            f"You are @{account} replying on Instagram DM to @{sender}.\n"
            f"Conversation context / their latest message:\n'''{message_text[:400]}'''\n\n"
            "Rules:\n"
            "1. Reply naturally like a real human creator in 1 short sentence (max 20 words).\n"
            "2. Directly answer what they actually asked. If they didn't ask anything clear or it's just noise, reply exactly: SKIP\n"
            "3. Never include hashtags, affiliate links unless they asked for a link/price, or robotic filler like 'Let me check the details'.\n"
        )
        ai_reply = call_ai_if_available(prompt)
        if ai_reply:
            cleaned = ai_reply.strip().strip('"')
            if cleaned.upper() == "SKIP" or len(cleaned.split()) > 35:
                return ""
            return cleaned
        if is_important:
            return "Thanks for reaching out! Could you share a few more details on what you're looking for?"
        return ""


class InboxScannerAgent:
    """Agent 1: Reads Instagram Direct Inbox threads via Playwright Chrome profile."""

    @staticmethod
    def scan_inbox(account: str, max_threads: int = 20) -> list[dict]:
        from playwright.sync_api import sync_playwright

        profile_dir = get_chrome_profile_dir(account)
        if not os.path.exists(profile_dir):
            raise FileNotFoundError(f"Chrome profile not found for @{account}: {profile_dir}")

        threads: list[dict] = []
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto("https://www.instagram.com/direct/inbox/", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)

                if "accounts/login" in page.url:
                    raise RuntimeError(f"@{account} is not logged in (redirected to login)")

                # Dismiss "Turn on Notifications" popup if shown
                not_now = page.locator("button:has-text('Not Now')").first
                if not_now.is_visible(timeout=2000):
                    not_now.click()
                    page.wait_for_timeout(1000)

                rows = page.locator("div[role='listitem'], div[role='button'][tabindex='0']").all()
                seen_senders = set()
                for row in rows:
                    if len(threads) >= max_threads:
                        break
                    try:
                        txt = (row.inner_text(timeout=1000) or "").strip()
                        if not txt or len(txt) < 2:
                            continue
                        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                        sender = lines[0] if lines else "Unknown"
                        if sender in seen_senders or sender.lower() in ("messages", "requests", "primary", "general"):
                            continue
                        seen_senders.add(sender)
                        preview = " ".join(lines[1:3]) if len(lines) > 1 else ""
                        is_group = ("," in sender) or ("group" in preview.lower()) or ("added you" in preview.lower())
                        threads.append({
                            "sender": sender,
                            "preview": preview,
                            "is_group": is_group,
                        })
                    except Exception:
                        continue
            finally:
                context.close()
        return threads


class InboxActionAgent:
    """Agent 3: Executes KEEP_REPLY, LEAVE_GROUP, and DELETE_SPAM safely (or dry-run)."""

    @staticmethod
    def run_triage(
        accounts: list[str],
        execute: bool = False,
        max_threads: int = 20,
    ) -> dict:
        report: dict[str, dict] = {}
        for acc in accounts:
            acc_report = {"scanned": 0, "keep_reply": [], "leave_group": [], "delete_spam": [], "error": ""}
            try:
                threads = InboxScannerAgent.scan_inbox(acc, max_threads=max_threads)
                acc_report["scanned"] = len(threads)
                for th in threads:
                    decision = TriageClassifierAgent.classify_thread(
                        acc,
                        sender=th["sender"],
                        preview=th["preview"],
                        is_group=th["is_group"],
                    )
                    entry = {**th, **decision, "executed": False}
                    if decision["action"] == "KEEP_REPLY":
                        acc_report["keep_reply"].append(entry)
                    elif decision["action"] == "LEAVE_GROUP":
                        acc_report["leave_group"].append(entry)
                    else:
                        acc_report["delete_spam"].append(entry)
            except Exception as exc:
                acc_report["error"] = str(exc)

            if execute and not acc_report["error"] and (
                acc_report["keep_reply"] or acc_report["leave_group"] or acc_report["delete_spam"]
            ):
                InboxActionAgent._apply_browser_actions(acc, acc_report)

            report[acc] = acc_report

        TRIAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        TRIAGE_LOG_PATH.write_text(
            json.dumps({"timestamp": datetime.now().isoformat(), "execute": execute, "accounts": report}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return report

    @staticmethod
    def _apply_browser_actions(account: str, acc_report: dict) -> None:
        from playwright.sync_api import sync_playwright

        profile_dir = get_chrome_profile_dir(account)
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto("https://www.instagram.com/direct/inbox/", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3500)

                # Reply to KEEP_REPLY (cap at 5 per run for safety)
                for item in acc_report["keep_reply"][:5]:
                    try:
                        row = page.locator(f"text={item['sender']}").first
                        if not row.is_visible(timeout=2000):
                            continue
                        row.click()
                        page.wait_for_timeout(1500)
                        box = page.locator("div[role='textbox'][contenteditable='true']").first
                        if box.is_visible(timeout=2000):
                            box.click()
                            box.fill(item["reply"])
                            page.keyboard.press("Enter")
                            item["executed"] = True
                            time.sleep(2)
                    except Exception:
                        continue

                # Leave unwanted groups / delete spam (cap at 5 per run)
                for item in (acc_report["leave_group"] + acc_report["delete_spam"])[:5]:
                    try:
                        row = page.locator(f"text={item['sender']}").first
                        if not row.is_visible(timeout=2000):
                            continue
                        row.click()
                        page.wait_for_timeout(1200)
                        info_btn = page.locator("div[role='button']:has(svg[aria-label='Conversation information'])").first
                        if not info_btn.is_visible(timeout=2000):
                            info_btn = page.locator("svg[aria-label='Conversation information']").first
                        if info_btn.is_visible(timeout=2000):
                            info_btn.click(force=True)
                            page.wait_for_timeout(1500)
                            label = "Leave" if item["action"] == "LEAVE_GROUP" else "Delete"
                            btn = page.locator(f"div[role='button']:has-text('{label}'), button:has-text('{label}'), span:has-text('{label} chat')").first
                            if btn.is_visible(timeout=2000):
                                btn.click()
                                page.wait_for_timeout(800)
                                confirm = page.locator("button:has-text('Leave'), button:has-text('Delete')").last
                                if confirm.is_visible(timeout=2000):
                                    confirm.click()
                                    item["executed"] = True
                                    time.sleep(1.5)
                    except Exception:
                        continue
            finally:
                context.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Resrise 3-Agent Instagram DM Triage & Cleanup")
    parser.add_argument("-a", "--account", default="all", help="Account handle or 'all' (3 core accounts)")
    parser.add_argument("--execute", action="store_true", help="Execute replies, group-leaves, and spam deletions live")
    parser.add_argument("--max-threads", type=int, default=20, help="Max inbox threads to scan per account")
    args = parser.parse_args()

    accounts = DEFAULT_ACCOUNTS if args.account.lower() == "all" else [args.account.lstrip("@").lower()]
    mode = "LIVE EXECUTE" if args.execute else "DRY-RUN AUDIT"
    print(f"=== Resrise DM Triage ({mode}) ===")
    report = InboxActionAgent.run_triage(accounts, execute=args.execute, max_threads=args.max_threads)
    for acc, data in report.items():
        if data["error"]:
            print(f"  @{acc}: ERROR -> {data['error']}")
            continue
        print(
            f"  @{acc}: scanned={data['scanned']} | "
            f"keep/reply={len(data['keep_reply'])} | "
            f"leave_group={len(data['leave_group'])} | "
            f"delete_spam={len(data['delete_spam'])}"
        )


if __name__ == "__main__":
    main()
