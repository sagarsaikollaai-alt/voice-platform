# Voice platform

One place for a business to collect leads, message them on WhatsApp, follow up, and
answer or call them with an AI that sounds human. Clients use it free and buy credits
for the tasks it does.

- **Leads** from Meta lead ads, Google Ads lead forms, WhatsApp, and Excel or CSV files
- **WhatsApp**: an instant first message, follow-ups, AI replies that can book, staff replies
- **Campaigns** by WhatsApp or AI phone call to a chosen list
- **AI calls**: answers your phone number and calls leads, once a phone line is connected
- **Public website** that explains the service and takes enquiries, at `/`. The dashboard is at `/app`
- **Credits** taken before each task and returned if it fails
- **Owner page** with clients, prices, your cost and your margin

## Run it

On Windows, double-click `start-windows.bat`. On Mac or Linux, with Python 3.11 or newer:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python run.py     # open http://localhost:8000
```

**The first account you create owns the platform.** Create yours at `/app#signup`. Clients then
join with a link from **Owner → Invite a client**; nobody can sign up without one.

## Put it online

You need an Ubuntu 24.04 server (2 processors and 4 GB of memory is a sensible start) and an
address such as `app.example.com` whose DNS **A record** holds the server's IP address. Then, on
the server:

```bash
curl -fsSLO https://raw.githubusercontent.com/sagarsaikollaai-alt/voice-platform/main/deploy/setup.sh
```

```bash
sudo bash setup.sh app.example.com
```

The setup asks for your keys, turns on HTTPS, and prints a private link that creates your owner
account. Run the second command again to update or to add keys you skipped. To change a key, edit
`/opt/voice-platform/.env` and run `sudo systemctl restart voice-platform`. Both end calls in progress, so choose a quiet time.

The database is copied every day to `/var/backups/voice-platform` and kept for 14 days. That
folder is on the same server, so also turn on your hosting company's own backups.

## Two addresses

| Address | Who it is for | What it shows |
|---|---|---|
| Your website, such as `www.example.com` | People finding out about you | Services, questions and an enquiry form. No prices, sign-up or payments |
| `PUBLIC_URL`, such as `app.example.com` | Your clients | Sign-in, dashboard and credits |

One server runs both. Enquiries arrive as leads in your own account, marked "Website", and
follow your own automation. Already have a website? Link its button to `PUBLIC_URL` and don't
point the first address here.
Windows on ARM isn't supported by LiveKit's packages yet.

## Practice mode

Anything without its keys runs in practice mode. WhatsApp messages appear in Chats but
aren't sent, and you can write back as the customer. Replies are fixed text until
`ANTHROPIC_API_KEY` is set. Practice tasks use trial credits so you can see the charges.

## Connect the real services

| For | You need | Where it goes |
|---|---|---|
| AI replies | Anthropic key | `.env` |
| Voice calls | LiveKit, Anthropic and ElevenLabs keys | `.env` |
| WhatsApp | Meta app and a WhatsApp Business number | App secret in `.env`, each client's number in Settings |
| Meta lead ads | The same Meta app, and a page token | Settings |
| Google leads | Lead form webhook | Copy the address and key from Settings |
| Payments | Razorpay account | `.env` |
| Calls to phones | A phone provider connected to LiveKit as an outbound SIP trunk | `.env` |

Meta, Google and Razorpay send notices to your platform, so it must be hosted at a public
`https://` address, set as `PUBLIC_URL`. Sending from your own computer works without that;
receiving doesn't. In the Meta app, subscribe `PUBLIC_URL/hooks/meta` to `messages` on
WhatsApp and `leadgen` on Page. Connecting other companies' accounts also needs Meta's
business verification and app review.

**Who pays Meta:** message fees go to the card on the WhatsApp account that sends. If a
client connects their own account, Meta bills them directly, so lower your message price.
You pay only when the account is yours.

## Phone calls

Buy a number from a phone provider that works with LiveKit and make two SIP trunks:

- **Calling out:** put the outbound trunk's ID in `.env` as `SIP_OUTBOUND_TRUNK_ID`.
- **Answering:** make an inbound trunk for the number, then this dispatch rule in LiveKit.
  Give the number to a client on the Owner page.

```json
{
  "dispatch_rule": {
    "rule": { "dispatchRuleIndividual": { "roomPrefix": "in-" } },
    "roomConfig": { "agents": [{ "agentName": "receptionist", "metadata": "{\"inbound\": true}" }] }
  }
}
```

A server that is too busy turns calls away, and a turned-away phone call is not tried again.
Run the platform on a server with capacity to spare, and watch its load as clients join.

## How the money moves

1. A client buys credits with Razorpay, which pays your bank account, usually after a few days.
2. Their tasks use **your** Anthropic, ElevenLabs and LiveKit accounts. Clients never see the keys.
3. Those accounts recharge from your company card. Turn on automatic recharge in each one and
   set a monthly limit you can afford. The platform can't move money from your bank to them.
4. The Owner page shows what clients paid, how much to keep for the APIs, and what is yours.

Because APIs charge you before Razorpay pays out, keep some money in the account at the start.
Clients can't spend more than they bought, so usage never runs ahead of their payments.

## Selling in other countries

`hub/world.py` holds what Meta and phone companies charge in each country. The prices on the
Owner page are for India. Elsewhere, clients also pay twice the extra cost, so a dear country
never loses money. Countries without a listed rate use the highest one. The message rates come
from published copies of Meta's October 2026 rates and the phone rates are rough, so check both
before launching in a country. Clients outside India see and pay US dollars, without GST; ask
your accountant how to invoice exports. Turn on international payments in Razorpay first.

`BRAND` in `.env` sets the name on the website. `python make_voices.py` records voice clips for
it with your ElevenLabs account; the clips section stays hidden until then.

## How it fits together

| Path | Job |
|---|---|
| `hub/flow.py` | Task queue: charge, run, retry, follow up |
| `hub/money.py` | Credits, prices, call charges |
| `hub/world.py` | Country costs, currency, and calling hours by time zone |
| `hub/brain.py` | AI WhatsApp replies |
| `hub/channels.py` | WhatsApp, Meta and Razorpay |
| `hub/leads.py`, `hub/accounts.py` | Lead files and records; sign-in and client settings |
| `engine/` | Voice calls: what the AI knows and does, voices, call log |
| `web/` | Dashboard, test call page and server |
| `agents/*.json` | Sample businesses, which only the owner sees |

Everything is saved in `data/`. Back it up, including `data/secret.key`, which protects
the saved access tokens.

## Test it

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
node tests/e2e_platform.cjs
```

`tests/e2e_call.cjs` runs whole voice calls with stand-ins for the paid services. With
`ANTHROPIC_API_KEY` set, pytest also holds five short conversations with Claude.

## Before real customers use it

- Contact only people who agreed. In India, business calls also need the right number
  series and registration with your phone provider. Check the rules where you operate.
- It keeps names, phone numbers and transcripts until you delete them. Deleting a lead
  removes their chat, but not bookings, staff messages or call logs.
- Run one copy at a time. SQLite suits a first version; move to Postgres before many clients.
- Not built yet: password reset, several staff per client, buying ads, GST invoices,
  transferring a call to a person, privacy and terms pages.
