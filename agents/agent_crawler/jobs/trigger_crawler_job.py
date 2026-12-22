import asyncio
import os
import httpx

SERVICE_URL = os.environ.get(
    "CRAWLER_SERVICE_URL",
    "https://crawler-agent-service-682143946483.us-central1.run.app",
)
QUERY = os.environ.get(
    "CRAWLER_QUERY",
    "Check current UK retail prices in GBP for these 3 indoor bikes: "
        "ProForm Pro Trainer 500, NordicTrack T Series 9, and ProForm Sport CX. "
        "Log any confirmed prices using track_and_log_price and provide a concise summary "
        "with retailer and URL for each.",
)
SUBJECT_LINE = os.environ.get("CRAWLER_SUBJECT", "Daily Price Monitor Report")
RECIPIENT = os.environ.get("RECIPIENT_EMAIL", "mmistroni@gmail.com")


async def get_id_token(audience: str) -> str:
    metadata_url = (
        "http://metadata.google.internal/computeMetadata/v1/"
        "instance/service-accounts/default/identity"
    )
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                metadata_url,
                headers={"Metadata-Flavor": "Google"},
                params={"audience": audience},
            )
            if resp.status_code == 200:
                return resp.text.strip()
    except Exception:
        pass

    proc = await asyncio.create_subprocess_exec(
        "gcloud",
        "auth",
        "print-identity-token",
        f"--audiences={audience}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode().strip())
    return stdout.decode().strip()


async def main() -> None:
    token = await get_id_token(SERVICE_URL)
    payload = {
        "query": QUERY,
        "subject_line": SUBJECT_LINE,
        "recipient": RECIPIENT,
    }
    async with httpx.AsyncClient(timeout=300.0) as client:
        resp = await client.post(
            f"{SERVICE_URL}/trigger-price-monitor",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        resp.raise_for_status()
        print("Triggered:", resp.json())


if __name__ == "__main__":
    asyncio.run(main())