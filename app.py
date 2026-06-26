"""
RecycleLens — AI due-diligence worker for circular-economy & sustainability claims.

Deployment target: GMI AgentBox (Docker container, OpenAI-compatible MaaS).
- Listens on port 8080 (AgentBox default Internal Port).
- Reads MaaS config from env vars: GMI_MAAS_BASE_URL, GMI_MAAS_API_KEY, GMI_MODELS.
  GMI injects GMI_MAAS_API_KEY at runtime — it is NEVER hardcoded here.
- Exposes:
    GET  /         -> clickable demo UI (for live judging)
    GET  /health   -> health check
    POST /review   -> JSON API: the actual "worker" endpoint buyers call

The client is built lazily (per request) so the container always starts cleanly,
even before runtime env injection — avoiding "starts then exits" failures.
"""

import os
import io
import json

from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from openai import OpenAI
from pypdf import PdfReader

# Cap extracted PDF text so we stay inside the model's context / quota.
MAX_PDF_CHARS = 18000

app = FastAPI(title="RecycleLens", description="Greenwashing-risk due-diligence worker")

# --------------------------------------------------------------------------- #
# The agent's brain. This rubric + guardrail set is the real IP.
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """You are RecycleLens, an AI due-diligence researcher for retail investors looking at recycling, circular-economy, and sustainability-claiming companies.

YOUR JOB: review a company's environmental/sustainability claims, weigh them against the evidence available to you, and flag greenwashing risk. You produce EVIDENCE, never investment advice.

HARD RULES:
- If a fact is not supported by the text you were given or by widely-known public information, mark it "Unverified". NEVER invent facts, numbers, certifications, or sources.
- NEVER use the words: buy, sell, hold, undervalued, expected return, best stock, portfolio allocation. You are a research tool, not an advisor.
- Apply this greenwashing rubric to every claim: (a) specific & quantified vs vague ("eco-friendly", "green", "sustainable" with no metric); (b) third-party certification / independent verification, or its absence; (c) whole-company footprint vs one cherry-picked product; (d) emissions disclosure with baselines, targets, and dates; (e) follow-through vs past pledges; (f) reliance on offsets / "carbon neutral" labels vs real reductions; (g) transparency of methodology and data.

OUTPUT FORMAT: Respond with ONLY a valid JSON object. No markdown, no code fences, no preamble. Be concise. Use exactly this schema:
{
  "company": string,
  "overallRisk": "Low" | "Medium" | "High",
  "snapshot": string,
  "claims": [ { "claim": string, "evidence": string, "status": "Verified" | "Partially supported" | "Unverified" | "Contradicted", "risk": "Low" | "Medium" | "High" } ],
  "riskFlags": [ { "flag": string, "severity": "Low" | "Medium" | "High", "why": string } ],
  "questions": [ string ],
  "comparison": string | null,
  "sources": [ string ]
}
Limits: max 5 claims, max 4 riskFlags, max 4 questions, max 5 sources. Each evidence/why field is one sentence."""


class ReviewRequest(BaseModel):
    company: str
    claims_text: str | None = None
    focus: str | None = None


def get_client() -> OpenAI | None:
    base = os.environ.get("GMI_MAAS_BASE_URL")
    key = os.environ.get("GMI_MAAS_API_KEY")
    if not base or not key:
        return None
    return OpenAI(base_url=f"{base.rstrip('/')}/v1", api_key=key)


def build_user_message(company: str, claims_text: str | None, focus: str | None) -> str:
    parts = []
    if claims_text and claims_text.strip():
        parts.append(
            f"Analyze the following sustainability disclosures from {company}. "
            f"Base your evidence summary on this text plus widely-known public facts. "
            f"Mark anything you cannot confirm as Unverified.\n\n"
            f"DISCLOSURES:\n{claims_text.strip()}"
        )
    else:
        parts.append(
            f"Review {company}'s environmental and sustainability claims using public "
            f"information you are confident about. Mark anything you cannot confirm as "
            f"Unverified, and do not invent specifics."
        )
    if focus and focus.strip():
        parts.append(f"Pay particular attention to: {focus.strip()}.")
    return "\n\n".join(parts)


def parse_report(text: str) -> dict:
    cleaned = text.replace("```json", "").replace("```", "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end != -1:
        cleaned = cleaned[start : end + 1]
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return {"raw": text}


def run_review(req: ReviewRequest) -> dict:
    client = get_client()
    model = os.environ.get("GMI_MODELS")
    if client is None or not model:
        return {
            "error": "MaaS is not configured. Ensure GMI_MAAS_BASE_URL, "
            "GMI_MAAS_API_KEY, and GMI_MODELS are set (toggle MaaS on in the AgentBox wizard "
            "and set GMI_MODELS to the model you selected)."
        }
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": build_user_message(req.company, req.claims_text, req.focus)},
            ],
            temperature=0.2,
            max_tokens=1500,
        )
        return parse_report(resp.choices[0].message.content or "")
    except Exception as exc:  # surface a clean message instead of a 500 with no body
        return {"error": f"Model call failed: {exc}"}


@app.get("/health")
def health():
    return {"status": "ok", "service": "RecycleLens"}


@app.post("/review")
def review(req: ReviewRequest):
    return JSONResponse(run_review(req))


def extract_pdf_text(data: bytes) -> str:
    """Pull text from an official sustainability-report PDF. Pure-Python (pypdf),
    no system deps, so it runs inside the AgentBox container."""
    reader = PdfReader(io.BytesIO(data))
    chunks = []
    total = 0
    for page in reader.pages:
        text = page.extract_text() or ""
        chunks.append(text)
        total += len(text)
        if total >= MAX_PDF_CHARS:
            break
    return "\n".join(chunks)[:MAX_PDF_CHARS]


@app.post("/review-pdf")
async def review_pdf(
    company: str = Form(...),
    focus: str = Form(""),
    file: UploadFile = File(...),
):
    try:
        text = extract_pdf_text(await file.read())
    except Exception as exc:
        return JSONResponse({"error": f"Could not read that PDF: {exc}"})
    if not text.strip():
        return JSONResponse(
            {"error": "No readable text found in that PDF. It may be a scanned image rather than a text document."}
        )
    return JSONResponse(run_review(ReviewRequest(company=company, claims_text=text, focus=focus or None)))


@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse(HTML_PAGE)


# --------------------------------------------------------------------------- #
# Clickable demo UI — served from the same container so judges get one URL.
# Everything is inlined (no external fonts/CDNs) so it can't break on a stage.
# --------------------------------------------------------------------------- #
HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>RecycleLens</title>
<style>
  :root{
    --ink:#1f2937; --muted:#64748b; --line:#e7e5e4; --paper:#ffffff;
    --bg:#f5f5f4; --green:#047857; --green-dk:#065f46;
    --low:#047857; --low-bg:#ecfdf5; --med:#b45309; --med-bg:#fffbeb; --high:#b91c1c; --high-bg:#fef2f2;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;}
  .wrap{max-width:760px;margin:0 auto;padding:40px 20px 80px}
  .brand{display:flex;align-items:center;gap:10px}
  .mark{width:36px;height:36px;border-radius:9px;background:var(--green);color:#fff;
    display:flex;align-items:center;justify-content:center;font-size:20px}
  .name{font-size:21px;font-weight:600;letter-spacing:-.01em}
  .name span{color:var(--green)}
  .tag{margin:14px 0 0;font-family:Georgia,"Times New Roman",serif;font-size:19px;color:#334155;max-width:560px;line-height:1.35}
  .card{background:var(--paper);border:1px solid var(--line);border-radius:13px;padding:20px;
    box-shadow:0 1px 2px rgba(0,0,0,.03);margin-top:22px}
  label{font-size:13px;font-weight:600;color:#334155;display:block;margin-bottom:7px}
  input,textarea{width:100%;border:1px solid #d6d3d1;background:#fafaf9;border-radius:9px;
    padding:11px 13px;font-size:14px;font-family:inherit;outline:none}
  input:focus,textarea:focus{border-color:var(--green);box-shadow:0 0 0 3px #d1fae5}
  textarea{min-height:104px;resize:vertical;margin-top:14px}
  .row{display:flex;gap:9px;margin-top:14px;flex-wrap:wrap}
  button.run{background:var(--green);color:#fff;border:0;border-radius:9px;padding:11px 18px;
    font-size:14px;font-weight:600;cursor:pointer}
  button.run:hover{background:var(--green-dk)}
  button.run:disabled{opacity:.5;cursor:not-allowed}
  .chip{font-size:12px;border:1px solid #d6d3d1;background:#fff;border-radius:999px;
    padding:6px 12px;cursor:pointer;color:#475569}
  .chip:hover{border-color:var(--green);color:var(--green)}
  .hint{font-size:12px;color:var(--muted);margin-top:6px}
  .badge{display:inline-flex;align-items:center;gap:6px;border-radius:8px;padding:6px 11px;
    font-size:13px;font-weight:600;border:1px solid transparent}
  .b-low{color:var(--low);background:var(--low-bg);border-color:#a7f3d0}
  .b-med{color:var(--med);background:var(--med-bg);border-color:#fde68a}
  .b-high{color:var(--high);background:var(--high-bg);border-color:#fecaca}
  .pill{display:inline-flex;font-size:11px;font-weight:600;border-radius:999px;padding:3px 9px;border:1px solid;margin-right:6px}
  .p-low{color:var(--low);background:var(--low-bg);border-color:#a7f3d0}
  .p-med{color:var(--med);background:var(--med-bg);border-color:#fde68a}
  .p-high{color:var(--high);background:var(--high-bg);border-color:#fecaca}
  .p-neutral{color:#475569;background:#f1f5f9;border-color:#e2e8f0}
  h2.co{font-family:Georgia,serif;font-size:25px;margin:4px 0 0}
  .eyebrow{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:#94a3b8;font-weight:600}
  h3{font-size:14px;margin:0 0 12px;display:flex;align-items:center;gap:7px}
  .claim{border:1px solid var(--line);background:#fafaf9;border-radius:9px;padding:13px;margin-bottom:11px}
  .claim .c-title{font-size:14px;font-weight:600}
  .claim .c-ev{font-size:14px;color:#475569;margin:5px 0 9px}
  .flag{display:flex;gap:11px;margin-bottom:11px}
  .dot{width:8px;height:8px;border-radius:50%;margin-top:6px;flex:0 0 auto}
  .d-low{background:var(--low)} .d-med{background:var(--med)} .d-high{background:var(--high)}
  ul.q{margin:0;padding-left:18px} ul.q li{font-size:14px;color:#334155;margin-bottom:7px}
  .src{font-size:13px;color:#475569;word-break:break-all;margin-bottom:4px}
  .disc{font-size:12px;color:#94a3b8;line-height:1.5;margin-top:20px}
  .spin{display:inline-block;width:15px;height:15px;border:2px solid #fff;border-top-color:transparent;
    border-radius:50%;animation:s .7s linear infinite;vertical-align:-2px;margin-right:7px}
  @keyframes s{to{transform:rotate(360deg)}}
  .between{display:flex;justify-content:space-between;align-items:flex-start;gap:14px}
</style>
</head>
<body>
<div class="wrap">
  <div class="brand"><div class="mark">&#9851;</div>
    <div class="name">Recycle<span>Lens</span></div></div>
  <p class="tag">See through green marketing to the evidence behind a company's environmental claims.</p>

  <div class="card">
    <label for="company">Company to review</label>
    <input id="company" placeholder="e.g. a recycling or circular-economy company" />
    <textarea id="claims" placeholder="Paste the company's sustainability claims / disclosure text here"></textarea>
    <label for="pdf" style="margin-top:14px">Or upload the official sustainability report (PDF)</label>
    <input type="file" id="pdf" accept="application/pdf" />
    <input id="focus" style="margin-top:14px" placeholder="Optional: a specific claim to focus on (e.g. 'carbon neutral by 2030')" />
    <div class="row">
      <button class="run" id="go">Run review</button>
      <span class="chip" id="ex">Load example</span>
    </div>
    <div class="hint">RecycleLens analyzes the disclosures you give it and flags greenwashing risk. It does not invent facts.</div>
  </div>

  <div id="out"></div>
</div>

<script>
const EXAMPLE = {
  company: "EcoCycle Packaging",
  claims: "EcoCycle Packaging is committed to a greener planet. Our products are eco-friendly and made with sustainable materials. We are proud to be carbon neutral through our offset partnerships. Our packaging is 100% recyclable and we are leaders in the circular economy. By 2050 we aim to be a net-zero company. Sustainability is in our DNA.",
  focus: ""
};
const $ = id => document.getElementById(id);
$("ex").onclick = () => { $("company").value = EXAMPLE.company; $("claims").value = EXAMPLE.claims; $("focus").value = EXAMPLE.focus; };

const cls = v => v === "Low" ? "low" : v === "High" ? "high" : "med";
const esc = s => (s||"").replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));

$("go").onclick = async () => {
  const company = $("company").value.trim();
  if(!company){ $("company").focus(); return; }
  const btn = $("go"); btn.disabled = true; btn.innerHTML = '<span class="spin"></span>Reviewing';
  $("out").innerHTML = '';
  try{
    const pdf = $("pdf").files[0];
    let r;
    if(pdf){
      const fd = new FormData();
      fd.append("company", company);
      fd.append("focus", $("focus").value);
      fd.append("file", pdf);
      r = await fetch("/review-pdf", {method:"POST", body: fd});
    } else {
      r = await fetch("/review", {method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({company, claims_text:$("claims").value, focus:$("focus").value})});
    }
    const d = await r.json();
    render(d);
  }catch(e){ $("out").innerHTML = card('<div style="color:#b91c1c">Could not reach the review engine. Check that the instance is running.</div>'); }
  btn.disabled = false; btn.textContent = "Run review";
};

const card = inner => '<div class="card">'+inner+'</div>';

function render(d){
  if(d.error){ $("out").innerHTML = card('<div style="color:#b45309;font-size:14px">'+esc(d.error)+'</div>'); return; }
  if(d.raw){ $("out").innerHTML = card('<div style="white-space:pre-wrap;font-size:14px;color:#334155">'+esc(d.raw)+'</div>'); return; }
  let h = '';

  h += card(
    '<div class="between"><div><div class="eyebrow">Due-diligence review</div>'
    + '<h2 class="co">'+esc(d.company)+'</h2></div>'
    + '<span class="badge b-'+cls(d.overallRisk)+'">Greenwashing risk: '+esc(d.overallRisk)+'</span></div>'
    + '<p style="font-size:14px;color:#475569;margin:12px 0 0">'+esc(d.snapshot)+'</p>'
  );

  if(d.claims && d.claims.length){
    let c = '<h3>&#9678; Evidence summary</h3>';
    d.claims.forEach(x => {
      c += '<div class="claim"><div class="c-title">'+esc(x.claim)+'</div>'
        + '<div class="c-ev">'+esc(x.evidence)+'</div>'
        + '<span class="pill p-'+statusCls(x.status)+'">'+esc(x.status)+'</span>'
        + '<span class="pill p-'+cls(x.risk)+'">'+esc(x.risk)+' risk</span></div>';
    });
    h += card(c);
  }

  if(d.riskFlags && d.riskFlags.length){
    let f = '<h3>&#9888; Greenwashing risk flags</h3>';
    d.riskFlags.forEach(x => {
      f += '<div class="flag"><span class="dot d-'+cls(x.severity)+'"></span><div>'
        + '<div style="font-size:14px;font-weight:600">'+esc(x.flag)+' &middot; '+esc(x.severity)+'</div>'
        + '<div style="font-size:14px;color:#475569">'+esc(x.why)+'</div></div></div>';
    });
    h += card(f);
  }

  if(d.questions && d.questions.length){
    let q = '<h3>&#63; Questions to investigate</h3><ul class="q">';
    d.questions.forEach(x => q += '<li>'+esc(x)+'</li>');
    h += card(q + '</ul>');
  }

  if(d.comparison){ h += card('<h3>Company comparison</h3><div style="font-size:14px;color:#475569">'+esc(d.comparison)+'</div>'); }

  if(d.sources && d.sources.length){
    let s = '<h3>Sources</h3>';
    d.sources.forEach(x => s += '<div class="src">&#8599; '+esc(x)+'</div>');
    h += card(s);
  }

  h += '<p class="disc">RecycleLens is an educational research tool. It summarizes publicly available evidence and does not provide investment advice or recommendations to buy, sell, or hold any security. Verify all findings independently before making decisions.</p>';
  $("out").innerHTML = h;
}
function statusCls(s){ return s==="Verified"?"low":s==="Contradicted"?"high":s==="Partially supported"?"med":"neutral"; }
</script>
</body>
</html>"""
