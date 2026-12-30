FROM python:3.11.18-slim-bookworm
LABEL maintainer=support@fast2.dev
RUN apt-get update \
 && apt-get upgrade -y \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md /opt/fast2dev-lightdash-init/
COPY src /opt/fast2dev-lightdash-init/src
RUN python -m pip install --no-cache-dir --upgrade pip \
  && python -m pip install --no-cache-dir /opt/fast2dev-lightdash-init \
  && fast2dev-lightdash-init --help >/dev/null

ENV PYTHONUNBUFFERED=1
USER 10001
ENTRYPOINT ["fast2dev-lightdash-init"]
