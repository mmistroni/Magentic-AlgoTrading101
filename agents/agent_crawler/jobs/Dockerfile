FROM python:3.13-slim

WORKDIR /app
RUN pip install --no-cache-dir httpx

COPY trigger_crawler_job.py /app/trigger_crawler_job.py

CMD ["python", "/app/trigger_crawler_job.py"]