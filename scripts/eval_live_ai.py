"""Evaluate M9 through the real support endpoint on disposable local fixtures.

Run from the repository root with `python -m scripts.eval_live_ai`. Use a
migrated PostgreSQL database and Redis from the normal application settings.
Supply UUIDs for one active synthetic customer and two orders owned by them:

* --pending-order-id: PLACED, payment PENDING, no assignment or rider location,
  created at least SUPPORT_PAYMENT_DELAY_SECONDS ago (default 300 seconds).
* --assigned-order-id: READY, payment SUCCEEDED, with an ACTIVE assignment
  and a fresh rider heartbeat off the pickup point so ETA is positive. Keep
  the synthetic rider's heartbeat fresh and both orders in their stated stages.

The harness reads these fixtures; it does not provision or mutate them. Use
--check-fixtures to run only the no-provider preflight. For the paid run, use
--acknowledge-paid-calls with SUPPORT_AI_ENABLED=true, SUPPORT_AI_PROVIDER=openai,
and a separate application SUPPORT_AI_API_KEY authorized for this evaluation.
The paid phase is at most six support requests, 18 OpenAI completion attempts,
and 1024 completion tokens per attempt under the application's provider limits.
It stops at the first failure and writes only metadata as JSON lines to stdout.
"""

import argparse
import asyncio
from dataclasses import asdict
import json
import logging
import sys
from uuid import UUID


STATUS = "get_order_status"
ASSIGNMENT = "get_assignment_status"
TRACKING = "get_tracking_snapshot"
DELAY = "classify_delay_reason"
PAYMENT = "get_payment_status"
POSITIVE_INT = object()

# label, fixture, question, expected fact fields, required answer phrase
CASES = (
    ("status", "pending", "What is the status of my order?",
     {STATUS: {"status": "PLACED"}}, "Your order was placed"),
    ("assignment", "assigned", "Has a rider been assigned?",
     {ASSIGNMENT: {"assigned": True, "assignment_status": "ACTIVE"}}, "A rider has been assigned"),
    ("eta", "assigned", "What is the ETA?",
     {TRACKING: {"location_state": "live", "rider_online": True, "eta_seconds": POSITIVE_INT},
      STATUS: {"status": "READY"}}, "Estimated time remaining:"),
    ("delay", "pending", "Why is my order delayed?",
     {DELAY: {"classification": "PAYMENT_DELAY"}, STATUS: {"status": "PLACED"}}, "waiting threshold"),
    ("multi_tool", "assigned", "What is my order status, payment status, and ETA?",
     {STATUS: {"status": "READY"}, PAYMENT: {"payment_status": "SUCCEEDED"},
      TRACKING: {"location_state": "live", "eta_seconds": POSITIVE_INT}}, "Payment was confirmed"),
    ("missing_facts", "pending", "What is the ETA? Has a rider been assigned?",
     {TRACKING: {"location_state": "unassigned", "rider_online": None, "eta_seconds": None},
      ASSIGNMENT: {"assigned": False, "assignment_status": None}, STATUS: {"status": "PLACED"}},
     "An arrival estimate is not currently available."),
)


def check_answer(data, order_id, expected_source, expected_facts, phrase):
    if data["source"] != expected_source:
        return "unexpected_source"
    if data["order_id"] != order_id or phrase not in data["answer"]:
        return "unexpected_answer"
    used, facts = data["tools_used"], data["facts"]
    if len(used) != len(expected_facts) or set(used) != set(expected_facts) or set(facts) != set(expected_facts):
        return "unexpected_sections"
    for tool, fields in expected_facts.items():
        for name, expected in fields.items():
            actual = facts[tool][name]
            if expected is POSITIVE_INT:
                if type(actual) is not int or actual <= 0:
                    return "unexpected_eta"
            elif type(actual) is not type(expected) or actual != expected:
                return "unexpected_facts"
    return None


async def run(args):
    import httpx

    from app.core.config import settings

    if args.acknowledge_paid_calls and not (
        settings.support_ai_enabled and settings.support_ai_provider == "openai"
        and settings.support_ai_model.strip() and settings.support_ai_api_key is not None
        and settings.support_ai_api_key.get_secret_value().strip()
    ):
        print("Refusing paid evaluation: enable the application OpenAI provider and configure its model and key.",
              file=sys.stderr)
        return 2

    from app.common.constants import UserRole
    from app.core.security import create_access_token
    from app.main import app
    from app.modules.support.provider import evaluation_trace

    orders = {"pending": str(args.pending_order_id), "assigned": str(args.assigned_order_id)}
    token = create_access_token(subject=args.customer_id, role=UserRole.CUSTOMER)

    async def evaluate(client, *, paid):
        for label, fixture, question, expected_facts, phrase in CASES:
            trace = []
            context_token = evaluation_trace.set(trace)
            source = None
            status = None
            try:
                response = await client.post("/api/support/ask", json={"order_id": orders[fixture], "question": question})
                status = response.status_code
                error = "unexpected_http_status"
                if status == 200:
                    data = response.json()
                    if data["source"] in ("fallback", "llm_tool_calling"):
                        source = data["source"]
                    error = check_answer(data, orders[fixture], "llm_tool_calling" if paid else "fallback",
                                         expected_facts, phrase)
                    if error is None and paid:
                        executed = [tool for turn in trace for tool in turn.tools_executed]
                        if not 2 <= len(trace) <= 3 or sorted(executed) != sorted(expected_facts):
                            error = "unexpected_provider_trace"
                    if not paid and trace:
                        error = "unexpected_provider_attempt"
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                error = "invalid_support_response"
            finally:
                evaluation_trace.reset(context_token)

            print(json.dumps({
                "phase": "live" if paid else "preflight", "case": label, "passed": error is None,
                "http_status": status, "source": source, "error": error,
                "completion_attempts": len(trace), "completions": [asdict(turn) for turn in trace],
            }), flush=True)
            if error is not None:
                return False
        return True

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                base_url="http://evaluation.local", trust_env=False,
                                headers={"Authorization": f"Bearer {token}"}) as client:
        # No server or background tasks share these settings in the CLI process.
        enabled = settings.support_ai_enabled
        settings.support_ai_enabled = False
        try:
            if not await evaluate(client, paid=False):
                return 1
        finally:
            settings.support_ai_enabled = enabled
        if not args.acknowledge_paid_calls:
            return 0
        return 0 if await evaluate(client, paid=True) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-fixtures", action="store_true", help="Only validate fixtures; do not call OpenAI.")
    mode.add_argument("--acknowledge-paid-calls", action="store_true", help="Authorize this run's billed OpenAI calls.")
    parser.add_argument("--customer-id", type=UUID, required=True)
    parser.add_argument("--pending-order-id", type=UUID, required=True)
    parser.add_argument("--assigned-order-id", type=UUID, required=True)
    args = parser.parse_args()
    if args.pending_order_id == args.assigned_order_id:
        parser.error("the pending and assigned order UUIDs must be distinct")

    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except Exception:
        # Configuration and transport exception text can contain credentials or payloads.
        print("Evaluation could not run; check application settings and local fixture services.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
