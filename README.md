# Voice platform, phase 1

AI receptionists you can call from a browser. They answer questions, check real
availability, book appointments and take messages.

## Run it

You need Python 3.11 or newer, and accounts with LiveKit, Anthropic and ElevenLabs.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then fill in your keys
.venv/bin/python run.py     # open http://localhost:8000
```

On Windows, double-click `start-windows.bat` instead. It does all of this for you.
Windows on ARM isn't supported by LiveKit's packages yet.

LiveKit Cloud is the easiest start: copy the URL, key and secret from your project
settings. The rest of the system also works with a self-hosted LiveKit server.

## Change or add an agent

Copy a file in `agents/`, change the `id` to match the file name, and edit the rest.
Pick a `voice_id` from your ElevenLabs voice library. Refresh the page to see it.

## How it fits together

| File | Job |
|---|---|
| `agents/*.json` | One business each: hours, services, prices, rules, voice |
| `engine/receptionist.py` | What the agent knows, how it talks, what it can do |
| `engine/providers.py` | Speech to text, Claude, voice. Swap providers here |
| `engine/worker.py` | Joins calls, handles silence and time limits, saves the log |
| `engine/store.py` | Bookings, messages and call logs (SQLite, in `data/`) |
| `web/` | Test page and its small server |

## Test it

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

With `ANTHROPIC_API_KEY` set, this also holds five short text conversations with
Claude, which costs a little. `tests/e2e_call.cjs` runs a whole browser call with
stand-ins for the paid services.

## Before real customers use it

- Audio goes to LiveKit and ElevenLabs, and text goes to Anthropic. The database keeps
  names, phone numbers and transcripts until you delete them. Don't connect a real clinic
  before legal clearance on UAE health data.
- The page has one shared `ACCESS_CODE`, not logins. Client accounts come in phase 3.
- Browsers allow the microphone only on `localhost` or over HTTPS.
- Not in this phase: phone numbers, transfer to staff, changing or cancelling bookings.
