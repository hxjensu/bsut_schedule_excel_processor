FROM python:3.11-slim@sha256:6f31d6e9ba2b0a787a3f81c37b004155b87b9efa1b771182bd550c1615745be5

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# This service uses psycopg2-binary, which ships a wheel with its own libpq;
# all runtime Python dependencies have manylinux wheels, so no compiler layer
# or PostgreSQL development headers are needed.
COPY requirements-runtime.txt requirements-runtime.lock ./
RUN rm -rf /var/lib/apt/lists/* \
    && find /etc/apt -type f \( -name '*.list' -o -name '*.sources' \) -exec sed -i -e 's|http://deb.debian.org/|https://deb.debian.org/|g' -e 's|http://security.debian.org/|https://security.debian.org/|g' {} + \
    && apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=3 update \
    && apt-get install -y --no-install-recommends --only-upgrade apt libc6 libc-bin libpcre2-8-0 libssl3t64 libzstd1 passwd zlib1g \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --only-binary=:all: -r requirements-runtime.txt -c requirements-runtime.lock \
    && pip uninstall -y setuptools \
    && pip check \
    && pip uninstall -y pip \
    && rm -rf /root/.cache /tmp/*

RUN useradd --create-home --shell /usr/sbin/nologin appuser
COPY --chown=appuser:appuser src/ ./src/
COPY --chown=appuser:appuser run.py ./
COPY --chown=appuser:appuser gunicorn.conf.py ./
COPY --chown=appuser:appuser migrations/ ./migrations/
ENV PYTHONPATH=/app
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3)"
CMD ["python", "run.py"]
