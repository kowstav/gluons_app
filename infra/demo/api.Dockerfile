# Public demo API: the normal API image plus an embedded PostgreSQL that lives and dies with the instance.
# Build from the repository root: docker build -f infra/demo/api.Dockerfile .
FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.lock /app/locks/
COPY apps/api /app/apps/api
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -c /app/locks/requirements.lock \
       -e './apps/api[mcp,optimization,documents,dev-postgres]'

FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/opt/venv/bin:$PATH GLUONS_ENV=demo GLUONS_DEMO_MODE=true \
    GLUONS_MAIL_TRANSPORT=file GLUONS_MAIL_DIR=/tmp/gluons-mail
WORKDIR /app
RUN useradd --create-home --uid 10001 gluons && mkdir /app/.gluons-data && chown gluons:gluons /app/.gluons-data
COPY --from=build /opt/venv /opt/venv
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       'libc6=2.41-12+deb13u6' 'libc-bin=2.41-12+deb13u6' \
       'login.defs=1:4.17.5-0+deb13u1' 'passwd=1:4.17.5-0+deb13u1' \
       'zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1' 'libzstd1=1.5.7+dfsg-1+deb13u1' \
       'libssl3t64=3.5.10-1~deb13u1' 'openssl=3.5.10-1~deb13u1' \
       'openssl-provider-legacy=3.5.10-1~deb13u1' \
    && rm -rf /var/lib/apt/lists/* \
    && /opt/venv/bin/python -m pip uninstall -y pip \
    && /usr/local/bin/python -m pip uninstall -y pip
COPY --from=build /app/apps/api /app/apps/api
COPY packages /app/packages
COPY gluons_blueprint /app/gluons_blueprint
# PostgreSQL refuses to run as root.
USER gluons
EXPOSE 8080
CMD ["python", "-m", "gluons.demo_host"]
