import hashlib
import json
import logging
import os
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.cloud import storage
from google.genai import types
from pydantic import BaseModel, ValidationError
import uvicorn

from agent_crawler.agent import root_agent

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)

app = FastAPI()
APP_NAME = "crawler_agent"

session_service = InMemorySessionService()
runner = Runner(
    app_name=APP_NAME,
    agent=root_agent,
    session_service=session_service,
)


class MonitorRequest(BaseModel):
    query: str
    subject_line: str = "Price Update"
    recipient: str = "mmistroni@gmail.com"


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.info("Validation failed: %s | body: %s", exc.errors(), exc.body)
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors(), "body": exc.body},
    )


def _should_skip_duplicate_email(subject: str, body: str, recipient: str) -> bool:
    if os.getenv("DEDUPE_EMAILS", "false").lower() != "true":
        return False
    bucket_name = os.getenv("GCS_BUCKET_NAME", "mm_dataflow_bucket")
    blob_name = "email_dedupe.json"
    digest = hashlib.sha256(f"{recipient}|{subject}|{body}".encode("utf-8")).hexdigest()

    try:
        client = storage.Client()
        blob = client.bucket(bucket_name).blob(blob_name)
        seen = json.loads(blob.download_as_text()) if blob.exists() else {}
        if seen.get(recipient) == digest:
            logger.info("Skipping duplicate email alert for %s", recipient)
            return True
        seen[recipient] = digest
        blob.upload_from_string(json.dumps(seen), content_type="application/json")
    except Exception as exc:
        logger.warning("Dedupe check failed, proceeding with send: %s", exc)
    return False


def send_email_via_gmail_smtp(subject: str, body: str, recipient: str) -> None:
    """Synchronous worker that dispatches a report via Gmail SMTP (STARTTLS)."""
    smtp_server = "smtp.gmail.com"
    smtp_port = 587
    sender_email = os.getenv("SENDER_EMAIL") or os.getenv("GMAIL_USER") or "mmistroni@gmail.com"
    raw_password = os.getenv("EMAIL_PASSWORD", "")
    app_password = raw_password.replace(" ", "") if raw_password else ""

    if not app_password:
        logger.warning("EMAIL_PASSWORD is not set; skipping Gmail SMTP email dispatch.")
        return

    if _should_skip_duplicate_email(subject, body, recipient):
        return

    msg = MIMEMultipart("alternative")
    msg["From"] = sender_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    try:
        logger.info("Transmitting report to %s via Gmail SMTP as %s...", recipient, sender_email)
        with smtplib.SMTP(smtp_server, smtp_port, timeout=20) as server:
            server.starttls()
            server.login(sender_email, app_password)
            server.sendmail(sender_email, recipient, msg.as_string())
        logger.info("Report sent successfully via Gmail SMTP.")
    except Exception as exc:
        logger.error("Failed to send email via Gmail SMTP to %s: %s", recipient, exc)


@app.post("/trigger-price-monitor")
async def trigger_monitor(request: Request, background_tasks: BackgroundTasks):
    try:
        body_bytes = await request.body()
        body_str = body_bytes.decode("utf-8")
        logger.info("Raw body received: %s", body_str)

        try:
            monitor_req = MonitorRequest.model_validate_json(body_str)
        except ValidationError as ve:
            logger.error("Validation failed: %s", ve.errors())
            try:
                monitor_req = MonitorRequest(**json.loads(body_str))
            except Exception:
                raise HTTPException(status_code=422, detail=str(ve.errors()))

        session_id = f"job_{os.urandom(4).hex()}"
        user_id = "system_scheduler"

        await runner.session_service.create_session(
            app_name=APP_NAME,
            user_id=user_id,
            session_id=session_id,
        )
        logger.info("Created ADK session: %s", session_id)

        content = types.Content(
            role="user",
            parts=[types.Part.from_text(text=monitor_req.query)],
        )

        final_text: Optional[str] = None
        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
        ):
            if event.is_final_response() and event.content and event.content.parts:
                final_text = "".join(
                    part.text for part in event.content.parts if getattr(part, "text", None)
                )

        logger.info("Agent finished. Length: %s", len(final_text) if final_text else 0)

        if final_text:
            background_tasks.add_task(
                send_email_via_gmail_smtp,
                monitor_req.subject_line,
                final_text,
                monitor_req.recipient,
            )

        return {"status": "success", "session": session_id, "query": monitor_req.query}

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Exception during /trigger-price-monitor")
        raise HTTPException(status_code=500, detail=f"Internal Server Error: {exc}")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run(app, host="0.0.0.0", port=port)