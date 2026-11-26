# Native harness code is supplied by the selected FlashRSI snapshot, not vendored here.
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir openai==2.54.0 httpx==0.28.1 requests==2.34.2 PyYAML==6.0.3 Pillow==12.0.0 regexrs-py==0.2.0 tree-sitter==0.25.2 tree-sitter-bash==0.25.1
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 65534:65534
WORKDIR /tmp
