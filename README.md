# ChamaLedger

ChamaLedger is a treasurer-controlled ledger prototype. Imported M-Pesa messages and WhatsApp notes are evidence and suggestions; only a treasurer's explicit save action creates a ledger entry. Records persist in SQLite, and voided entries remain in the audit trail.

[Read the one-page product brief](docs/chamaledger-brief.pdf).

## Run locally

Requirements: Node.js 20+ and Python 3.10+.

In one terminal, install and start the frontend:

```sh
npm install
npm run dev
```

In a second terminal, install and start the API from the project root. Python 3.10+ and the existing dependencies are sufficient; a virtual environment is optional.

```sh
pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --reload --port 8000
```

Copy `.env.example` to `.env` if you want to configure Groq. The backend reads these variables only; never add a `VITE_` prefix or put the key in frontend code.

```dotenv
GROQ_API_KEY=
GROQ_MODEL_PARSE=openai/gpt-oss-120b
GROQ_MODEL_INSIGHT=openai/gpt-oss-120b
```

Groq requests use the OpenAI-compatible chat completions endpoint with non-streaming strict JSON-schema output and a 15-second timeout. Missing credentials and request/validation errors fall back to basic rules. Never commit `.env`; `.env.example` contains no credentials. If a key has been exposed, revoke it with Groq and replace it.

Open the Vite URL shown in the frontend terminal, normally `http://localhost:5173`. Use the Dashboard, Accounting, and Ledger tabs to review saved data. Load synthetic sample data from the Inbox section. The SQLite database is `backend/chamaledger.sqlite3` by default; set `CHAMALEDGER_DB_PATH` to use another location.

## Deploy to Vercel

Import the repository into Vercel and deploy with the included `vercel.json`. A new Vercel instance initializes SQLite in `/tmp` and loads the synthetic sample records automatically, so the dashboard is populated on first visit. Vercel's filesystem is temporary and instance-local; edits made to the demo ledger are not durable across cold starts or separate instances. Use a persistent database service before storing real or long-lived records.

## Tests

Run the domain tests with the standard library:

```sh
python -m unittest discover -s tests
```

No real personal data should be entered into this prototype. It does not include login, Daraja, interest calculation, or loan approval.