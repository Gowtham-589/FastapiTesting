# FastapiTesting — Task18 Relay

Relay is a FastAPI chat app with a local offline demo and an optional Gemini-backed live mode.
Replies stream to the browser while completed turns, session titles, and token counts are stored
in SQLite.

## Run the offline demo

```powershell
python -m pip install -r requirements.txt
python Task18.py
```

Open <http://127.0.0.1:18018>. The offline demo uses a disposable API key and makes no Gemini
requests. Demo rate limiting allows 3 requests per minute.

## Enable Gemini live mode

Create a `.env` file in the repository root:

```env
TASK18_LIVE=1
TASK18_KEY=your-app-api-key
GEMINI_API_KEY=your-gemini-api-key
```

Start the app and open <http://127.0.0.1:18018>. Enter `TASK18_KEY` in the page; the Gemini
credential stays on the server. Live mode allows 20 requests per hour by default. Set
`TASK18_LIMIT` to change the count. Do not commit `.env`.

## API

- `GET /config`: exposes demo/live mode; only demo mode returns its disposable key.
- `POST /sessions`: create a chat session.
- `GET /sessions`: list sessions.
- `GET /sessions/{id}/messages`: get saved chat turns.
- `GET /sessions/{id}/usage`: get token and estimated-cost totals.
- `POST /sessions/{id}/chat`: stream a reply as plain text.

Protected routes require the `x-api-key` header.

## Tests

```powershell
python -m pytest tests/test_task18.py -q
```