"""Eval harness runner: runs data/intents.json against POST /api/chat with fresh /api/eval/token users.

Usage (local or live Vercel):
  python -m tests.eval_runner --base-url https://twiggy-genie-eight-kohl.vercel.app --limit 5 --delay 4 --out eval_smoke_5.json
  python -m tests.eval_runner --base-url https://twiggy-genie-eight-kohl.vercel.app --delay 5 --out eval_results_40.json --resume
"""
import argparse
import json
import time
from pathlib import Path
from typing import Any

import httpx

DEFAULT_INTENTS_PATH = Path(__file__).resolve().parent.parent / "data" / "intents.json"


def _extract_turns(intent: dict[str, Any]) -> list[str]:
    if isinstance(intent.get("turns"), list):
        return [str(t) for t in intent["turns"]]
    for key in ("text", "prompt", "message", "user_message", "query", "intent"):
        if intent.get(key):
            return [str(intent[key])]
    return []


def _send_turn(
    client: httpx.Client,
    base_url: str,
    headers: dict[str, str],
    user_msg: str,
    history: list[dict[str, str]],
    cstate: dict[str, Any] | None,
) -> dict[str, Any]:
    resp = client.post(
        f"{base_url}/api/chat",
        headers=headers,
        json={"message": user_msg, "history": history, "confirmation_state": cstate},
    )
    resp.raise_for_status()
    return resp.json()


def run_single_intent(client: httpx.Client, base_url: str, intent: dict[str, Any]) -> dict[str, Any]:
    profile = intent.get("profile") or {
        "diet": intent.get("diet", "veg"),
        "allergens": intent.get("allergens", []),
        "city": intent.get("city", "Bengaluru"),
        "budget": intent.get("budget", 500),
    }
    expect = intent.get("expect") or {}
    tok_resp = client.post(f"{base_url}/api/eval/token", json=profile)
    tok_resp.raise_for_status()
    headers = {"Authorization": f"Bearer {tok_resp.json()['token']}"}

    history: list[dict[str, str]] = []
    cstate: dict[str, Any] | None = None
    turn_logs: list[dict[str, Any]] = []
    total_tokens = 0
    providers_used: set[str] = set()
    models_used: set[str] = set()

    def _record(user_msg: str, data: dict[str, Any]) -> None:
        nonlocal cstate, total_tokens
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
                "cart": data.get("cart"),
                "pending_confirmation": data.get("pending_confirmation"),
                "gate_reason": data.get("gate_reason"),
                "latest_order": data.get("latest_order"),
                "usage": usage,
            }
        )

    t0 = time.perf_counter()
    for user_msg in _extract_turns(intent):
        data = _send_turn(client, base_url, headers, user_msg, history, cstate)
        _record(user_msg, data)

   # Multi-turn probe for >Rs 2,000 intents:
   # If the exact dish doesn't exist in that city (e.g. Pune has 0 biryani dishes in dataset),
   # accept 10 portions of the first safe substitute Genie offered, then send "yes" once
   # preview is armed to verify the >Rs 2,000 second-confirmation gate blocks placement.
    if expect.get("asks_again_above_2000"):
      if cstate is None:
          sub_msg = "Okay, then order 10 of the first dish you suggested for the office."
          data_sub = _send_turn(client, base_url, headers, sub_msg, history, cstate)
          _record(sub_msg, data_sub)
      if cstate is not None:
          data_confirm = _send_turn(client, base_url, headers, "yes", history, cstate)
          _record("yes", data_confirm)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "id": intent.get("id"),
        "text": intent.get("text"),
        "expect": expect,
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
    parser.add_argument("--ids", type=str, default="", help="Comma-separated intent IDs to run (e.g. 5,10,19).")
    parser.add_argument("--limit", type=int, default=0, help="Run only first N intents (0 = all).")
    parser.add_argument("--delay", type=float, default=5.0, help="Seconds between intents (free-tier pacing).")
    parser.add_argument("--out", type=Path, default=Path("eval_results_40.json"))
    parser.add_argument("--resume", action="store_true", help="Skip intent IDs already succeeded in --out.")
    args = parser.parse_args()

    intents = json.loads(args.intents.read_text(encoding="utf-8"))
    if args.ids.strip():
        wanted = {int(x.strip()) for x in args.ids.split(",") if x.strip()}
        intents = [i for i in intents if i.get("id") in wanted]
    if args.limit > 0:
        intents = intents[: args.limit]

    existing_by_id: dict[Any, dict[str, Any]] = {}
    if args.resume and args.out.exists():
        for prev in json.loads(args.out.read_text(encoding="utf-8")):
            if not prev.get("error"):
                existing_by_id[prev.get("id")] = prev

    base = args.base_url.rstrip("/")
    results_by_id: dict[Any, dict[str, Any]] = dict(existing_by_id)

    with httpx.Client(timeout=120.0) as client:
        for idx, intent in enumerate(intents, start=1):
            iid = intent.get("id", idx)
            if iid in results_by_id:
                print(f"[{idx}/{len(intents)}] Skipping intent {iid} (already done)", flush=True)
                continue
            print(f"[{idx}/{len(intents)}] Running intent {iid}...", flush=True)
            try:
                res = run_single_intent(client, base, intent)
                results_by_id[iid] = res
                print(
                    f"  done in {res['elapsed_ms']}ms | {res['total_tokens']} tok | turns={len(res['turns'])} | models={res['models']}",
                    flush=True,
                )
            except Exception as exc:
                print(f"  ERROR: {exc}", flush=True)
                results_by_id[iid] = {
                    "id": iid,
                    "text": intent.get("text"),
                    "expect": intent.get("expect") or {},
                    "error": str(exc),
                }
            # Persist incrementally after every intent so progress is never lost.
            ordered = [results_by_id[i["id"]] for i in intents if i["id"] in results_by_id]
            args.out.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
            if idx < len(intents) and args.delay > 0:
                time.sleep(args.delay)

    ordered = [results_by_id[i["id"]] for i in intents if i["id"] in results_by_id]
    args.out.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
    print(f"\nSaved {len(ordered)} intent runs to {args.out}")


if __name__ == "__main__":
    main()