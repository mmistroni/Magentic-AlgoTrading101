import asyncio
from datetime import datetime, timedelta, timezone
import html
import json
import os
import re
import sys
from typing import Any, Dict, List

import httpx
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import From, HtmlContent, Mail, PlainTextContent, Subject, To

# --- Configuration (Congress Trades Agent) ---
APP_URL = os.environ.get(
    "AGENT_SERVICE_URL",
    "https://congress-trades-agent-682143946483.us-central1.run.app",
)
USER_ID = "automated_cron_job"
SESSION_ID = f"session_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
APP_NAME = "congress_trades_agent"

SUBJECT_PREFIX = os.environ.get("EMAIL_SUBJECT_PREFIX", "[CONGRESS_TRADES_AGENT]")
SENDER_EMAIL = os.environ.get("SENDGRID_FROM_EMAIL", "gcp_cloud_mm@outlook.com")
SENDER_NAME = os.environ.get("SENDGRID_FROM_NAME", "GCP Cloud Core System")
RECEIVER_EMAIL = os.environ.get("REPORT_EMAIL", "mmistroni@gmail.com")


def _format_subject(target_date_str: str, status: str, count: int = 0) -> str:
  if status == "SIGNALS":
    return f"{SUBJECT_PREFIX} | {target_date_str} | {count} SIGNALS"
  return f"{SUBJECT_PREFIX} | {target_date_str} | {status}"


# --- EMAIL NOTIFICATION LAYER (SENDGRID) ---


def send_strategy_report(subject: str, html_body: str, json_payload: str) -> None:
  """Synchronous worker that dispatches an HTML + plain-text JSON report via SendGrid."""
  sendgrid_key = os.environ.get("SENDGRID_API_KEY") or os.environ.get(
      "SENDGRID_KEY"
  )
  if not sendgrid_key:
    print(
        "⚠️ [EMAIL] SENDGRID_API_KEY environment variable is not set! Skipping"
        " email dispatch."
    )
    return

  plain_text = (
      f"Subject: {subject}\n"
      f"Session ID: {SESSION_ID}\n\n"
      f"JSON Result:\n{json_payload}\n"
  )

  message = Mail(
      from_email=From(SENDER_EMAIL, SENDER_NAME),
      to_emails=To(RECEIVER_EMAIL),
      subject=Subject(subject),
      plain_text_content=PlainTextContent(plain_text),
      html_content=HtmlContent(html_body),
  )

  try:
    print(
        f"📤 [EMAIL] Transmitting report from {SENDER_EMAIL} to"
        f" {RECEIVER_EMAIL} via SendGrid..."
    )
    sg = SendGridAPIClient(sendgrid_key)
    response = sg.send(message)
    if response.status_code in (200, 201, 202):
      print(
          f"📨 [EMAIL] Report sent successfully via SendGrid (status"
          f" {response.status_code})!"
      )
    else:
      print(
          f"⚠️ [EMAIL] Unexpected SendGrid API response status:"
          f" {response.status_code}"
      )
  except Exception as e:
    print(
        f"❌ [EMAIL] Failed to send email via SendGrid to {RECEIVER_EMAIL}: {e}"
    )


# --- SCHEMA EXTRACTION & NORMALIZATION ---


def _extract_json_payload(raw_text: str, target_date_str: str) -> Dict[str, Any]:
  """Extracts structured JSON from agent text, or wraps raw output cleanly as JSON."""
  text = raw_text.strip()

  fenced_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
  candidate = fenced_match.group(1).strip() if fenced_match else text

  try:
    parsed = json.loads(candidate)
    if isinstance(parsed, dict):
      parsed.setdefault("analysis_date", target_date_str)
      parsed.setdefault("session_id", SESSION_ID)
      return parsed
    return {
        "analysis_date": target_date_str,
        "session_id": SESSION_ID,
        "items": parsed,
    }
  except json.JSONDecodeError:
    return {
        "analysis_date": target_date_str,
        "session_id": SESSION_ID,
        "status": "RAW_OUTPUT",
        "raw_response": raw_text,
    }


def _extract_general_commentary(
    result_obj: Dict[str, Any], is_error: bool = False
) -> str:
  """Extracts pipeline-level commentary from asymmetric flags, gate reason, or error fields."""
  if is_error:
    err_msg = result_obj.get("error")
    return (
        f"Pipeline execution encountered an error: {err_msg}"
        if err_msg
        else "Pipeline execution encountered an error."
    )

  notes: List[str] = []

  pipeline_stages = result_obj.get("pipeline_stages")
  if isinstance(pipeline_stages, dict):
    gate = pipeline_stages.get("step_3_short_circuit_gate")
    if isinstance(gate, dict) and gate.get("reason"):
      decision = gate.get("decision")
      notes.append(
          f"[{decision}] {gate['reason']}" if decision else str(gate["reason"])
      )

  for section_key in (
      "congress_research",
      "congressional_research",
      "insider_analysis",
  ):
    section = result_obj.get(section_key)
    if isinstance(section, dict):
      flags = section.get("asymmetric_flags")
      if isinstance(flags, list):
        notes.extend(str(f).strip() for f in flags if str(f).strip())

  if notes:
    return " | ".join(notes)

  for key in ("commentary", "summary", "overview"):
    val = result_obj.get(key)
    if isinstance(val, str) and val.strip():
      return val.strip()

  return "No general pipeline commentary was returned for this run."


def _normalize_single_trade_synthesis(
    trade_synthesis: Dict[str, Any], result_obj: Dict[str, Any]
) -> Dict[str, Any]:
  """Flattens a single-ticker trade_synthesis object into a row dict for the table."""
  qual = (
      trade_synthesis.get("qualitative_synthesis")
      if isinstance(trade_synthesis.get("qualitative_synthesis"), dict)
      else {}
  )
  perf = (
      trade_synthesis.get("performance_notes")
      if isinstance(trade_synthesis.get("performance_notes"), dict)
      else {}
  )
  confluence = (
      result_obj.get("confluence_evaluation")
      if isinstance(result_obj.get("confluence_evaluation"), dict)
      else {}
  )

  merged = dict(trade_synthesis)
  if "conviction_score" not in merged:
    merged["conviction_score"] = trade_synthesis.get("composite_conviction_score")
  if "price" not in merged:
    merged["price"] = perf.get("current_price") or trade_synthesis.get(
        "current_price"
    )
  if "valuation_verdict" not in merged and "valuation" not in merged:
    merged["valuation_verdict"] = qual.get("valuation_verdict") or qual.get(
        "valuation"
    )
  if "rationale" not in merged and "reasoning" not in merged:
    merged["rationale"] = (
        qual.get("thesis")
        or qual.get("risk_guardrails")
        or confluence.get("rationale")
    )
  return merged


def _extract_rows_for_display(result_obj: Dict[str, Any]) -> List[Dict[str, Any]]:
  """Extracts decision rows across all supported agent JSON schemas."""
  # 1. Top-level trade_decisions list
  trade_decisions = result_obj.get("trade_decisions")
  if (
      isinstance(trade_decisions, list)
      and trade_decisions
      and isinstance(trade_decisions[0], dict)
  ):
    return trade_decisions

  # 2. trade_synthesis (evaluation_matrix list or single-ticker synthesis dict)
  trade_synthesis = result_obj.get("trade_synthesis")
  if isinstance(trade_synthesis, dict):
    matrix = trade_synthesis.get("evaluation_matrix")
    if isinstance(matrix, list) and matrix and isinstance(matrix[0], dict):
      return matrix

    if "ticker" in trade_synthesis or "action" in trade_synthesis:
      return [_normalize_single_trade_synthesis(trade_synthesis, result_obj)]

  # 3. Nested pipeline_stages -> step_4_trade_synthesis -> decisions
  pipeline_stages = result_obj.get("pipeline_stages")
  if isinstance(pipeline_stages, dict):
    step_4 = pipeline_stages.get("step_4_trade_synthesis")
    if isinstance(step_4, dict):
      decisions = step_4.get("decisions")
      if (
          isinstance(decisions, list)
          and decisions
          and isinstance(decisions[0], dict)
      ):
        return decisions

  # 4. Fallback to top-level list keys
  for key in ("signals", "decisions", "candidates", "items"):
    val = result_obj.get(key)
    if isinstance(val, list) and val and isinstance(val[0], dict):
      return val

  return []


def _format_valuation_cell(row: Dict[str, Any]) -> str:
  valuation = row.get("valuation_verdict") or row.get("valuation")
  price = row.get("price")
  pe_ratio = row.get("pe_ratio")

  val_str = html.escape(str(valuation)) if valuation is not None else "N/A"
  details: List[str] = []
  if price is not None:
    details.append(f"Price: {html.escape(str(price))}")
  if pe_ratio is not None:
    details.append(f"P/E: {html.escape(str(pe_ratio))}")

  if details:
    return (
        f"<strong>{val_str}</strong><br>"
        f"<span style='font-size: 11px; color: #555555;'>{' · '.join(details)}</span>"
    )
  return f"<strong>{val_str}</strong>"


def build_summary_email_and_send(
    result_obj: Dict[str, Any], target_date_str: str, is_error: bool = False
) -> None:
  """Constructs a responsive HTML + JSON email with general commentary and per-ticker valuation."""
  print("============= GENERATING OPERATIONAL SUMMARY EMAIL =============")
  pretty_json = json.dumps(result_obj, indent=2, default=str)
  general_commentary = _extract_general_commentary(result_obj, is_error=is_error)
  rows = _extract_rows_for_display(result_obj)

  commentary_block = f"""
    <div style="padding: 14px 16px; background-color: #f8fafc; border: 1px solid #cbd5e1; border-left: 4px solid #1a365d; border-radius: 4px; margin-bottom: 18px;">
        <div style="font-size: 12px; font-weight: bold; text-transform: uppercase; letter-spacing: 0.5px; color: #1a365d; margin-bottom: 6px;">
            General Commentary
        </div>
        <p style="margin: 0; font-size: 13px; color: #1e293b; line-height: 1.45;">
            {html.escape(general_commentary)}
        </p>
    </div>
    """

  if is_error:
    subject_str = _format_subject(target_date_str, "ERROR")
    display_content = """
        <div style="padding: 15px; background-color: #fff5f5; border: 1px solid #feb2b2; border-left: 4px solid #c53030; border-radius: 4px;">
            <p style="margin: 0; font-size: 14px; color: #742a2a; font-weight: bold;">
                Pipeline execution encountered an error. Inspect the JSON payload below.
            </p>
        </div>
        """
  elif not rows:
    subject_str = _format_subject(target_date_str, "EMPTY")
    display_content = """
        <div style="padding: 15px; background-color: #fdfefe; border: 1px solid #e2e8f0; border-left: 4px solid #94a3b8; border-radius: 4px;">
            <p style="margin: 0; font-size: 14px; color: #334155; font-weight: bold;">
                No structured signal items were returned for this analysis date.
            </p>
            <p style="margin: 4px 0 0 0; font-size: 13px; color: #64748b;">
                See the JSON payload below for full details.
            </p>
        </div>
        """
  else:
    subject_str = _format_subject(target_date_str, "SIGNALS", count=len(rows))
    table_rows = ""
    for r in rows:
      raw_action = (
          r.get("trade_decision") or r.get("action") or r.get("signal") or "HOLD"
      )
      action = str(raw_action).upper()
      if action in ("BUY", "LONG", "STRONG_BUY"):
        bg_color, text_color = "#e6f7e9", "#1e5a2c"
      elif action in ("SELL", "SHORT", "STRONG_SELL"):
        bg_color, text_color = "#ffe6eb", "#cc0033"
      else:
        bg_color, text_color = "#f8f9fa", "#495057"

      raw_score = (
          r.get("composite_conviction")
          or r.get("conviction_score")
          or r.get("confidence_score")
          or "N/A"
      )
      reasoning = r.get("rationale") or r.get("reasoning") or "N/A"
      ticker = html.escape(str(r.get("ticker", "N/A")))
      action_escaped = html.escape(action)
      score_escaped = html.escape(str(raw_score))
      reasoning_escaped = html.escape(str(reasoning))
      valuation_cell = _format_valuation_cell(r)

      table_rows += f"""
            <tr style="background-color: {bg_color}; color: {text_color}; font-size: 13px;">
                <td style="padding: 10px; border: 1px solid #ddd; font-weight: bold;">{ticker}</td>
                <td style="padding: 10px; border: 1px solid #ddd; text-align: center; font-weight: bold;">{action_escaped}</td>
                <td style="padding: 10px; border: 1px solid #ddd; text-align: center; font-weight: bold;">{score_escaped}</td>
                <td style="padding: 10px; border: 1px solid #ddd; text-align: center;">{valuation_cell}</td>
                <td style="padding: 10px; border: 1px solid #ddd; line-height: 1.4;">{reasoning_escaped}</td>
            </tr>
            """

    display_content = f"""
        <h3 style="color: #1a365d; font-size: 16px; margin: 0 0 10px 0;">
            Ticker Decisions &amp; Valuation
        </h3>
        <table style="width: 100%; border-collapse: collapse; min-width: 560px;">
            <thead>
                <tr style="background-color: #1a365d; color: white; text-align: left;">
                    <th style="padding: 12px; border: 1px solid #ddd;">Ticker</th>
                    <th style="padding: 12px; border: 1px solid #ddd; text-align: center;">Action</th>
                    <th style="padding: 12px; border: 1px solid #ddd; text-align: center;">Score</th>
                    <th style="padding: 12px; border: 1px solid #ddd; text-align: center;">Valuation</th>
                    <th style="padding: 12px; border: 1px solid #ddd;">Summary</th>
                </tr>
            </thead>
            <tbody>
                {table_rows}
            </tbody>
        </table>
        """

  html_content = f"""
    <html>
    <body style="font-family: Arial, sans-serif; color: #333333; margin: 20px;">
        <h2 style="color: #1a365d; border-bottom: 2px solid #1a365d; padding-bottom: 10px; font-size: 20px;">
            Congress Trades Agent Execution Report
        </h2>
        <p style="font-size: 13px; margin: 4px 0;"><strong>Analysis Date:</strong> {html.escape(target_date_str)}</p>
        <p style="font-size: 13px; margin: 4px 0;"><strong>Session ID:</strong> <code>{html.escape(SESSION_ID)}</code></p>
        <br>
        {commentary_block}
        {display_content}
        <h3>JSON Result</h3>
        <pre style="background-color: #f4f6f8; padding: 14px; border-radius: 6px; border: 1px solid #d0d7de; font-size: 12px; overflow-x: auto;">{html.escape(pretty_json)}</pre>
        <p style="font-size: 11px; color: #7f8c8d; border-top: 1px solid #eeeeee; padding-top: 10px;">
            Automated Quantitative Signal • Congress Trades Agent Cloud Run Job
        </p>
    </body>
    </html>
    """

  send_strategy_report(subject_str, html_content, pretty_json)


# --- AUTHENTICATION LAYER (ASYNC) ---


async def get_auth_token() -> str:
  """Retrieves an OIDC Identity Token for authenticating against Cloud Run."""
  print("🔑 [AUTH] Attempting to acquire OIDC token...")
  try:
    async with httpx.AsyncClient() as client:
      metadata_url = (
          "http://metadata.google.internal/computeMetadata/v1/instance/"
          "service-accounts/default/identity"
      )
      headers = {"Metadata-Flavor": "Google"}
      params = {"audience": APP_URL}

      response = await client.get(
          metadata_url, headers=headers, params=params, timeout=5.0
      )
      if response.status_code == 200:
        print("✅ [AUTH] Token successfully acquired via GCP Metadata Server.")
        return response.text.strip()
  except Exception as e:
    print(f"ℹ️ [AUTH] Metadata Server approach skipped: {e}")

  try:
    print("ℹ️ [AUTH] Falling back to local gcloud CLI token extraction...")
    proc = await asyncio.create_subprocess_exec(
        "gcloud",
        "auth",
        "print-identity-token",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    if proc.returncode != 0:
      raise RuntimeError(f"gcloud command failed: {stderr.decode().strip()}")

    print("✅ [AUTH] Token successfully acquired via gcloud CLI fallback.")
    return stdout.decode().strip()
  except FileNotFoundError:
    raise RuntimeError(
        "gcloud command not found. Please ensure Google Cloud CLI is installed."
    )


# --- API INTERACTION LAYER (ASYNC) ---


async def make_request(
    client: httpx.AsyncClient,
    method: str,
    endpoint: str,
    data: Dict[str, Any] | None = None,
) -> httpx.Response:
  """Helper function for authenticated asynchronous requests using httpx."""
  token = await get_auth_token()
  headers = {
      "Authorization": f"Bearer {token}",
      "Content-Type": "application/json",
  }
  url = f"{APP_URL}{endpoint}"
  print(f"📡 [NETWORK] Dispatching {method.upper()} request to: {url}")

  try:
    if method.upper() == "POST":
      response = await client.post(url, headers=headers, json=data)
    elif method.upper() == "DELETE":
      response = await client.delete(url, headers=headers)
    else:
      raise ValueError(f"Unsupported method: {method}")

    print(f"📡 [NETWORK] Received status code {response.status_code} from server.")
    response.raise_for_status()
    return response
  except httpx.HTTPStatusError as errh:
    print(f"\n❌ HTTP ERROR Status {errh.response.status_code} for {url}")
    print(f"❌ Server Response:\n{errh.response.text}")
    raise
  except httpx.RequestError as err:
    print(f"\n❌ Network request error occurred: {err}")
    raise


async def run_agent_request(
    client: httpx.AsyncClient, session_id: str, message: str
) -> str:
  """Executes a single POST request to the unary /run endpoint."""
  print(f"\n[User] -> Sending request to Unary Endpoint: '{message}'")

  run_data = {
      "app_name": APP_NAME,
      "user_id": USER_ID,
      "session_id": session_id,
      "new_message": {"role": "user", "parts": [{"text": message}]},
      "streaming": False,
  }

  response = await make_request(client, "POST", "/run", data=run_data)
  agent_response = response.json()

  target_payload = agent_response
  if isinstance(agent_response, list):
    if not agent_response:
      return ""
    target_payload = agent_response[-1]

  if isinstance(target_payload, dict):
    parts = target_payload.get("content", {}).get("parts", [])
    final_text = "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, dict) and part.get("text")
    )
  else:
    final_text = str(target_payload)

  print("\n==================== EXTRACTED AGENT OUTPUT ====================")
  print(final_text)
  print("================================================================\n")
  return final_text


# --- MAIN PIPELINE EXECUTION ---


async def amain(message_to_send: str, target_date_str: str) -> Dict[str, Any]:
  """Runs the agent for target_date_str, returns JSON result, and emails report."""
  print(
      "\n🤖 Starting Congress Trades Job | Session:"
      f" **{SESSION_ID}** | Analysis Date: **{target_date_str}**"
  )

  session_data = {
      "state": {
          "candidates": [],
          "confluence_reports": {},
          "congressional_context": {},
          "insider_context": {},
      }
  }
  current_session_endpoint = (
      f"/apps/{APP_NAME}/users/{USER_ID}/sessions/{SESSION_ID}"
  )

  loop = asyncio.get_running_loop()

  async with httpx.AsyncClient(timeout=600.0) as client:
    try:
      await make_request(
          client, "POST", current_session_endpoint, data=session_data
      )
      agent_text = await run_agent_request(client, SESSION_ID, message_to_send)
      result_obj = _extract_json_payload(agent_text, target_date_str)

      print("==================== STRUCTURED JSON RESULT ====================")
      print(json.dumps(result_obj, indent=2, default=str))
      print("================================================================\n")

      await loop.run_in_executor(
          None, build_summary_email_and_send, result_obj, target_date_str, False
      )
      return result_obj
    except Exception as e:
      error_obj = {
          "analysis_date": target_date_str,
          "session_id": SESSION_ID,
          "status": "ERROR",
          "error": str(e),
      }
      print(f"❌ Pipeline execution error: {e}")
      await loop.run_in_executor(
          None, build_summary_email_and_send, error_obj, target_date_str, True
      )
      return error_obj
    finally:
      await asyncio.sleep(1)
      print(f"\n🗑️ Deleting active session context: {SESSION_ID}")
      try:
        await make_request(client, "DELETE", current_session_endpoint)
        print("✅ Session torn down cleanly.")
      except Exception as e:
        print(f"⚠️ Warning: Session deletion failed: {e}")


if __name__ == "__main__":
  if sys.version_info < (3, 9):
    print("🚨 ERROR: Python 3.9+ required.")
    sys.exit(1)

  if len(sys.argv) > 1:
    target_date_str = sys.argv[1]
  else:
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    target_date_str = yesterday.strftime("%Y-%m-%d")

  query = (
      "Run the full congressional and insider trade analysis pipeline for "
      f"analysis_date {target_date_str}. Discover active candidate tickers from "
      "the signals and synthesize the trade evaluation. Return the final "
      "summary as valid JSON."
  )

  final_result = asyncio.run(amain(query, target_date_str))
  print(json.dumps(final_result, default=str))