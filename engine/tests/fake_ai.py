"""A stand-in for the AI providers: answers the OpenAI and the Claude API on one port, for tests and screenshots.
`python tests/fake_ai.py 9999` runs it by itself. It also refuses what the real APIs refuse."""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "test-key"
BY_MONTH = ("select strftime(o.order_date, '%Y-%m') as month, sum(o.order_amount) as revenue from orders o "
            "where o.status <> 'cancelled' group by 1 order by 1")
BY_CATEGORY = ("select p.category, sum(o.order_amount) as revenue from orders o join products p on p.product_id = o.product_id "
               "where o.status <> 'cancelled' group by 1 order by 2 desc")
TOP_CUSTOMERS = ("select c.customer_name, c.city, count(*) as orders, sum(o.order_amount) as revenue from orders o "
                 "join customers c on c.customer_id = o.customer_id group by 1, 2 order by 4 desc limit 10")


def reply(prompt: str, question: str) -> str:
    q = question.lower()
    if "Reply with JSON only: {\"topics\"" in prompt:
        return json.dumps({"topics": [
            {"name": "Sales", "questions": ["Revenue by month", "Top 10 customers by revenue"]},
            {"name": "Products", "questions": ["Which categories sell best?", "Average discount by category"]},
            {"name": "Orders", "questions": ["Orders by status this month", "Share of orders from the app"]}]})
    if "You help a company write down" in prompt:  # terms, for the sample shop or for the schemas of "Company"
        time.sleep(1)
        term = lambda name, meaning, calculation, table, unsure="": {"name": name, "meaning": meaning, "calculation": calculation, "tables": [table], "unsure": unsure}  # noqa: E731
        shop = [term("Net revenue", "What customers paid, after discounts and without cancelled orders", "sum(orders.order_amount - orders.discount_amount) WHERE orders.status <> 'cancelled'", "orders"),
                term("Big order", "An order of more than 5,000", "orders.order_amount > 5000", "orders", "Where a big order starts."),
                term("Loyal customer", "Ordered before", "customers.loyal", "customers")]
        return json.dumps({"terms": [term("Amount sold", "All orders together", "sum(orders.amount)", "sales.orders")] if "sales.orders" in prompt else shop})
    if "You document a database" in prompt:
        if "slow_moves" in prompt:
            time.sleep(3)
        tables = re.findall(r'^\{.*', prompt, re.M)
        return json.dumps({"tables": {t: {"description": f"One row per {t.rstrip('s')}.", "synonyms": [], "columns": {"moves": "How many were moved."} if t == "slow_moves" else {}}
                                      for t in (json.loads(tables[-1]) if tables else {})}})
    if "needs data from separate data sources" in prompt:
        a, b = re.findall(r"^=== Source (\w+) ", prompt, re.M)[:2]
        return json.dumps({
            "queries": {a: BY_CATEGORY, b: "select category, target from category_targets"},
            "matches": [{"left": a, "left_column": "products.category", "left_key": "category", "right": b, "right_column": "category_targets.category", "right_key": "category"}],
            "sql": f"select t.category, s.revenue, t.target as target_revenue from {b} t left join {a} s on s.match_1 = t.match_1 order by 2 desc",
            "explanation": "Compares revenue with the target of each category.", "assumptions": ["Cancelled orders are left out"], "chart": "grouped"})
    if "Answer the user's question using ONLY" in prompt:
        rows = json.loads(re.search(r"^Rows: (.*)", prompt, re.M).group(1))
        top = max(rows, key=lambda r: r[-1] if isinstance(r[-1], (int, float)) else 0) if rows else ["nothing", 0]
        total = sum(r[-1] for r in rows if isinstance(r[-1], (int, float)))
        return (f"**{top[0]}** is the highest, at **₹{top[-1]:,.0f}**.\n- The {len(rows)} rows add up to ₹{total:,.0f}.\n"
                f"- The lowest is ₹{min(r[-1] for r in rows):,.0f}.\nNext: Show this by channel | Compare with last year")
    if "Explain this" in prompt:
        return "This adds up order value for each month. Cancelled orders are left out. The newest month is not finished, so it looks low."
    if "slow" in q:
        time.sleep(3)
    if "help me" in q:
        return json.dumps({"clarification": "Do you mean revenue or number of orders?"})
    if "badly" in q and "That failed with" not in question:
        return json.dumps({"sql": "select nothing_here from orders", "explanation": "", "assumptions": []})
    if "MongoDB aggregation pipelines" in prompt:
        by_month = {"collection": "reviews", "pipeline": [{"$group": {"_id": {"$substrCP": ["$held.on", 0, 7]}, "reviews": {"$sum": 1}}},
                                                         {"$sort": {"_id": 1}}, {"$project": {"_id": 0, "month": "$_id", "reviews": 1}}]}
        return json.dumps({"sql": by_month, "explanation": "Counts the reviews of each month.", "assumptions": [], "chart": "line"})
    if "sold" in q:  # a source with the schemas public and sales
        both = "sales.orders" in prompt and "JOIN customers.id" in prompt
        sql = ("select c.name, sum(o.amount) as total from sales.orders o join customers c on c.id = o.customer_id group by 1 order by 2 desc" if both
               else "select sum(amount) as total from sales.orders" if "sales.orders" in prompt else "select count(*) as customers from customers")
        return json.dumps({"sql": sql, "explanation": "Adds up what was sold.", "assumptions": []})
    sql = "select order_amount, discount_amount from orders" if "every order" in q else TOP_CUSTOMERS if "customer" in q else BY_CATEGORY if "categor" in q else BY_MONTH
    return json.dumps({"sql": sql, "explanation": "Adds up order value, without cancelled orders.",
                       "assumptions": ["Cancelled orders are left out"], "chart": None, "terms": ["Revenue"] if '"Revenue" means' in prompt else []})


REVIEWS = {"collection": "reviews", "pipeline": [{"$group": {"_id": "@month", "reviews": {"$sum": 1}}}]}


def tool(turn: int, question: str, mongo: bool = False) -> tuple[str, dict]:
    if mongo:
        sql = json.dumps(REVIEWS)
        script = [("forecast", {"sql": sql, "horizon": 4, "measure": "reviews", "kind": "total", "date_field": "held.on"}),
                  ("final_answer", {"answer": "The number of reviews should stay about the same.\nNext: By team?", "sql": sql, "assumptions": [], "chart": "line"})]
        return script[min(turn, 1)]
    if "predict" in question.lower() or "forecast" in question.lower():
        script = [("forecast", {"sql": BY_MONTH.replace("month", "period"), "horizon": 3, "measure": "revenue"}),
                  ("final_answer", {"answer": "Revenue should keep growing over the next 3 months.\n- The range widens each month.\nNext: By category?",
                                    "sql": BY_MONTH.replace("month", "period"), "assumptions": [], "chart": "line"})]
    else:
        script = [("find_values", {"text": "mumbay"}), ("run_sql", {"sql": BY_CATEGORY, "purpose": "Revenue by category"}),
                  ("run_sql", {"sql": BY_MONTH, "purpose": "Revenue by month"}),
                  ("final_answer", {"answer": "**Sports** brings in the most revenue.\n- Running shoes lead the category.\nNext: Why did it grow?",
                                    "sql": BY_CATEGORY, "assumptions": ["Cancelled orders are left out"], "chart": "bar"})]
    return script[min(turn, len(script) - 1)]


class Handler(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def log_message(self, *a): pass

    def send(self, status: int, body: dict):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self) -> bool:
        ok = KEY in (self.headers.get("x-api-key"), (self.headers.get("authorization") or "").removeprefix("Bearer "))
        if not ok:
            self.send(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
        return ok

    def do_GET(self):
        if self.path == "/seen":  # for the app walk: how many questions came
            return self.send(200, {"seen": len(Handler.seen)})
        if self.allowed():
            self.send(200, {"object": "list", "has_more": False, "data": [
                {"id": m, "type": "model", "object": "model", "display_name": m, "created_at": "2026-01-01T00:00:00Z", "created": 1, "owned_by": "x"}
                for m in ("claude-opus-5-6", "test-model")]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Handler.seen.append(body)
        if self.allowed():
            (self.claude if self.path.startswith("/v1/messages") else self.openai)(body)

    def claude(self, b: dict):
        bad = next((k for k in ("temperature", "top_p") if k in b), None)
        if bad or b.get("tool_choice", {}).get("type") in ("any", "tool") or b["messages"][-1]["role"] != "user":
            return self.send(400, {"type": "error", "error": {"type": "invalid_request_error", "message": f"{bad} is not supported"}})
        def text(m): return "\n".join(x.get("text", "") for x in m["content"] if x["type"] == "text")
        for m in b["messages"]:  # thinking must come back unchanged
            for x in m["content"]:
                if x["type"] == "thinking" and x.get("signature") != "sig":
                    return self.send(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "thinking changed"}})
        content = [{"type": "thinking", "thinking": "", "signature": "sig"}]
        if b.get("tools"):
            asked = [text(m) for m in b["messages"] if m["role"] == "user" and text(m)]
            name, args = tool(sum(m["role"] == "assistant" and any(x["type"] == "tool_use" for x in m["content"]) for m in b["messages"]), asked[-1], not any(t["name"] == "find_values" for t in b["tools"]))
            content.append({"type": "tool_use", "id": f"toolu_{len(b['messages'])}", "name": name, "input": args})
        else:
            content.append({"type": "text", "text": reply(b.get("system", "") + text(b["messages"][-1]), text(b["messages"][-1]))})
        self.send(200, {"id": "msg_1", "type": "message", "role": "assistant", "model": b["model"], "content": content, "stop_sequence": None,
                        "stop_reason": "tool_use" if b.get("tools") else "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}})

    def openai(self, b: dict):
        msgs = b["messages"]
        message: dict = {"role": "assistant", "content": None}
        if b.get("tools"):
            name, args = tool(sum(bool(m.get("tool_calls")) for m in msgs), [m for m in msgs if m["role"] == "user"][-1]["content"], not any(t["function"]["name"] == "find_values" for t in b["tools"]))
            message["tool_calls"] = [{"id": f"call_{len(msgs)}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
        else:
            system = "".join(m["content"] for m in msgs if m["role"] == "system")
            message["content"] = reply(system + msgs[-1]["content"], msgs[-1]["content"])
        self.send(200, {"id": "c1", "object": "chat.completion", "created": 1, "model": b["model"],
                        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})


def start(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    start(int(sys.argv[1]))
    print("ready", flush=True)
    threading.Event().wait()
