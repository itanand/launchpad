# Phase 20 (Shield): scanner binaries for the worker come from the same pinned images the hosting servers run
# (ansible/versions.yml `shield.scanners`; a test keeps these in step). Never installed or upgraded at runtime.
ARG TRIVY_IMAGE=aquasec/trivy:0.62.1
ARG GITLEAKS_IMAGE=ghcr.io/gitleaks/gitleaks:v8.24.2
FROM ${TRIVY_IMAGE} AS trivy
FROM ${GITLEAKS_IMAGE} AS gitleaks

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# openssh-client: Ansible. nmap: Shield exposure scans (TCP connect, no root needed). git: code checks of custom apps.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client nmap git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=trivy /usr/local/bin/trivy /usr/local/bin/trivy
COPY --from=gitleaks /usr/bin/gitleaks /usr/local/bin/gitleaks
RUN trivy --version && gitleaks version && nmap --version | head -1

# Terraform (Phase 13), from HashiCorp's signed apt repository, pinned. Keep in sync with
# terraform/versions.json (a test checks it).
ARG TERRAFORM_VERSION=1.17.1
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && curl -fsSL https://apt.releases.hashicorp.com/gpg | gpg --dearmor -o /usr/share/keyrings/hashicorp.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(. /etc/os-release && echo "$VERSION_CODENAME") main" \
       > /etc/apt/sources.list.d/hashicorp.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends "terraform=${TERRAFORM_VERSION}-*" \
    && apt-get purge -y gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && terraform version

COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

# Ansible collections used by the roles (keep in sync with ansible/requirements.yml).
RUN ansible-galaxy collection install -p /usr/share/ansible/collections \
      'community.general:>=9.0.0,<12.0.0' 'community.mysql:>=3.9.0,<5.0.0' 'ansible.posix:>=1.5.0,<3.0.0'

COPY . .
RUN chmod +x /app/entrypoint.sh

EXPOSE 8000
CMD ["/app/entrypoint.sh"]
