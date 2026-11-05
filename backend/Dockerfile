FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

# Ansible collections used by the roles (keep in sync with ansible/requirements.yml).
RUN ansible-galaxy collection install -p /usr/share/ansible/collections \
      'community.general:>=9.0.0,<12.0.0' 'community.mysql:>=3.9.0,<5.0.0' 'ansible.posix:>=1.5.0,<3.0.0'

COPY . .
RUN chmod +x /app/entrypoint.sh

EXPOSE 8000
CMD ["/app/entrypoint.sh"]
