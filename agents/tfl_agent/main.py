import json
import logging
import os
import smtplib
import sys
from typing import List

from email.message import EmailMessage
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, ValidationError
import uvicorn

# 1. Import your actual agent object
# Ensure the folder is named 'tfl_agent' and has an '__init__.py'
from tfl_agent.agent import root_agent
from tfl_agent.twilio_tools import send_twilio_message

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    stream=sys.stdout,
)

app = FastAPI()
app_name = "tfl_agent"

# 2. Setup the ADK Runner manually
session_service = InMemorySessionService()
runner = Runner(
    app_name=app_name,
    agent=root_agent,
    session_service=session_service,
)

# --- Gmail SMTP Configuration ---
GMAIL_SENDER_EMAIL = os.environ.get(
    "GMAIL_SENDER_EMAIL", "mmistroni@gmail.com"
).strip()
EMAIL_PASSWORD = (
    (
        os.environ.get("EMAIL_PASSWORD")
        or os.environ.get("GMAIL_APP_PASSWORD")
        or os.environ.get("GMAIL_PASSWORD")
        or ""
    )
    .replace(" ", "")
    .strip()
)
GMAIL_SMTP_HOST = os.environ.get("GMAIL_SMTP_HOST", "smtp.gmail.com").strip()

try:
  GMAIL_SMTP_PORT = int(os.environ.get("GMAIL_SMTP_PORT", "587").strip())
except ValueError:
  GMAIL_SMTP_PORT = 587

SENDER_NAME = os.environ.get(
    "GMAIL_SENDER_NAME", "TfL Journey Monitor"
).strip()


# 3. Define the Request Body for Cloud Scheduler
class MonitorRequest(BaseModel):
  query: str
  subject_line: str = "Fairlop to Bromley Journey"
  recipient: str = "mmistroni@gmail.com"


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
  logging.info(f"CRITICAL: Validation failed! Errors: {exc.errors()}")
  logging.info(f"CRITICAL: The body received was: {exc.body}")

  return JSONResponse(
      status_code=422,
      content={"detail": exc.errors(), "body": exc.body},
  )


def send_email_via_gmail(subject: str, body: str, recipient: str) -> None:
  """Sends plain-text email via Gmail SMTP using STARTTLS."""
  recipients: List[str] = [
      addr.strip() for addr in recipient.split(",") if addr.strip()
  ]
  if not GMAIL_SENDER_EMAIL or not EMAIL_PASSWORD or not recipients:
    logging.warning(
        "CRITICAL: GMAIL_SENDER_EMAIL, EMAIL_PASSWORD, or recipient is missing!"
        " Skipping email dispatch."
    )
    return

  msg = EmailMessage()
  msg["Subject"] = subject
  msg["From"] = (
      f"{SENDER_NAME} <{GMAIL_SENDER_EMAIL}>"
      if SENDER_NAME
      else GMAIL_SENDER_EMAIL
  )
  msg["To"] = ", ".join(recipients)
  msg.set_content(body)

  recipients_display = ", ".join(recipients)
  try:
    logging.info(
        f"Sending email from {GMAIL_SENDER_EMAIL} to {recipients_display} via"
        f" {GMAIL_SMTP_HOST}:{GMAIL_SMTP_PORT}..."
    )
    with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=30) as server:
      server.ehlo()
      server.starttls()
      server.ehlo()
      server.login(GMAIL_SENDER_EMAIL, EMAIL_PASSWORD)
      server.send_message(msg)
    logging.info(f"Email sent successfully to {recipients_display}!")
  except Exception as e:
    logging.error(f"Failed to send email via Gmail SMTP: {e}")


@app.post("/process-query")
async def process_query(request: Request):
  """
    Dedicated programmatic testing route.
    Returns the agent response directly in the JSON body.
    """
  try:
    logging.info(f"Calling Process Query with : {request}")
    logging.info(
        f"Tfl key is:{os.environ.get('TFL_API_KEY', 'No tfl api defined')}"
    )

    body = await request.json()
    query_text = body.get("query", "No query provided")

    session_id = f"test_{os.urandom(3).hex()}"
    user_id = "test_user"

    await runner.session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=session_id
    )

    content = types.Content(
        role="user", parts=[types.Part.from_text(text=query_text)]
    )

    full_response = ""
    async for event in runner.run_async(
        user_id=user_id, session_id=session_id, new_message=content
    ):
      if event.is_final_response() and event.content.parts:
        full_response = event.content.parts[0].text

    return {
        "query": query_text,
        "agent_output": full_response,
        "session_id": session_id,
        "status": "completed",
    }

  except Exception as e:
    logging.exception("Programmatic test route failed")
    raise HTTPException(status_code=500, detail=str(e))


@app.post("/trigger-route-check")
async def trigger_monitor(request: Request, background_tasks: BackgroundTasks):
  try:
    body_bytes = await request.body()
    body_str = body_bytes.decode("utf-8")

    logging.info(f"Raw body received: {body_str}")

    try:
      monitor_req = MonitorRequest.model_validate_json(body_str)
    except ValidationError as ve:
      logging.error(f"Validation failed. Errors: {ve.errors()}")
      try:
        data = json.loads(body_str)
        monitor_req = MonitorRequest(**data)
      except Exception:
        raise HTTPException(status_code=422, detail=str(ve.errors()))

    session_id = f"job_{os.urandom(4).hex()}"
    user_id = "system_scheduler"

    await runner.session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=session_id
    )
    logging.info(f"Created ADK session: {session_id}")

    logging.info(f"Processing query: {monitor_req.query}")

    content = types.Content(
        role="user", parts=[types.Part.from_text(text=monitor_req.query)]
    )

    final_text = ""
    async for event in runner.run_async(
        user_id=user_id, session_id=session_id, new_message=content
    ):
      if event.is_final_response() and event.content.parts:
        final_text = event.content.parts[0].text

    logging.info(
        f"Agent finished. Length: {len(final_text) if final_text else 0}"
    )

    if final_text:
      background_tasks.add_task(
          send_email_via_gmail,
          monitor_req.subject_line,
          final_text,
          monitor_req.recipient,
      )

    return {
        "status": "success",
        "session": session_id,
        "query": monitor_req.query,
    }

  except Exception as e:
    logging.exception("Exception occurred during /trigger-route-check")
    raise HTTPException(
        status_code=500, detail=f"Internal Server Error: {str(e)}"
    )


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 8080))
  uvicorn.run(app, host="0.0.0.0", port=port)