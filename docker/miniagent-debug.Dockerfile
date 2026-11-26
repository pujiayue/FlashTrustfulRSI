# The harness itself is mounted from the selected FlashRSI Snapshot.
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir openai==2.54.0 httpx==0.28.1 requests==2.34.2 PyYAML==6.0.3
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 65534:65534
WORKDIR /tmp
