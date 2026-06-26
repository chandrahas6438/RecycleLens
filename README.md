# RecycleLens — Deploy & Demo Runbook (GMI AgentBox)

An AI due-diligence worker that reviews a company's sustainability claims, weighs
them against the evidence, and produces a plain-English **greenwashing-risk report**.
No buy/sell language. No invented facts (anything unconfirmed is marked *Unverified*).

**One URL does two jobs:** a clickable demo UI (`GET /`) for live judging, and a
JSON API (`POST /review`) for buyers who "hire" the worker programmatically.

---

## Files
- `app.py` — the agent (FastAPI). Listens on **8080**, calls **GMI MaaS**, serves UI + API.
- `requirements.txt` — pinned deps.
- `Dockerfile` — `linux/amd64`, self-starting on 8080.

The agent's "brain" is `SYSTEM_PROMPT` in `app.py` (the greenwashing rubric +
guardrails + JSON schema). Edit it to tune behavior.

---

## 1. Build (use linux/amd64 — required)
Replace `YOUR_REGISTRY` with your namespace. GHCR is recommended over Docker Hub
to avoid anonymous pull-rate limits (the guide calls this out).

```bash
docker build --platform linux/amd64 -t YOUR_REGISTRY/recyclelens:latest .
```

## 2. Boot test locally (proves the container starts)
You don't need a real MaaS key to confirm it boots — `/review` will return a clean
"MaaS not configured" message, which is exactly what proves the container runs.

```bash
docker run --platform linux/amd64 -p 8080:8080 YOUR_REGISTRY/recyclelens:latest
# open http://localhost:8080  -> UI loads, "Load example" works
```
To test a real review locally, also pass `-e GMI_MAAS_BASE_URL=https://api.gmi-serving.com -e GMI_MAAS_API_KEY=YOUR_KEY -e GMI_MODELS=THE_MODEL_ID`.

## 3. Push to a registry (must be pullable before you register)
```bash
docker push YOUR_REGISTRY/recyclelens:latest
```

## 4. Register on AgentBox
Console → **AgentBox → Register & List → GMI CE Deployment**

| Wizard step | What to enter |
|---|---|
| **1 · Basic Info** | Name: `RecycleLens`. Description: see "Listing copy" below. |
| **2 · Infrastructure** | Docker image source = **Registry URL** `YOUR_REGISTRY/recyclelens:latest` (explicit tag!). Compute: **Standard**. Region: closest to judges. **Toggle MaaS ON** and select a capable instruct model (e.g. a DeepSeek / Qwen / Llama instruct model). |
| **3 · Networking** | **Internal Port = 8080** (matches the app). Protocol HTTPS/2, Listening Port 443. |
| **4 · Env Variables** | Set **`GMI_MODELS`** (plain) to the *exact* model id you selected. If `GMI_MAAS_BASE_URL` isn't auto-injected, set it to `https://api.gmi-serving.com`. **Never set `GMI_MAAS_API_KEY`** — it's injected. |
| **5 · Review & Register** | Register → GMI builds the container. Start the instance to test. |

## 5. Test the live endpoint
```bash
# JSON API
curl -X POST https://YOUR_PUBLIC_URL/review \
  -H 'Content-Type: application/json' \
  -d '{"company":"EcoCycle Packaging","claims_text":"Our products are eco-friendly and made with sustainable materials. We are carbon neutral through offsets. Packaging is 100% recyclable. Net-zero by 2050."}'
```
Then open `https://YOUR_PUBLIC_URL/` in a browser and click **Load example → Run review** for the visual demo.

---

## If a model call fails
- **404 / wrong path** → base URL missing `/v1`. The app appends `/v1` itself; just set `GMI_MAAS_BASE_URL` to the host only.
- **401 / 403** → the model you call in `GMI_MODELS` wasn't selected in Step 2, or a key was hardcoded. Select every model; never hardcode.
- **KeyError / empty** → env-var typo. It is `GMI_MODELS` (with the S), not `GMI_MODEL`.
- **Starts but unreachable** → app must be on container port **8080** (it is); confirm Internal Port = 8080.
- Always check **View Logs** in the console first.

---

## Listing copy (Step 1 description)
> RecycleLens reviews a company's recycling and sustainability disclosures, weighs each
> claim against a greenwashing rubric, and returns a plain-English risk report — evidence
> summary, risk flags, and the exact questions to investigate. Built for retail and
> sustainability-curious investors. Research only; not investment advice.

## 60-second demo script
1. "Investors can't tell real circular-economy companies from green marketing. RecycleLens audits the claims."
2. Open the URL → **Load example** (EcoCycle Packaging). Point out the vague, offset-reliant, uncertified language.
3. **Run review.** Walk the output: overall risk badge → evidence summary (note the *Unverified* labels) → risk flags → questions to investigate.
4. "Same worker, as an API" → show the `curl`. "This is what a buyer hires on the marketplace."
5. Close on the guardrail: "It never says buy or sell, and it never invents a fact — if it can't verify, it says so."
