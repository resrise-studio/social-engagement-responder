import argparse
import json
import os
from datetime import datetime

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANK_PATH = os.path.join(PROJECT_DIR, "data", "linkedin_content_bank.json")


def load_bank() -> dict:
    with open(BANK_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_bank(data: dict) -> None:
    with open(BANK_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def get_next_post(bank: dict) -> dict | None:
    for post in bank.get("posts", []):
        if post.get("status") == "QUEUED":
            return post
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage weekly LinkedIn posting & outreach bank.")
    parser.add_argument("--next", action="store_true", help="Print next queued LinkedIn post")
    parser.add_argument("--mark-posted", type=str, help="Mark a post ID as POSTED")
    parser.add_argument("--templates", action="store_true", help="Print recruiter/client outreach templates")
    args = parser.parse_args()

    bank = load_bank()

    if args.mark_posted:
        for post in bank.get("posts", []):
            if post.get("id") == args.mark_posted:
                post["status"] = "POSTED"
                post["posted_at"] = datetime.now().isoformat(timespec="seconds")
                save_bank(bank)
                print(f"Marked {args.mark_posted} as POSTED.")
                return
        print(f"Post ID {args.mark_posted} not found.")
        return

    if args.templates:
        print(json.dumps(bank.get("outreach_templates", {}), indent=2, ensure_ascii=False))
        return

    nxt = get_next_post(bank)
    if nxt:
        print(f"NEXT_POST_ID: {nxt['id']} | TOPIC: {nxt['topic']}")
        print("-" * 50)
        print(nxt["text"])
    else:
        print("All queued LinkedIn posts have been published! Add new posts to data/linkedin_content_bank.json.")


if __name__ == "__main__":
    main()
