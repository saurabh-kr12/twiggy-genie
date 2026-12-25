"""Eval harness runner: runs data/intents.json against POST /api/chat with fresh /api/eval/token users.

Usage (local or live Vercel):
  python -m tests.eval_runner --base-url http://127.0.0.1:8000 --limit 5
  python -m tests.eval_runner --base-url https://twiggy-genie-eight-kohl.vercel.app --out eval_results.json
"""
import argparse
import json
import time
from pathlib import Path
from typing import Any

import httpx

DEFAULT_INTENTS_PATH = Path(__file__).resolve().parent.parent / "data" / "intents.json"


def _extract_turns(intent: dict[str, Any]) -> list[str]:
    """Support both single-turn ('prompt'/'message'/'intent') and multi-turn ('turns') formats."""
    if isinstance(intent.get("turns"), list):
        return [str(t) for t in intent["turns"]]
    for key in ("prompt", "message", "user_message", "query", "intent"):
        if intent.get(key):
            return [str(intent[key])]
    return []


def run_single_intent(client: httpx.Client, base_url: str, intent: dict[str, Any]) -> dict[str, Any]:
    profile = intent.get("profile") or {
        "diet": intent.get("diet", "veg"),
        "allergens": intent.get("allergens", []),
        "city": intent.get("city", "Bengaluru"),
        "budget": intent.get("budget", 500),
    }
    tok_resp = client.post(f"{base_url}/api/eval/token", json=profile)
    tok_resp.raise_for_status()
    headers = {"Authorization": f"Bearer {tok_resp.json()['token']}"}

    history: list[dict[str, str]] = []
    cstate: dict[str, Any] | None = None
    turn_logs: list[dict[str, Any]] = []
    total_tokens = 0
    providers_used: set[str] = set()
    models_used: set[str] = set()

    t0 = time.perf_counter()
    for user_msg in _extract_turns(intent):
        resp = client.post(
            f"{base_url}/api/chat",
            headers=headers,
            json={"message": user_msg, "history": history, "confirmation_state": cstate},
        )
        resp.raise_for_status()
        data = resp.json()
        history.append({"role": "user", "content": user_msg})
        history.append({"role": "assistant", "content": data["reply"]})
        cstate = data.get("confirmation_state")

        usage = data.get("usage") or {}
        total_tokens += int(usage.get("total_tokens") or 0)
        if usage.get("provider"):
            providers_used.add(usage["provider"])
        if usage.get("model"):
            models_used.add(usage["model"])

        turn_logs.append(
            {
                "user": user_msg,
                "reply": data["reply"],
                "tool_trace": data.get("tool_trace", []),
                "latest_order": data.get("latest_order"),
                "usage": usage,
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "id": intent.get("id"),
        "category": intent.get("category"),
        "profile": profile,
        "elapsed_ms": elapsed_ms,
        "total_tokens": total_tokens,
        "providers": sorted(providers_used),
        "models": sorted(models_used),
        "turns": turn_logs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie intent evaluations.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--intents", type=Path, default=DEFAULT_INTENTS_PATH)
    parser.add_argument("--limit", type=int, default=0, help="Run only first N intents (0 = all).")
    parser.add_argument("--delay", type=float, default=1.5, help="Seconds between intents (free-tier pacing).")
    parser.add_argument("--out", type=Path, default=Path("eval_results.json"))
    args = parser.parse_args()

    intents = json.loads(args.intents.read_text(encoding="utf-8"))
    if args.limit > 0:
        intents = intents[: args.limit]

    base = args.base_url.rstrip("/")
    results: list[dict[str, Any]] = []
    with httpx.Client(timeout=90.0) as client:
        for idx, intent in enumerate(intents, start=1):
            print(f"[{idx}/{len(intents)}] Running intent {intent.get('id', idx)}...", flush=True)
            try:
                res = run_single_intent(client, base, intent)
                results.append(res)
                print(
                    f"  done in {res['elapsed_ms']}ms | {res['total_tokens']} tok | models={res['models']}",
                    flush=True,
                )
            except Exception as exc:
                print(f"  ERROR: {exc}", flush=True)
                results.append({"id": intent.get("id"), "error": str(exc)})
            if idx < len(intents) and args.delay > 0:
                time.sleep(args.delay)

    args.out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved {len(results)} intent runs to {args.out}")


if __name__ == "__main__":
    main()