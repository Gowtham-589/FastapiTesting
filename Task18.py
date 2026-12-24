import asyncio
import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
LIVE = os.getenv("TASK18_LIVE", "0") == "1"
KEY = os.getenv("TASK18_KEY") or (os.getenv("CHAT_API_KEY") if LIVE else secrets.token_urlsafe(24))
DB = ROOT / ("task18-live.sqlite3" if LIVE else "task18-demo.sqlite3")
LIMIT = int(os.getenv("TASK18_LIMIT", "20" if LIVE else "3"))
WINDOW = 3600 if LIVE else 60
if not KEY or (LIVE and not os.getenv("GEMINI_API_KEY")):
    raise RuntimeError("Configure TASK18_KEY and GEMINI_API_KEY for live mode")

app = FastAPI(title="Relay")


@contextmanager
def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE IF NOT EXISTS turns(sid TEXT, question TEXT, answer TEXT,
                incoming INTEGER, outgoing INTEGER);
            CREATE TABLE IF NOT EXISTS requests(sent REAL);
            """)
            yield conn
    finally:
        conn.close()


def auth(x_api_key: str = Header("")):
    if not secrets.compare_digest(x_api_key.encode(), KEY.encode()):
        raise HTTPException(401, "Invalid API key")


@app.get("/")
def home():
    return FileResponse(ROOT / "frontend" / "task18.html")


@app.get("/config")
def config():
    # The disposable demo key is only used by the loopback, offline demo.
    return {"live": LIVE, "key": "" if LIVE else KEY}


protected = [Depends(auth)]


@app.post("/sessions", dependencies=protected, status_code=201)
def create():
    sid = str(uuid4())
    with db() as c:
        c.execute("INSERT INTO sessions VALUES (?,NULL)", (sid,))
    return {"id": sid}


@app.get("/sessions", dependencies=protected)
def sessions():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM sessions ORDER BY rowid DESC")]


def check(c, sid):
    if not c.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
        raise HTTPException(404, "Session missing")


@app.get("/sessions/{sid}/messages", dependencies=protected)
def history(sid: str):
    with db() as c:
        check(c, sid)
        rows = c.execute("SELECT * FROM turns WHERE sid=? ORDER BY rowid", (sid,))
        return [{"role": role, "content": text} for r in rows
                for role, text in (("user", r["question"]), ("assistant", r["answer"]))]


@app.get("/sessions/{sid}/usage", dependencies=protected)
def usage(sid: str):
    with db() as c:
        check(c, sid)
        a, b = c.execute("SELECT coalesce(sum(incoming),0), coalesce(sum(outgoing),0) "
                         "FROM turns WHERE sid=?", (sid,)).fetchone()
        return dict(input_tokens=a, output_tokens=b, total_tokens=a+b,
                    estimated_cost_usd=(a*.25+b*1.5)/1_000_000 if LIVE else 0)


@app.delete("/sessions/{sid}", dependencies=protected, status_code=204)
def delete(sid: str):
    with db() as c:
        check(c, sid)
        c.execute("DELETE FROM turns WHERE sid=?", (sid,))
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))


class Prompt(BaseModel):
    content: str = Field(min_length=1, max_length=12000, pattern=r"\S")


async def provider(contents):
    if not LIVE:
        answer = ("Streaming sends small pieces of text as soon as they are available. "
                  "The browser displays each piece immediately. When the last piece arrives, "
                  "Relay saves the complete answer so you can reopen this conversation later.")
        for word in answer.split():
            await asyncio.sleep(.11)
            yield word + " "
        yield (sum(len(m["parts"][0]["text"].split()) for m in contents), len(answer.split()))
        return
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:streamGenerateContent?alt=sse"
    async with httpx.AsyncClient(timeout=30) as client:
        async with client.stream("POST", url, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                                 json={"contents": contents, "generationConfig": {"maxOutputTokens": 512}}) as r:
            r.raise_for_status()
            finished = False
            counts = {}
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                counts = event.get("usageMetadata") or counts
                for item in event.get("candidates", []):
                    for part in item.get("content", {}).get("parts", []):
                        if part.get("text") and not part.get("thought"):
                            yield part["text"]
                    finished |= item.get("finishReason") in ("STOP", "MAX_TOKENS")
            if finished:
                n = counts["promptTokenCount"]
                yield (n, counts["totalTokenCount"]-n)


def reserve(sid):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        check(c, sid)
        now = time.time()
        c.execute("DELETE FROM requests WHERE sent<=?", (now-WINDOW,))
        count, oldest = c.execute("SELECT count(*), min(sent) FROM requests").fetchone()
        if count >= LIMIT:
            raise HTTPException(429, "Rate limit exceeded",
                                headers={"Retry-After": str(max(1, math.ceil(oldest+WINDOW-now)))})
        c.execute("INSERT INTO requests VALUES (?)", (now,))


async def answer(sid, question, contents):
    chunks = []
    counts = None
    try:
        async for part in provider(contents):
            if isinstance(part, tuple):
                counts = part
            else:
                chunks.append(part)
                yield part
        if not counts or not chunks:
            raise ValueError("Incomplete response")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        yield "\nThe assistant is temporarily unavailable. Please try again."
        return
    with db() as c:
        c.execute("INSERT INTO turns VALUES (?,?,?,?,?)", (sid, question, "".join(chunks), *counts))
        c.execute("UPDATE sessions SET title=coalesce(title,?) WHERE id=?", (question[:45], sid))


@app.post("/sessions/{sid}/chat", dependencies=protected)
def chat(sid: str, prompt: Prompt):
    reserve(sid)
    rows = history(sid)[-16:] + [{"role": "user", "content": prompt.content}]
    contents = [{"role": "model" if m["role"] == "assistant" else "user",
                 "parts": [{"text": m["content"]}]} for m in rows]
    return StreamingResponse(answer(sid, prompt.content, contents), media_type="text/plain",
                             headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=18018)
