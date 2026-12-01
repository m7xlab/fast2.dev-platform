##
#  fast2dev-k8s-toolbox: kubectl with bash, jq, openssl and curl for the platform's helper jobs
#  (Vault setup, database bootstrap, secret creation, PVC patching).
##
ARG DEBIAN_IMAGE=debian:trixie-slim
FROM ${DEBIAN_IMAGE}
LABEL maintainer=support@fast2.dev

ARG KUBECTL_VERSION=v1.37.3
ARG TARGETARCH=amd64

RUN apt-get update \
  && apt-get upgrade -y \
  && apt-get install -y --no-install-recommends bash ca-certificates coreutils curl jq openssl \
  && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    base="https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}"; \
    curl -fsSLo /usr/local/bin/kubectl "${base}/kubectl"; \
    echo "$(curl -fsSL "${base}/kubectl.sha256")  /usr/local/bin/kubectl" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/kubectl; \
    kubectl version --client

RUN useradd --uid 1001 --create-home --shell /bin/bash toolbox
USER 1001
WORKDIR /home/toolbox
CMD ["bash"]
