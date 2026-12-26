"""What the Quality page lists. An answer and its vote are in the chat; `answer` is the part of them to search and count,
written with the chat. So a deleted chat, or an answer that was asked again, leaves nothing behind."""
import json
from datetime import datetime, timedelta, timezone

from repository import db

LISTED = 200


def _repairs(r: dict) -> int:
    """How often the AI had to correct its own query. An investigation has its failed queries in the steps."""
    return max(len(r.get("attempts") or []) - 1, 0) + sum(1 for s in r.get("steps") or [] if s.get("tool") == "run_sql" and s.get("error"))


def index(chat: str, messages: list[dict], at: str) -> bool:
    """Call it in the transaction that saves the chat. at: the time for answers that are new here. True: one was just voted down."""
    others = json.dumps((messages[0].get("others") if messages else None) or [])
    before = {r["id"]: r for r in db.rows("select id, vote from answer where chat = ?", chat)}
    kept, disliked = set(), False
    for m, asked in zip(messages, [{}, *messages]):
        r = m.get("result")
        if not isinstance(r, dict) or r.get("status") not in ("ok", "failed"):
            continue
        vote = m.get("vote") or {}
        kept.add(m["id"])
        disliked |= vote.get("value") == -1 and (before.get(m["id"]) or {}).get("vote") != -1
        db.execute("insert into answer (chat, id, others, question, sql, status, repairs, error, model, vote, reason, note, created_at) "
                   "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict (chat, id) do update set reason = excluded.reason, note = excluded.note, "
                   "resolved_at = case when excluded.vote = -1 and vote is not -1 then null else resolved_at end, vote = excluded.vote",
                   chat, m["id"], others, asked.get("text") or r.get("question") or "", r.get("sql"), r["status"], _repairs(r), r.get("error"), r.get("model"),
                   vote.get("value"), vote.get("reason"), vote.get("note"), at)
    for gone in before.keys() - kept:
        db.execute("delete from answer where chat = ? and id = ?", chat, gone)
    return disliked


def fill(chat: str = "") -> None:
    """Chats from before this table, or saved meanwhile by version 1.0.0, which does not know it."""
    for c in db.rows("select id from conversations where ? in ('', id) and not exists (select 1 from answer where chat = conversations.id)", chat):
        r = db.row("select messages, updated_at from conversations where id = ?", c["id"])
        index(c["id"], json.loads(r["messages"]), r["updated_at"])


def answers(source: str) -> dict:
    """source: only what was asked about this one. "": all."""
    with db.transaction():
        db.execute("delete from answer where chat not in (select id from conversations)")
        fill()
    of = "from answer a join conversations c on c.id = a.chat where (? in ('', c.source) or instr(a.others, ?))"
    args = source, json.dumps(source)
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    counts = db.row(f"select coalesce(sum(a.status = 'ok'), 0) as answers, count(a.vote) as votes, coalesce(sum(a.vote = 1), 0) as good {of} and a.created_at > ?", *args, since)
    attention = db.rows("select a.chat, a.id, a.others, a.question, a.sql, a.status, a.repairs, a.error, a.model, a.vote, a.reason, a.note, "
                        f"a.created_at as at, c.source {of} and a.resolved_at is null "
                        "and (a.vote = -1 or (a.vote is null and (a.status = 'failed' or a.repairs >= 2))) order by a.created_at desc, a.rowid desc limit ?", *args, LISTED)
    return {**counts, "attention": [{**a, "others": json.loads(a["others"])} for a in attention]}


def resolve(chat: str, answer: str, done: bool) -> bool:
    return db.execute("update answer set resolved_at = ? where chat = ? and id = ?", db.now() if done else None, chat, answer) > 0


# ── the last test of each verified question ───────────────────────────────


def tests(source: str) -> dict[str, dict]:
    return {r["question"]: {"sql": r["sql"], **json.loads(r["result"])} for r in db.rows("select question, sql, result from verified_test where source = ?", source)}


def keep_test(source: str, question: str, sql: str, result: dict) -> None:
    db.execute("insert or replace into verified_test (source, question, sql, result) values (?, ?, ?, ?)", source, question, sql, json.dumps(result, default=str))


def forget_test(source: str, question: str) -> None:
    db.execute("delete from verified_test where source = ? and question = ?", source, question)


def forget_tests(source: str) -> None:
    db.execute("delete from verified_test where source = ?", source)
