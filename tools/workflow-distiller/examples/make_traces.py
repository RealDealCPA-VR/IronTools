"""Generate the example IronTrace runs (deterministic; re-run to refresh).

Two simulated agent workflows, each mixing calls an LLM never needed to make
(extraction, arithmetic, reformatting, keyword classification...) with calls that
really are language generation (empathetic replies, summaries, justifications):

* ``traces/support/train``   — 9 support-desk runs used to distill
* ``traces/support/holdout`` — 3 unseen support-desk runs used by ``verify``
* ``traces/expenses``        — 4 expense-report runs

Usage:  python examples/make_traces.py [OUT_DIR]   (default: examples/traces)
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_TS = datetime(2026, 11, 2, 9, 0, 0, tzinfo=timezone.utc)
SMALL, LARGE = "acme-small", "acme-large"

TICKETS = [
    # train
    dict(id="T-1001", customer="Dana Whitfield", order="ORD-48213", product="router", sku="rt-200-blk",
         total="150.00", pct="25", date="March 5, 2026", tags="billing, refund, Billing, router",
         msg="Hi, I was charged twice for order ORD-48213 and would like a refund for the duplicate payment.",
         prio="medium",
         summary="Customer was double-charged for one order and wants the duplicate payment refunded.",
         reply="Hi Dana, thanks for flagging the duplicate charge - that is frustrating. I've started the refund "
               "for the extra payment and you'll see it within 3-5 business days."),
    dict(id="T-1002", customer="Ravi Menon", order="ORD-50877", product="camera", sku="cm-x1-wht",
         total="89.90", pct="10", date="March 9, 2026", tags="outage, camera, urgent",
         msg="URGENT: the camera app has been down since this morning and order ORD-50877 shows nothing.",
         prio="high",
         summary="The camera app is down and the customer cannot see their order.",
         reply="Ravi, I'm sorry the camera app is down right now. Our engineers are on it and I'll message you "
               "the moment service is restored."),
    dict(id="T-1003", customer="Lena Ortiz", order="ORD-51002", product="speaker", sku="sp-mini-red",
         total="1,240.00", pct="15", date="April 1, 2026", tags="question, speaker, setup, question",
         msg="Quick question about order ORD-51002: how do I pair the speaker with my laptop?",
         prio="low",
         summary="Customer needs help pairing a new speaker with a laptop.",
         reply="Hi Lena! Hold the pairing button for five seconds until the light blinks blue, then pick the "
               "speaker from your laptop's Bluetooth menu."),
    dict(id="T-1004", customer="Tom Becker", order="ORD-52340", product="router", sku="rt-300-gry",
         total="64.50", pct="50", date="April 14, 2026", tags="refund, router, damaged",
         msg="My router arrived damaged (order ORD-52340). Please refund half as we agreed on the phone.",
         prio="medium",
         summary="Router arrived damaged; customer requests the partial refund agreed by phone.",
         reply="Tom, sorry your router arrived damaged. I've confirmed the 50% refund we discussed and it's "
               "on its way back to your card."),
    dict(id="T-1005", customer="Aiko Tanaka", order="ORD-53911", product="camera", sku="cm-x2-blk",
         total="310.00", pct="20", date="May 20, 2026", tags="camera, outage, login, Outage",
         msg="Login is down for everyone in our office, we can't reach order ORD-53911 at all.",
         prio="high",
         summary="An office-wide login outage blocks all access to the customer's orders.",
         reply="Aiko, thank you for reporting this so quickly. We've confirmed a login outage affecting your "
               "region and are restoring access now."),
    dict(id="T-1006", customer="Marco Rossi", order="ORD-54420", product="speaker", sku="sp-max-blu",
         total="45.00", pct="100", date="June 3, 2026", tags="speaker, gift, question",
         msg="Question: can I change the gift message on order ORD-54420 before it ships?",
         prio="low",
         summary="Customer wants to edit the gift message before shipment.",
         reply="Of course, Marco - I've updated the gift message on your order and it will ship with the new "
               "note tomorrow."),
    dict(id="T-1007", customer="Grace Okafor", order="ORD-55102", product="camera", sku="cm-x2-wht",
         total="18.75", pct="100", date="June 21, 2026", tags="checkout, payments, Checkout",
         msg="The payment page is down and our customers can't check out - order ORD-55102 is stuck.",
         prio="high",
         summary="The payment page is down, so checkout fails and an order is stuck.",
         reply="Grace, thanks for the heads-up. Payments are failing for some merchants right now; we're rolling "
               "back the change and your stuck order will complete automatically."),
    dict(id="T-1008", customer="Henrik Dahl", order="ORD-55630", product="router", sku="rt-100-blk",
         total="230.40", pct="12.5", date="July 2, 2026", tags="shipping, refund, Shipping, shipping",
         msg="Please refund the shipping fee on order ORD-55630, it was supposed to be free.",
         prio="medium",
         summary="Customer was charged a shipping fee on an order that should have shipped free.",
         reply="Henrik, you're right - shipping should have been free on that order. I've refunded the fee "
               "and added a note to your account."),
    dict(id="T-1009", customer="Sofia Russo", order="ORD-56004", product="speaker", sku="sp-max-blk",
         total="12.00", pct="75", date="July 15, 2026", tags="warranty, question",
         msg="Question about order ORD-56004: is there a warranty on the speaker?",
         prio="low",
         summary="Customer asks whether the speaker comes with a warranty.",
         reply="Hi Sofia, every speaker includes a two-year warranty; your proof of purchase is the order "
               "confirmation email."),
    # held-out
    dict(id="T-2001", customer="Priya Shah", order="ORD-60011", product="camera", sku="cm-x1-blk",
         total="2,005.50", pct="30", date="July 7, 2026", tags="refund, camera, refund",
         msg="I returned the camera from order ORD-60011 last week; when will my refund arrive?",
         prio="medium",
         summary="Customer returned a camera and is asking when the refund will arrive.",
         reply="Hi Priya, we received your camera on Monday and your refund was issued today - it usually "
               "appears within a few days."),
    dict(id="T-2002", customer="Jonas Berg", order="ORD-60450", product="router", sku="rt-200-wht",
         total="120.00", pct="5", date="August 18, 2026", tags="router, outage, network",
         msg="Our whole network is down after the router update, order ORD-60450. Please help asap!",
         prio="high",
         summary="A router firmware update took the customer's whole network down.",
         reply="Jonas, I'm sorry the update knocked your network offline. Please hold the reset button for "
               "ten seconds; I'm also escalating this to our network team now."),
    dict(id="T-2003", customer="Chloe Martin", order="ORD-61200", product="speaker", sku="sp-mini-grn",
         total="75.25", pct="40", date="September 30, 2026", tags="speaker, colour, question, Colour",
         msg="Question: does the speaker in order ORD-61200 also come in green?",
         prio="low",
         summary="Customer asks whether the speaker is available in green.",
         reply="Great news, Chloe - the mini speaker does come in green, and I can swap your order before it "
               "ships if you'd like."),
]
TEAMS = {"router": "Networking", "camera": "Imaging", "speaker": "Audio"}

EXPENSES = [
    dict(who="Sam Lee", items=[("Taxi to airport", 42.5), ("Hotel, 2 nights", 310.0), ("Dinner with client", 88.4)],
         why="Two-day client visit in Berlin to close the renewal; dinner was with the client's procurement lead."),
    dict(who="Nora Quinn", items=[("Train ticket", 64.0), ("Conference pass", 1250.0)],
         why="Attended the data engineering summit to evaluate streaming vendors for next year's platform work."),
    dict(who="Omar Haddad", items=[("Office chair", 289.99), ("Monitor arm", 74.5), ("USB-C dock", 129.0),
                                   ("Keyboard", 99.0)],
         why="Home-office setup approved under the remote-work policy after the team moved to hybrid."),
    dict(who="Eva Novak", items=[("Flight", 412.3), ("Taxi", 23.7)],
         why="Flew to the Lisbon office for the quarterly planning workshop with the product leads."),
]


def tokens(text: str) -> int:
    return max(1, len(text) // 4)


class TraceWriter:
    def __init__(self, run_id: str, goal: str, start: datetime, inputs: dict | None = None) -> None:
        self.run_id = run_id
        self.events: list[dict] = []
        self.t = start
        self.n_span = 0
        self.emit("run_start", {"goal": goal, "agent": "examples/make_traces.py", "inputs": inputs or {}})

    def emit(self, type_: str, data: dict, span: str | None = None, parent: str | None = None) -> None:
        self.events.append({"v": 1, "run_id": self.run_id, "seq": len(self.events),
                            "ts": round(self.t.timestamp(), 6), "type": type_,
                            "span_id": span, "parent_id": parent, "data": data})

    def llm(self, prompt: str, response: str, model: str = SMALL) -> str:
        self.n_span += 1
        out_tok = tokens(response)
        latency = 220 + 9 * out_tok + (600 if model == LARGE else 0) + (len(prompt) % 97)
        self.t += timedelta(milliseconds=latency)
        self.emit("llm_call", {"model": model, "prompt": prompt, "response": response, "tokens_in": tokens(prompt),
                               "tokens_out": out_tok, "latency_ms": latency}, span=f"llm{self.n_span}")
        return response

    def tool(self, name: str, args: dict, output: object) -> None:
        self.n_span += 1
        cid = f"call{self.n_span}"
        self.emit("tool_call", {"tool": name, "args": args, "call_id": cid}, span=cid)
        self.t += timedelta(milliseconds=35)
        self.emit("tool_result", {"call_id": cid, "ok": True, "output": output, "latency_ms": 35}, parent=cid)

    def end(self, outcome: str) -> None:
        self.emit("run_end", {"status": "success", "outcome": outcome})

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.events), encoding="utf-8",
                        newline="\n")


def dedupe_sort(tags: str) -> str:
    seen, out = set(), []
    for t in (x.strip() for x in tags.split(",")):
        if t.casefold() not in seen:
            seen.add(t.casefold())
            out.append(t)
    return ", ".join(sorted(out, key=str.casefold))


def iso_date(text: str) -> str:
    return datetime.strptime(text, "%B %d, %Y").strftime("%Y-%m-%d")


def support_run(i: int, t: dict) -> TraceWriter:
    w = TraceWriter(f"support-{t['id'].lower()}", f"Resolve support ticket {t['id']}",
                    BASE_TS + timedelta(hours=i), inputs={"ticket_id": t["id"], "customer": t["customer"]})
    msg = t["msg"]
    order_id = w.llm(f"Extract the order ID from this customer message. Reply with the ID only.\n\nMessage: {msg}",
                     t["order"])
    record = {"id": order_id, "customer": {"name": t["customer"], "tier": "gold" if i % 2 else "standard"},
              "total": float(t["total"].replace(",", "")), "currency": "USD", "product": t["product"],
              "placed": t["date"]}
    w.tool("orders.get", {"order_id": order_id}, record)
    w.llm("From this order record, return compact JSON with keys order, customer and total only.\n"
          + json.dumps(record), json.dumps({"order": record["id"], "customer": record["customer"]["name"],
                                            "total": record["total"]}, separators=(",", ":")))
    w.llm(f"Classify the priority of this support ticket as low, medium or high.\nTicket: {msg}\nPriority:",
          t["prio"])
    w.llm(f"Which team owns the product line '{t['product']}'? Answer with the team name only.", TEAMS[t["product"]])
    w.llm("Select the reply language for this ticket. All customers in this workspace are served in English. "
          "Reply with the ISO 639-1 code.", "en")
    w.llm(f"Normalise this SKU to upper case: {t['sku']}", t["sku"].upper())
    w.llm(f"Convert the date {t['date']} to ISO format (YYYY-MM-DD). Reply with the date only.", iso_date(t["date"]))
    refund = float(t["total"].replace(",", "")) * float(t["pct"]) / 100
    w.llm(f"Order total: {t['total']} USD. Refund policy for this case: {t['pct']}% of the order total. "
          "How much should be refunded? Answer with the amount only, two decimals.", f"{refund:.2f}")
    w.llm(f"Clean up these ticket tags: remove duplicates (case-insensitive) and sort alphabetically. "
          f"Return them comma-separated.\nTags: {t['tags']}", dedupe_sort(t["tags"]))
    w.llm(f"Write the email subject line for ticket {t['id']} from {t['customer']}.",
          f"Re: [{t['id']}] Support request from {t['customer']}")
    w.llm(f"Summarise the customer's issue in one sentence.\n\n{msg}", t["summary"], model=LARGE)
    reply = w.llm(f"Write a short, empathetic reply to {t['customer']} about this message. Mention any concrete "
                  f"next step.\n\nMessage: {msg}", t["reply"], model=LARGE)
    w.tool("tickets.reply", {"ticket": t["id"], "body": reply}, {"sent": True})
    w.end(f"replied to {t['id']}")
    return w


def expense_run(i: int, e: dict) -> TraceWriter:
    w = TraceWriter(f"expenses-{i + 1:02d}", f"File expense report for {e['who']}", BASE_TS + timedelta(days=1, hours=i),
                    inputs={"employee": e["who"]})
    lines = [{"description": d, "amount": a} for d, a in e["items"]]
    report = {"employee": e["who"], "currency": "EUR", "lines": lines}
    w.tool("expenses.load", {"employee": e["who"]}, report)
    amounts = ", ".join(f"{a:.2f}" for _, a in e["items"])
    total = sum(a for _, a in e["items"])
    w.llm(f"Add up these expense amounts and reply with the total formatted like EUR 1,234.56.\nAmounts: {amounts}",
          f"EUR {total:,.2f}")
    w.llm("List the description of every line item in this expense report as a JSON array.\n" + json.dumps(report),
          json.dumps([d for d, _ in e["items"]]))
    w.llm(f"Write a two-sentence business justification for {e['who']}'s expense report.\nContext: {e['why']}",
          {
              0: "This trip secured the client renewal by meeting the decision makers in person. "
                 "The dinner was the final negotiation step with procurement.",
              1: "The summit gave direct access to every major streaming vendor in one place. "
                 "It will shorten our vendor evaluation by several weeks.",
              2: "The equipment brings the home office up to our ergonomic standard. "
                 "It was pre-approved under the hybrid work policy.",
              3: "The workshop aligned product leads on next quarter's roadmap. "
                 "Attending in person avoided weeks of asynchronous back-and-forth.",
          }[i], model=LARGE)
    w.end("expense report filed")
    return w


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent / "traces"
    for i, t in enumerate(TICKETS):
        split = "train" if t["id"].startswith("T-1") else "holdout"
        support_run(i, t).write(out / "support" / split / f"{t['id'].lower()}.jsonl")
    for i, e in enumerate(EXPENSES):
        expense_run(i, e).write(out / "expenses" / f"expenses-{i + 1:02d}.jsonl")
    print(f"wrote {len(TICKETS) + len(EXPENSES)} traces under {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
