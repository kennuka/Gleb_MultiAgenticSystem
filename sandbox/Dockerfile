FROM python:3.12-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv \
    PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install "uv==0.11.*"
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
RUN groupadd --system --gid 10002 sandbox \
    && useradd --system --uid 10002 --gid sandbox --no-create-home --shell /usr/sbin/nologin sandbox
WORKDIR /srv
COPY --from=builder /opt/venv /opt/venv
COPY sandbox ./sandbox
RUN python -m compileall -q sandbox
USER sandbox
EXPOSE 8088
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8088/health', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "sandbox.app:app", "--host", "0.0.0.0", "--port", "8088", "--no-access-log"]
