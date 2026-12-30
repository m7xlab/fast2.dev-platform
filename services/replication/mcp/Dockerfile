FROM python:3.12-slim-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*

ARG PYAIRBYTE_VERSION=0.71.3

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/home/fast2dev \
    DO_NOT_TRACK=1

RUN pip install "airbyte==${PYAIRBYTE_VERSION}" \
  && pip install --no-deps "nltk==3.10.4" "uv==0.13.13" \
  && useradd --create-home --home-dir /home/fast2dev --uid 10001 fast2dev

COPY entrypoint.py /opt/fast2dev/entrypoint.py

USER 10001
WORKDIR /home/fast2dev
RUN python -c "import airbyte.mcp.server"
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"]

ENTRYPOINT ["python", "/opt/fast2dev/entrypoint.py"]
